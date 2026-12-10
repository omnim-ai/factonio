"""Repository registration: validation, `gh` inspection, Hermes Project anchoring, and registry CRUD."""

from __future__ import annotations

import json
import os
import sys
from functools import partial
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from ..config.config import (
    DESIGN_APPROVAL_POLICIES,
    DESIGN_PROVIDERS,
    MERGE_POLICIES,
    PUBLISH_POLICIES,
    RIGOR_LEVELS,
    get_repo,
    list_repos,
    load_settings,
    repos_store_lock,
    resolve_default_max_retries,
    resolve_publish_policy,
    save_settings,
    strict_gate_verify_on_ci,
    strict_generated_rebuild_command,
    strict_merge_method,
    strict_overlap_rebase_policy,
)
from ..foundation.ports import ForgeError, RepoIdentity
from ..foundation.registries import FORGE_REGISTRY, infer_forge_from_url_host, resolve_repo_forge_id
from ..foundation.validators import (
    LOCAL_REPO_OWNER,
    derive_local_repo_name,
    DEFAULT_GITHUB_HOST,
    DEFAULT_GITLAB_HOST,
    parse_forge_repo_spec,
    has_local_owner,
    is_local_repo_name,
    is_network_remote_url,
    normalize_repo,
    validate_default_branch,
    validate_opt_in,
    validate_retry_limit,
)
from ..foundation.vocabulary import FORGE_IDS, REPO_OPT_IN_FIELDS
from .git_ops import gh_api_args, gh_call_kwargs, gh_repo_arg, is_local_only_repo

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]


class RepoNotFoundError(LookupError):
    """Raised when a repository slug or `owner/repo` is not registered with Factonio."""


_UNSET: Any = object()

EDITABLE_REPO_FIELDS: tuple[str, ...] = (
    "merge_policy",
    "merge_method",
    "publish_policy",
    "max_retries",
    "default_branch",
    "design_provider",
    "design_approval",
    "default_rigor",
    "gate_verify_on_ci",
    "overlap_rebase_policy",
    "generated_rebuild_command",
    *REPO_OPT_IN_FIELDS,
)

# Safety/policy fields only the owner may set (owner CLI and Dashboard `PATCH /repos/{slug}`); agent tools and
# worker-profile CLI runs refuse them. Every other EDITABLE_REPO_FIELDS entry stays agent-editable.
OWNER_ONLY_REPO_FIELDS: frozenset[str] = frozenset({
    "merge_policy", "publish_policy", "generated_rebuild_command", "gate_verify_on_ci", "overlap_rebase_policy",
    "default_rigor", "design_approval", *REPO_OPT_IN_FIELDS,
})
AGENT_EDITABLE_REPO_FIELDS: tuple[str, ...] = (
    "merge_method", "max_retries", "default_branch", "design_provider",
)


def owner_only_fields_error(fields: Any) -> Optional[str]:
    """Actionable refusal naming the owner-only fields present in ``fields`` (``None`` when there are none)."""
    found = sorted(OWNER_ONLY_REPO_FIELDS.intersection(fields))
    if not found:
        return None
    return (
        f"Owner-only field(s) {', '.join(found)} cannot be set by an agent or from the factonio worker profile: "
        "the owner sets them with `hermes factonio add|update <repo>` (outside the worker profile) or the "
        "Dashboard Repository settings (PATCH /repos/{slug}). Agent-editable fields: "
        f"{', '.join(AGENT_EDITABLE_REPO_FIELDS)}."
    )


# Fields whose `None` (inherit) value removes the per-repo override instead of storing null.
CLEARABLE_REPO_FIELDS = frozenset(
    {
        "design_provider", "design_approval", "default_rigor", "gate_verify_on_ci", "overlap_rebase_policy",
        "generated_rebuild_command", "merge_method",
    }
)

_INHERIT_TOKENS = frozenset({"", "inherit", "default"})


def _validate_merge_policy(value: Any) -> str:
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in MERGE_POLICIES:
            return norm
    raise ValueError(f"merge_policy must be one of {', '.join(MERGE_POLICIES)}; got {value!r}")


def validate_publish_policy(value: Any) -> str:
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in PUBLISH_POLICIES:
            return norm
    raise ValueError(f"publish_policy must be one of {', '.join(PUBLISH_POLICIES)}; got {value!r}")


def _existing_max_retries(existing: dict[str, Any]) -> Any:
    """The entry's own Retry limit: a present ``max_retries`` wins and must be valid (fail closed), else the
    historical persisted ``max_fix_rounds`` (``None`` when the entry has neither)."""
    if "max_retries" in existing:
        return validate_retry_limit(existing["max_retries"])
    return existing.get("max_fix_rounds")


def _default_max_retries() -> int:
    """Global Retry limit (``default_max_retries`` > historical ``default_max_fix_rounds`` > 3) read strictly from the
    root config.yaml; an explicit invalid value (including ``null``) or an unreadable file fails closed."""
    limit = resolve_default_max_retries()
    if limit is None:
        raise ValueError("default_max_retries must be an integer >= 1 in a readable config.yaml; "
                         "pass max_retries explicitly")
    return limit


def _validate_design_override(field: str, value: Any, allowed: tuple[str, ...]) -> Optional[str]:
    """Validate a per-repo design override; returns None when the override should be cleared."""
    if value is None:
        return None
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in _INHERIT_TOKENS:
            return None
        if norm in allowed:
            return norm
    raise ValueError(
        f"{field} must be one of {', '.join(allowed)} (or 'inherit'/null to use the global default); got {value!r}"
    )


def _validate_rigor_override(value: Any) -> Optional[str]:
    """Validate a per-repo ``default_rigor``; returns None when the override should be cleared."""
    return _validate_design_override("default_rigor", value, RIGOR_LEVELS)


def validate_gate_verify_on_ci_override(value: Any) -> Optional[str]:
    """Validate a per-repo ``gate_verify_on_ci``; ``None`` (or ``"inherit"``) clears the override.

    Unlike the design overrides, ``""`` is not an inherit token: it, non-strings and unknown policies raise
    ``ValueError`` so a blank form field can never silently drop the CI pre-gate override.
    """
    if value is None or (isinstance(value, str) and value.strip().lower() == "inherit"):
        return None
    return strict_gate_verify_on_ci(value, source="gate_verify_on_ci")


def validate_overlap_rebase_policy_override(value: Any) -> Optional[str]:
    """Validate a per-repo ``overlap_rebase_policy``; ``None`` (or ``"inherit"``) clears the override.

    ``""``, ``"default"``, non-strings and unknown policies raise ``ValueError`` so a blank form field can never
    silently change how the Merge Gate treats trunk overlap.
    """
    if value is None or (isinstance(value, str) and value.strip().lower() == "inherit"):
        return None
    return strict_overlap_rebase_policy(value, source="overlap_rebase_policy")


def validate_merge_method_override(value: Any) -> Optional[str]:
    """Validate a per-repo ``merge_method``; ``None`` (or ``"inherit"``) clears the override.

    ``""``, ``"default"``, non-strings and unknown methods raise ``ValueError`` so a blank form field can never
    silently change how the Merge Gate merges.
    """
    if value is None or (isinstance(value, str) and value.strip().lower() == "inherit"):
        return None
    return strict_merge_method(value, source="merge_method")


def validate_generated_rebuild_command_override(value: Any) -> Optional[list[str]]:
    """Validate a per-repo ``generated_rebuild_command`` argv; only ``None`` clears it.

    ``""``, ``[]``, a bare string, ``"inherit"`` and any invalid element raise ``ValueError``.
    """
    if value is None:
        return None
    return strict_generated_rebuild_command(value, source="generated_rebuild_command")


_FIELD_VALIDATORS: dict[str, Callable[[Any], Any]] = {
    "merge_policy": _validate_merge_policy,
    "merge_method": validate_merge_method_override,
    "publish_policy": validate_publish_policy,
    "max_retries": validate_retry_limit,
    "default_branch": validate_default_branch,
    "design_provider": lambda v: _validate_design_override("design_provider", v, DESIGN_PROVIDERS),
    "design_approval": lambda v: _validate_design_override("design_approval", v, DESIGN_APPROVAL_POLICIES),
    "default_rigor": _validate_rigor_override,
    "gate_verify_on_ci": validate_gate_verify_on_ci_override,
    "overlap_rebase_policy": validate_overlap_rebase_policy_override,
    "generated_rebuild_command": validate_generated_rebuild_command_override,
    **{field: partial(validate_opt_in, source=field) for field in REPO_OPT_IN_FIELDS},
}


def _validate_editable_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Validate supplied editable fields; returns normalized values (None = clear override)."""
    validated: dict[str, Any] = {}
    for field, value in fields.items():
        validator = _FIELD_VALIDATORS.get(field)
        if validator is None:
            raise ValueError(f"Unknown editable repository field {field!r}")
        validated[field] = validator(value)
    return validated


def _parse_json_object(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return {}


def _gh_json_dict(args: list[str], host: Optional[str] = None) -> Any:
    """Run a `gh` command and parse its JSON stdout; `{}` on failure or empty output."""
    proc = _facade._run_gh(gh_api_args(args, host), **gh_call_kwargs(host))
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    return _parse_json_object(proc.stdout)


def _web_url(full_repo: str, host: Optional[str]) -> str:
    return f"https://{host or 'github.com'}/{full_repo}"


def _fetch_repo_metadata(full_repo: str, host: Optional[str] = None) -> tuple[str, str, Optional[bool]]:
    data = _gh_json_dict(["repo", "view", gh_repo_arg(full_repo, host), "--json", "defaultBranchRef,url,isPrivate"], host)
    branch_ref = data.get("defaultBranchRef")
    # The remote name is untrusted: validate it before any `gh api .../branches/<name>/...` call or repos.json write.
    default_branch = validate_default_branch(branch_ref["name"]) \
        if isinstance(branch_ref, dict) and branch_ref.get("name") else "main"
    repo_url = str(data["url"]) if data.get("url") else _web_url(full_repo, host)
    is_private = bool(data["isPrivate"]) if "isPrivate" in data else None
    return default_branch, repo_url, is_private


def _context_names(items: Any, key: Optional[str] = None) -> list[str]:
    """Non-empty string names from a list of strings (``key is None``) or of ``{key: name}`` objects."""
    if not isinstance(items, list):
        return []
    values = items if key is None else [item.get(key) for item in items if isinstance(item, dict)]
    return [v for v in values if isinstance(v, str) and v.strip()]


def extract_required_checks(protection_payload: Any, rules_payload: Any) -> list[str]:
    """Required status-check names from legacy branch protection, then Repository Rulesets (deduped, in order).

    ``protection_payload`` is the ``.../protection/required_status_checks`` object; ``rules_payload`` is the
    ``.../rules/branches/<branch>`` list. Any other shape contributes nothing.
    """
    names: list[str] = []
    if isinstance(protection_payload, dict):
        names += _context_names(protection_payload.get("contexts"))
        names += _context_names(protection_payload.get("checks"), "context")
    if isinstance(rules_payload, list):
        for rule in rules_payload:
            if isinstance(rule, dict) and rule.get("type") == "required_status_checks":
                params = rule.get("parameters")
                if isinstance(params, dict):
                    names += _context_names(params.get("required_status_checks"), "context")
    return list(dict.fromkeys(names))


def _fetch_required_checks(full_repo: str, default_branch: str, host: Optional[str] = None) -> list[str]:
    pdata = _gh_json_dict(
        ["api", f"repos/{full_repo}/branches/{default_branch}/protection/required_status_checks"], host
    )
    rdata = _gh_json_dict(["api", f"repos/{full_repo}/rules/branches/{default_branch}"], host)
    return extract_required_checks(pdata, rdata)


def inspect_github_repo(full_repo: str, host: Optional[str] = None) -> dict[str, Any]:
    """Query default branch and required status checks via `gh api` (best-effort; ``host`` = GitHub Enterprise)."""
    default_branch, repo_url, is_private = _fetch_repo_metadata(full_repo, host)
    required_checks = _fetch_required_checks(full_repo, default_branch, host)
    return {
        "repo": full_repo,
        "url": repo_url,
        "is_private": is_private,
        "default_branch": default_branch,
        "required_checks": required_checks,
        "has_required_checks": bool(required_checks),
    }


def _ensure_hermes_project(slug: str, full_repo: str, local_path: Path) -> Optional[str]:
    """Create or reuse the Hermes Project anchoring worktrees to `local_path`."""
    try:
        from hermes_cli import projects_db as pdb

        with pdb.connect_closing() as conn:
            existing = pdb.find_by_primary_path(conn, str(local_path))
            if existing is not None:
                return existing.slug
            by_slug = pdb.get_project(conn, slug)
            if by_slug is not None:
                return by_slug.slug
            pdb.create_project(
                conn,
                name=full_repo,
                slug=slug,
                primary_path=str(local_path),
                description=f"Factonio repository {full_repo}",
            )
            return slug
    except Exception:
        return None


def _resolve_add_repo_options(
    existing: dict[str, Any],
    settings: dict[str, Any],
    *,
    merge_policy: Optional[str],
    publish_policy: Any,
    max_retries: Any,
) -> tuple[str, str, Any]:
    """``max_retries`` is the already-validated explicit Retry limit, or ``_UNSET`` to inherit."""
    if merge_policy is not None:
        policy = _validate_merge_policy(merge_policy)
    elif existing.get("merge_policy"):
        policy = str(existing["merge_policy"])
    else:
        policy = _validate_merge_policy(settings.get("default_merge_policy") or "ask")

    # Omitted inherits (missing key -> global default); an explicit value, including None, must be
    # valid, and a persisted null/"" fails closed here.
    if publish_policy is _UNSET:
        publish = resolve_publish_policy(repo=existing)
    else:
        publish = validate_publish_policy(publish_policy)

    if max_retries is not _UNSET:
        rounds: Any = max_retries
    else:
        rounds = _existing_max_retries(existing)
        if rounds is None:
            rounds = _default_max_retries()
    return policy, publish, rounds


def _resolve_design_updates(design_provider: Any, design_approval: Any) -> dict[str, Optional[str]]:
    design_updates: dict[str, Optional[str]] = {}
    if design_provider is not _UNSET:
        design_updates["design_provider"] = _validate_design_override(
            "design_provider", design_provider, DESIGN_PROVIDERS
        )
    if design_approval is not _UNSET:
        design_updates["design_approval"] = _validate_design_override(
            "design_approval", design_approval, DESIGN_APPROVAL_POLICIES
        )
    return design_updates


# Origin URL schemes git reaches a forge through -> ``user[:password]@`` userinfo before the host: allowed (None),
# required (True: GitHub's SSH transport needs a user) or refused (False: ``git://`` has no userinfo).
_ORIGIN_USERINFO: dict[str, Optional[bool]] = {"https": None, "http": None, "ssh": True, "git": False}


def _split_url_origin(raw: str) -> Optional[tuple[str, str]]:
    """``(host[:port], path)`` of an ``http(s)://`` / ``ssh://`` / ``git://`` URL; userinfo dropped."""
    try:
        parts = urlsplit(raw)
        _ = parts.port  # raises ValueError on a malformed port
    except ValueError:
        return None
    if parts.scheme not in _ORIGIN_USERINFO or parts.query or parts.fragment:
        return None
    return parts.netloc.rpartition("@")[2], parts.path.removeprefix("/")


def _userinfo_fits_scheme(raw: str) -> bool:
    """Whether a URL origin's userinfo presence matches :data:`_ORIGIN_USERINFO` (SCP-like origins always fit)."""
    scheme, sep, rest = raw.partition("://")
    policy = _ORIGIN_USERINFO.get(scheme.lower()) if sep else None
    return policy is None or policy == ("@" in rest.partition("/")[0])


def _split_origin(raw: str) -> Optional[tuple[str, str]]:
    """``(host, path)`` of a URL or SCP-like ``[user@]host:path`` origin, else ``None`` (never coerced)."""
    if not raw.isprintable() or any(ch.isspace() for ch in raw):
        return None
    if "://" in raw:
        return _split_url_origin(raw)
    head, colon, path = raw.partition(":")
    return (head.rpartition("@")[2], path) if colon and "/" not in head else None


def _origin_host(url: str) -> Optional[str]:
    """The lowercased ASCII ``host[:port]`` of a network origin URL (never its userinfo, path or query), else
    ``None``."""
    split = _split_origin(url.strip())
    return split[0].lower() if split is not None and split[0].isascii() else None


def _parse_github_origin(url: str, *, host: Optional[str] = None) -> Optional[str]:
    """``owner/repo`` for an HTTPS / ``git://`` / SCP-SSH / ``ssh://`` remote URL on exactly ``host``, else ``None``.

    ``host`` defaults to ``github.com``; the URL host is compared ASCII-only and case-insensitively (a non-ASCII
    host such as ``\u212a.example.com`` never folds onto ``k.example.com``). Userinfo is ignored, and so is an
    origin's port unless ``host`` itself carries one (a GHES ``host:port`` needs exactly that origin port).
    """
    raw = url.strip() if isinstance(url, str) else ""
    split = _split_origin(raw)
    expected, origin = host or DEFAULT_GITHUB_HOST, _origin_host(raw) or ""
    on_host = origin == expected or (":" not in expected and origin.partition(":")[0] == expected)
    if split is None or not on_host or not _userinfo_fits_scheme(raw):
        return None
    try:
        if host is None:
            return normalize_repo("https://github.com/" + split[1])[0]
        return parse_forge_repo_spec(
            f"https://{host}/{split[1]}", default_host=DEFAULT_GITHUB_HOST, host=host, max_segments=2,
        )[0]
    except ValueError:
        return None


def _git_origin_url(path: Path) -> Optional[str]:
    """The checkout's raw ``origin`` URL (``None`` when not a checkout or no ``origin`` remote)."""
    if not (path / ".git").exists():
        return None
    proc = _facade._run_git_ro(["remote", "get-url", "origin"], cwd=path)
    if proc.returncode != 0:
        return None
    return (proc.stdout or "").strip() or None


def _git_origin_owner_repo(path: Path, host: Optional[str] = None) -> Optional[str]:
    """``owner/repo`` of the checkout's ``origin`` remote on ``host`` (``None`` when absent or another forge)."""
    url = _git_origin_url(path)
    return None if url is None else _parse_github_origin(url, host=host)


def _assert_origin_on_host(checkout: Path, host: Optional[str]) -> None:
    """A checkout's network ``origin`` must live on exactly ``host`` (github.com when ``None``).

    A GitHub Enterprise checkout's ``origin`` (when it has one) must always parse on ``host``; on github.com a
    filesystem-path origin (e.g. a local bare mirror) stays allowed, while a network origin must parse as a
    repository on github.com (a host-only match such as ``https://github.com/../x`` is refused, as is any foreign or
    lookalike forge).
    """
    url = _git_origin_url(checkout)
    if url is None or (host is None and not is_network_remote_url(url)):
        return
    if _parse_github_origin(url, host=host) is None:
        # Never echo ``url``: its userinfo may carry a password or token.
        raise ValueError(
            f"Checkout path {checkout} has an origin remote that is not a repository on {host or DEFAULT_GITHUB_HOST}"
        )


def _refuse_malformed_network_origin(checkout: Path) -> None:
    """Path-only registration (no repo, no explicit ``local_only``) infers a local-only repository only for a
    checkout without a network ``origin`` (none, or a filesystem mirror) or with a github.com repository origin; a
    malformed network origin such as ``https://github.com/not-a-repository`` fails closed instead of downgrading."""
    url = _git_origin_url(checkout)
    if url is not None and is_network_remote_url(url) and _parse_github_origin(url) is None:
        # Never echo ``url``: its userinfo may carry a password or token.
        raise ValueError(
            f"Checkout path {checkout} has a network origin remote that is not a repository on {DEFAULT_GITHUB_HOST}; "
            "pass the repository explicitly (with --host for GitHub Enterprise) or request a local-only registration"
        )


def _same_repo(candidate: Any, full_repo: str) -> bool:
    """Case-insensitive ``owner/repo`` identity; anything that is not a string never matches."""
    return isinstance(candidate, str) and candidate.strip().lower() == full_repo.lower()


def _stored_host(entry: Any) -> Optional[str]:
    """The entry's non-default ``host`` lowercased (``None`` for github.com, local-only or no host)."""
    raw = entry.get("host") if isinstance(entry, dict) else None
    host = raw.strip().lower() if isinstance(raw, str) else None
    return None if not host or host == "github.com" else host


def _forge_name(host: Optional[str], local_only: bool, forge: Optional[str] = None) -> str:
    if local_only:
        return "local-only"
    default = DEFAULT_GITLAB_HOST if forge == "gitlab" else DEFAULT_GITHUB_HOST
    return f"{forge} ({host or default})" if forge and forge != "github" else host or default


def _stored_forge(entry: Any) -> Optional[str]:
    try:
        return resolve_repo_forge_id(entry)
    except ValueError:
        return None


def _assert_registry_identity(
    repos: dict[str, Any], slug: str, full_repo: str, host: Optional[str] = None, local_only: bool = False,
    forge: Optional[str] = None,
) -> None:
    """Fail closed unless ``slug`` is free or held by ``full_repo`` on the same forge, and no other key holds it.

    ``normalize_repo`` is many-to-one (``a-b/c`` and ``a/b-c`` share ``a-b-c``; long slugs truncate at 64), so a
    matching key never proves identity: the stored ``repo`` must, and an unidentifiable occupant is refused. The
    same ``owner/repo`` on another forge (local-only, github.com or a GitHub Enterprise host) is a different
    repository.
    """
    if slug in repos:
        entry = repos[slug]
        stored = entry.get("repo") if isinstance(entry, dict) else None
        if not _same_repo(stored, full_repo):
            shown = stored.strip() if isinstance(stored, str) and stored.strip() else "an unidentifiable entry"
            raise ValueError(
                f"Registry slug {slug!r} is already registered to {shown!r}; refusing to register {full_repo}"
            )
        stored_local, stored_forge = is_local_only_repo(entry), _stored_forge(entry)
        forge = forge or ("local" if local_only else "github")
        if stored_local != local_only or _stored_host(entry) != host or stored_forge != forge:
            raise ValueError(
                f"Registry slug {slug!r} is already registered to {full_repo} on "
                f"{_forge_name(_stored_host(entry), stored_local, stored_forge)}; refusing to register it on "
                f"{_forge_name(host, local_only, forge)}"
            )
    for other_slug, entry in repos.items():
        if other_slug != slug and isinstance(entry, dict) and _same_repo(entry.get("repo"), full_repo):
            raise ValueError(f"Repository {full_repo} is already registered under slug {other_slug!r}")


def _assert_origin_consistent(checkout: Path, origin: Optional[str], full_repo: str) -> None:
    """A checkout whose GitHub ``origin`` names another repository is never adopted (no clone would fix it)."""
    if origin is not None and not _same_repo(origin, full_repo):
        raise ValueError(f"Checkout path {checkout} has origin {origin}, not {full_repo}")


def _canonical_path(path: Any) -> Path:
    """Absolute path with every symlinked component resolved; never raises on loops or missing targets."""
    return Path(os.path.realpath(Path(path).expanduser()))


def _claimed(path: Path, other_registered_paths: Any) -> bool:
    """Whether ``path`` *or any symlink alias of it* is the canonical checkout of another Repository."""
    return _canonical_path(path) in other_registered_paths


def _split_checkout_name(full_repo: str) -> tuple[str, str]:
    owner, _, name = full_repo.partition("/")
    for part in (owner, name):
        if part in ("", ".", "..") or "/" in part or "\\" in part:
            raise ValueError(f"Invalid repository {full_repo!r} for a checkout path (path traversal)")
    return owner, name


def _saved_checkout(existing_entry: Any, other_registered_paths: Any) -> Optional[Path]:
    saved = existing_entry.get("path") if isinstance(existing_entry, dict) else None
    if not isinstance(saved, str) or not saved.strip():
        return None
    resolved = _canonical_path(saved)
    return None if _claimed(resolved, other_registered_paths) else resolved


def choose_default_checkout_path(
    full_repo: str,
    repos_root: Path,
    *,
    explicit_local_path: Optional[str] = None,
    existing_entry: Optional[dict[str, Any]] = None,
    other_registered_paths: Any = frozenset(),
    legacy_exists: bool = False,
    legacy_origin: Optional[str] = None,
    qualified_exists: bool = False,
    qualified_origin: Optional[str] = None,
) -> Path:
    """Decide the local checkout for ``full_repo``; raise ``ValueError`` instead of colliding.

    Order: explicit ``local_path`` > the entry's saved ``path`` > an existing ``<repos_root>/<name>`` whose
    ``origin`` is this repository > ``<repos_root>/<owner>/<name>``. A path whose canonical (symlink-resolved)
    form is claimed by another registered Repository is never returned, and the qualified default fails closed
    when occupied by an unrelated checkout, directory, file or dangling symlink.
    """
    owner, name = _split_checkout_name(full_repo)
    if explicit_local_path:
        target = _canonical_path(explicit_local_path)
        if _claimed(target, other_registered_paths):
            raise ValueError(f"Checkout path {target} is already registered to another Repository")
        return target
    saved = _saved_checkout(existing_entry, other_registered_paths)
    if saved is not None:
        return saved
    legacy = repos_root / name
    if legacy_exists and _same_repo(legacy_origin, full_repo) and not _claimed(legacy, other_registered_paths):
        return legacy
    qualified = repos_root / owner / name
    if _claimed(qualified, other_registered_paths):
        raise ValueError(f"Checkout path {qualified} is already registered to another Repository")
    if qualified_exists and not _same_repo(qualified_origin, full_repo):
        raise ValueError(f"Checkout path {qualified} is occupied by an unrelated checkout, directory or file")
    return qualified


def _other_registered_paths(repos: dict[str, Any], slug: str) -> frozenset[Path]:
    paths: set[Path] = set()
    for other_slug, entry in repos.items():
        raw = entry.get("path") if isinstance(entry, dict) else None
        if other_slug != slug and isinstance(raw, str) and raw.strip():
            paths.add(_canonical_path(raw))
    return frozenset(paths)


def _probe_checkout(path: Path, host: Optional[str] = None) -> tuple[bool, Optional[str]]:
    exists = path.exists() or path.is_symlink()
    return exists, (_git_origin_owner_repo(path, host) if exists else None)


def _resolve_checkout(
    full_repo: str, local_path: Optional[str], settings: dict[str, Any], repos: dict[str, Any], slug: str,
    host: Optional[str] = None,
) -> Path:
    """Probe the filesystem/``origin`` remotes and delegate to :func:`choose_default_checkout_path`."""
    repos_root = _canonical_path(str(settings.get("repos_root") or "~/dev"))
    owner, name = _split_checkout_name(full_repo)
    probes: dict[str, Any] = {}
    if not local_path:
        legacy_exists, legacy_origin = _probe_checkout(repos_root / name, host)
        qualified_exists, qualified_origin = _probe_checkout(repos_root / owner / name, host)
        probes = {
            "legacy_exists": legacy_exists, "legacy_origin": legacy_origin,
            "qualified_exists": qualified_exists, "qualified_origin": qualified_origin,
        }
    existing = repos.get(slug)
    checkout = choose_default_checkout_path(
        full_repo,
        repos_root,
        explicit_local_path=local_path,
        existing_entry=existing if isinstance(existing, dict) else None,
        other_registered_paths=_other_registered_paths(repos, slug),
        **probes,
    )
    _assert_origin_on_host(checkout, host)
    _assert_origin_consistent(checkout, _git_origin_owner_repo(checkout, host), full_repo)
    return checkout


def _assert_checkout_unclaimed(checkout: Path, repos: dict[str, Any], slug: str) -> None:
    """Re-check under ``repos_store_lock()`` that no other Repository claimed ``checkout`` meanwhile."""
    if _claimed(checkout, _other_registered_paths(repos, slug)):
        raise ValueError(f"Checkout path {checkout} is already registered to another Repository")


def _ensure_local_clone(full_repo: str, checkout: Path, clone: bool, host: Optional[str] = None) -> bool:
    """Clone `full_repo` into `checkout` when requested and missing; returns whether it cloned."""
    if not clone or (checkout / ".git").exists():
        return False
    checkout.parent.mkdir(parents=True, exist_ok=True)
    target = gh_repo_arg(full_repo, host)
    proc = _facade._run_gh(["repo", "clone", target, str(checkout)], **gh_call_kwargs(host, timeout=120))
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"gh repo clone {target} failed: {err}")
    return True


def _offline_remote_info(full_repo: str, host: Optional[str] = None) -> dict[str, Any]:
    return {
        "repo": full_repo,
        "url": _web_url(full_repo, host),
        "default_branch": "main",
        "required_checks": [],
        "has_required_checks": False,
    }


def _refresh_inherited_options(
    existing: dict[str, Any],
    options: tuple[str, str, Any],
    *,
    merge_policy: Optional[str],
    publish_policy: Any,
    max_retries: Any,
) -> tuple[str, str, Any]:
    """Re-apply inherited (non-explicit) options from the freshly re-read registry entry."""
    policy, publish, rounds = options
    if merge_policy is None and existing.get("merge_policy"):
        policy = str(existing["merge_policy"])
    if publish_policy is _UNSET and "publish_policy" in existing:
        publish = resolve_publish_policy(repo=existing)
    inherited = _existing_max_retries(existing) if max_retries is _UNSET else None
    if inherited is not None:
        rounds = inherited
    return policy, publish, rounds


def _resolve_local_identity(spec: str, local_path: Optional[str], host: Optional[str]) -> tuple[str, str]:
    """``(local/<name>, slug)`` for a local-only registration; fail closed on a host, missing path or foreign name."""
    if host is not None:
        raise ValueError("host applies only to GitHub / GitHub Enterprise repositories, not to a local-only repository")
    if not local_path:
        raise ValueError("a local-only repository needs local_path (an existing Git checkout)")
    name = spec or derive_local_repo_name(_canonical_path(local_path).name)[0]
    if not is_local_repo_name(name):
        raise ValueError(
            f"a local-only repository is named '{LOCAL_REPO_OWNER}/<name>' with a letter or digit in <name>; "
            f"got {name!r}"
        )
    return normalize_repo(f"{LOCAL_REPO_OWNER}/{name.split('/', 1)[1]}")


def _validated_forge(forge: Any) -> Optional[str]:
    if forge is None or (isinstance(forge, str) and forge in FORGE_IDS):
        return forge
    raise ValueError(f"forge must be one of {', '.join(FORGE_IDS)}; got {forge!r}")


def infer_add_forge(spec: str, host: Optional[str]) -> str:
    """The forge of a remote registration without an explicit ``forge``: ``github`` for a bare path, the known
    forge of a ``github.com`` / ``gitlab.com`` host or URL; any other ``host`` or URL host fails closed (ambiguous)."""
    if host is not None and infer_forge_from_url_host(host) is None:
        raise ValueError(f"host {host!r} needs an explicit forge (github or gitlab); refusing to guess")
    url_host = parse_forge_repo_spec(spec, default_host=None, host=host)[2]
    if url_host is None:
        return "github"
    inferred = infer_forge_from_url_host(url_host)
    if inferred is None:
        raise ValueError(
            f"cannot infer the forge of self-hosted {url_host!r}; pass an explicit forge (--forge / forge=): "
            "github for GitHub Enterprise, or gitlab"
        )
    return inferred


def _refuse_known_host_conflict(spec: str, host: Optional[str], forge: str) -> None:
    """Fail closed when an explicit remote ``forge`` contradicts the known forge of the URL host or ``host``
    (``github.com`` is GitHub, ``gitlab.com`` is GitLab); self-hosted hosts carry no known forge."""
    known = infer_forge_from_url_host(parse_forge_repo_spec(spec, default_host=None, host=host)[2])
    if known is not None and known != forge:
        raise ValueError(f"forge {forge!r} contradicts the {known} host of {spec or host!r}; pass forge={known!r}")


def resolve_add_identity(
    repo_spec: Any, *, host: Optional[str] = None, local_only: Any = False, local_path: Optional[str] = None,
    forge: Any = None,
) -> tuple[str, str, Optional[str], bool, str]:
    """``(full_repo, slug, host, local_only, forge)`` for `add_repo` (pure apart from resolving ``local_path``).

    Local-only (forge ``local``) when ``forge="local"``, ``local_only=True``, ``repo_spec`` is ``local/<name>``, or
    ``repo_spec`` is omitted with a ``local_path``. Otherwise the forge is explicit or inferred (`infer_add_forge`);
    ``github`` parses ``owner/repo`` and ``gitlab`` a ``group/.../repo`` path through the forge's adapter
    (`ForgeAdapter.parse_spec`), each with an optional self-hosted ``host[:port]`` (GitHub Enterprise / GitLab). ``host`` is ``None`` on the forge's default host.
    """
    if repo_spec is not None and not isinstance(repo_spec, str):
        raise ValueError(f"repo must be a string; got {type(repo_spec).__name__}")
    if not isinstance(local_only, bool):
        raise ValueError(f"local_only must be a boolean; got {local_only!r}")
    forge = _validated_forge(forge)
    spec = repo_spec or ""
    if not (local_only or spec or forge) and local_path:
        _refuse_malformed_network_origin(_canonical_path(local_path))
    is_local = local_only or forge == "local" or is_local_repo_name(spec) or (not spec and local_path)
    if is_local:
        if forge not in (None, "local"):
            raise ValueError(f"a local-only repository is on the local forge, not {forge!r}")
        full_repo, slug = _resolve_local_identity(spec, local_path, host)
        return full_repo, slug, None, True, "local"
    if forge is None:
        forge = infer_add_forge(spec, host)
    else:
        _refuse_known_host_conflict(spec, host, forge)
    if forge == "github":
        ident = FORGE_REGISTRY.get("github").parse_spec(spec, host=host)
        full_repo, slug, resolved_host = ident.path, ident.slug, ident.host
    else:
        full_repo, slug, resolved_host = parse_forge_repo_spec(spec, default_host=DEFAULT_GITLAB_HOST, host=host)
    if has_local_owner(full_repo):
        raise ValueError(
            f"the '{LOCAL_REPO_OWNER}/' owner is reserved for local-only repositories; refusing remote {spec!r}"
        )
    return full_repo, slug, resolved_host, False, forge


def _is_git_checkout(path: Path) -> bool:
    if not path.is_dir() or not (path / ".git").exists():
        return False
    proc = _facade._run_git_ro(["rev-parse", "--is-inside-work-tree"], cwd=path)
    return proc.returncode == 0 and (proc.stdout or "").strip() == "true"


def _local_checkout(local_path: Optional[str], repos: dict[str, Any], slug: str) -> Path:
    checkout = _canonical_path(local_path)
    if _claimed(checkout, _other_registered_paths(repos, slug)):
        raise ValueError(f"Checkout path {checkout} is already registered to another Repository")
    if not _is_git_checkout(checkout):
        raise ValueError(f"local_path {checkout} is not an existing Git repository")
    return checkout


def _local_remote_info(full_repo: str, checkout: Path) -> dict[str, Any]:
    """Offline registration facts for a local-only checkout: no URL, no required checks, branch from ``HEAD``."""
    head = _facade._run_git_ro(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=checkout)
    try:
        branch = validate_default_branch(head.stdout.strip()) if head.returncode == 0 else "main"
    except ValueError:
        branch = "main"
    return {"repo": full_repo, "url": None, "default_branch": branch, "required_checks": [], "has_required_checks": False}


def _forge_remote_info(ident: RepoIdentity, checkout: Path, inspect_remote: bool) -> dict[str, Any]:
    """Registration facts from a non-GitHub Forge Adapter (`ForgeAdapter.inspect_repo`), or offline ones."""
    adapter = FORGE_REGISTRY.get(ident.forge)
    if not inspect_remote:
        return {"repo": ident.path, "url": adapter.repo_url(ident), "default_branch": "main", "required_checks": [],
                "has_required_checks": False}
    meta = adapter.inspect_repo(ident, checkout=checkout if checkout.exists() else None)
    return {"repo": ident.path, "url": meta.url or adapter.repo_url(ident), "default_branch": meta.default_branch,
            "required_checks": [], "has_required_checks": bool(meta.has_required_checks)}


def _prepare_forge_checkout(
    ident: RepoIdentity, local_path: Optional[str], settings: dict[str, Any], repos: dict[str, Any], *,
    clone: bool, inspect_remote: bool,
) -> tuple[Path, bool, dict[str, Any]]:
    """`_prepare_checkout` for a GitLab repository: its adapter parses ``origin`` and clones (never ``gh``)."""
    saved = _saved_checkout(repos.get(ident.slug), _other_registered_paths(repos, ident.slug))
    if local_path:
        checkout = _canonical_path(local_path)
    elif saved is not None:
        checkout = saved
    else:
        checkout = _canonical_path(str(settings.get("repos_root") or "~/dev")).joinpath(*ident.path.split("/"))
    _assert_checkout_unclaimed(checkout, repos, ident.slug)
    adapter = FORGE_REGISTRY.get(ident.forge)
    cloned = False
    if (checkout / ".git").exists():
        url = _git_origin_url(checkout)
        origin = adapter.parse_origin_url(url) if url else None
        if url is not None and is_network_remote_url(url) and (
            origin is None or origin.path.lower() != ident.path.lower() or origin.host != ident.host
        ):
            raise ValueError(f"Checkout path {checkout} has an origin remote that is not {ident.path} on {ident.forge}")
    try:
        if clone and not (checkout / ".git").exists():
            checkout.parent.mkdir(parents=True, exist_ok=True)
            adapter.clone_repo(ident, checkout)
            cloned = True
        return checkout, cloned, _forge_remote_info(ident, checkout, inspect_remote)
    except (ForgeError, OSError) as exc:  # fail closed before any registry write, as a clean refusal
        raise ValueError(f"cannot register {ident.path} on {ident.forge}: {exc}") from None


def _prepare_checkout(
    full_repo: str, slug: str, local_path: Optional[str], settings: dict[str, Any], repos: dict[str, Any], *,
    host: Optional[str], local_only: bool, clone: bool, inspect_remote: bool, forge: str = "github",
) -> tuple[Path, bool, dict[str, Any]]:
    """``(checkout, cloned, remote_info)``; a local-only repository never touches ``gh`` or the network."""
    if local_only:
        checkout = _local_checkout(local_path, repos, slug)
        return checkout, False, _local_remote_info(full_repo, checkout)
    if forge != "github":
        ident = RepoIdentity(forge=forge, host=host, path=full_repo, slug=slug)
        return _prepare_forge_checkout(ident, local_path, settings, repos, clone=clone, inspect_remote=inspect_remote)
    checkout = _resolve_checkout(full_repo, local_path, settings, repos, slug, host)
    cloned = _ensure_local_clone(full_repo, checkout, clone, host)
    if inspect_remote:
        remote_info = _facade.inspect_github_repo(full_repo, **gh_call_kwargs(host))
    else:
        remote_info = _offline_remote_info(full_repo, host)
    return checkout, cloned, remote_info


def _local_publish_policy(local_only: bool, publish_policy: Any, publish: str) -> str:
    """A local-only repository always persists ``ask``; an explicit ``auto`` fails closed before any write."""
    if not local_only:
        return publish
    if publish_policy is not _UNSET and publish == "auto":
        raise ValueError("publish_policy 'auto' is not allowed on a local-only repository (no remote to publish to)")
    return "ask"


def add_repo(
    repo_spec: Optional[str] = None,
    *,
    local_path: Optional[str] = None,
    merge_policy: Optional[str] = None,
    max_retries: Any = _UNSET,
    clone: bool = True,
    inspect_remote: bool = True,
    default_branch: Optional[str] = None,
    design_provider: Any = _UNSET,
    design_approval: Any = _UNSET,
    publish_policy: Any = _UNSET,
    gate_verify_on_ci: Any = _UNSET,
    overlap_rebase_policy: Any = _UNSET,
    generated_rebuild_command: Any = _UNSET,
    merge_method: Any = _UNSET,
    o11y_check: Any = _UNSET,
    flag_audit: Any = _UNSET,
    host: Optional[str] = None,
    local_only: bool = False,
    forge: Optional[str] = None,
) -> dict[str, Any]:
    """Register a GitHub, GitHub Enterprise, GitLab or local-only Git repository with Factonio and anchor a Hermes
    Project.

    Re-running on an already-registered repository preserves existing per-repo overrides
    (merge policy, merge method, publish policy, Retry limit, default branch, design settings, CI contract, models)
    unless explicitly overridden by the caller. An omitted ``max_retries`` inherits (a historical persisted
    ``max_fix_rounds`` still reads), while ``None`` or an invalid value fails closed before any side effect; the
    written entry carries only ``max_retries``.

    Every new entry persists an explicit ``forge`` (`resolve_add_identity`): ``host`` or a self-hosted URL needs
    an explicit ``forge`` (a GitHub Enterprise or GitLab host, optionally ``host:port``), persisted only when it is
    not the forge's default host. A ``gitlab`` repository accepts ``group/subgroup/.../repo`` paths and is
    inspected and cloned through its Forge Adapter (``glab``). A local-only repository (``forge="local"``,
    ``local_only``, ``local/<name>``, or no ``repo_spec`` with ``local_path``) needs an existing Git checkout, never
    calls a forge CLI, and persists ``local_only: true`` with ``publish_policy: ask`` (``auto`` fails closed).
    """
    full_repo, slug, host, local_only, forge = resolve_add_identity(
        repo_spec, host=host, local_only=local_only, local_path=local_path, forge=forge
    )
    settings = load_settings(use_root=True)

    current_repos = list_repos()
    _assert_registry_identity(current_repos, slug, full_repo, host, local_only, forge)
    existing: dict[str, Any] = current_repos.get(slug) or {}

    # Validate every explicit argument before any side effects (clone, project, disk writes).
    if max_retries is not _UNSET:
        max_retries = validate_retry_limit(max_retries)
    policy, publish, rounds = _resolve_add_repo_options(
        existing, settings, merge_policy=merge_policy, publish_policy=publish_policy, max_retries=max_retries
    )
    options = (policy, _local_publish_policy(local_only, publish_policy, publish), rounds)
    explicit_branch = validate_default_branch(default_branch) if default_branch is not None else None
    design_updates: dict[str, Any] = dict(_resolve_design_updates(design_provider, design_approval))
    design_updates.update(_validate_editable_fields({
        k: v for k, v in (
            ("gate_verify_on_ci", gate_verify_on_ci),
            ("overlap_rebase_policy", overlap_rebase_policy),
            ("generated_rebuild_command", generated_rebuild_command),
            ("merge_method", merge_method),
            ("o11y_check", o11y_check),
            ("flag_audit", flag_audit),
        ) if v is not _UNSET
    }))

    checkout, cloned, remote_info = _prepare_checkout(
        full_repo, slug, local_path, settings, current_repos,
        host=host, local_only=local_only, clone=clone, inspect_remote=inspect_remote, forge=forge,
    )
    project_slug = _ensure_hermes_project(slug, full_repo, checkout) if checkout.exists() else None

    # Re-read the live store under the transaction lock so concurrent writers that
    # landed during the (slow, unlocked) clone/inspect above are merged, not clobbered.
    with repos_store_lock():
        repos = list_repos()
        _assert_registry_identity(repos, slug, full_repo, host, local_only, forge)
        _assert_checkout_unclaimed(checkout, repos, slug)
        existing = repos.get(slug) or {}
        policy, publish, rounds = _refresh_inherited_options(
            existing, options, merge_policy=merge_policy, publish_policy=publish_policy, max_retries=max_retries
        )
        entry = _build_added_entry(
            existing,
            slug=slug,
            full_repo=full_repo,
            remote_info=remote_info,
            checkout=checkout,
            project_slug=project_slug,
            explicit_branch=explicit_branch,
            policy=policy,
            rounds=rounds,
            design_updates=design_updates,
            publish_policy=_local_publish_policy(local_only, _UNSET, publish),
        )
        _apply_forge_identity(entry, host=host, local_only=local_only, forge=forge)
        repos[slug] = entry
        save_settings({"repos": repos})

    return {
        "ok": True,
        "cloned": cloned,
        "repo": entry,
    }


def _apply_forge_identity(entry: dict[str, Any], *, host: Optional[str], local_only: bool, forge: str) -> None:
    """Persist the explicit ``forge``, ``host`` only off the forge's default host and ``local_only`` only for
    local-only repositories."""
    entry.pop("host", None)
    entry.pop("local_only", None)
    entry["forge"] = forge
    if local_only:
        entry["local_only"] = True
    elif host is not None:
        entry["host"] = host


def _build_added_entry(
    existing: dict[str, Any],
    *,
    slug: str,
    full_repo: str,
    remote_info: dict[str, Any],
    checkout: Path,
    project_slug: Optional[str],
    explicit_branch: Optional[str],
    policy: Any,
    rounds: Any,
    design_updates: dict[str, Any],
    publish_policy: str = "ask",
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        **existing,
        "slug": slug,
        "repo": full_repo,
        "url": remote_info["url"],
        "path": str(checkout),
        "project_slug": project_slug or existing.get("project_slug") or slug,
        "default_branch": explicit_branch or existing.get("default_branch") or remote_info["default_branch"],
        "has_required_checks": bool(remote_info["has_required_checks"]),
        "required_checks": list(remote_info["required_checks"]),
        "merge_policy": policy,
        "publish_policy": publish_policy,
        "max_retries": rounds,
        "ci_contract": existing.get("ci_contract") or "auto",
    }
    entry.pop("max_fix_rounds", None)
    for field, value in design_updates.items():
        if value is None:
            entry.pop(field, None)
        else:
            entry[field] = value
    return entry


def _migrate_retry_limit_key(entry: dict[str, Any]) -> None:
    """Rewrite a historical ``max_fix_rounds`` as ``max_retries`` (a present ``max_retries`` keeps precedence)."""
    if "max_fix_rounds" in entry:
        entry.setdefault("max_retries", entry.pop("max_fix_rounds"))


def _refuse_auto_publish_on_local(entry: dict[str, Any], validated: dict[str, Any]) -> None:
    if validated.get("publish_policy") == "auto" and is_local_only_repo(entry):
        raise ValueError(
            f"publish_policy 'auto' is not allowed on local-only repository {entry.get('repo') or entry.get('slug')!r}"
        )


def update_repo(
    slug_or_full: str,
    *,
    merge_policy: Any = _UNSET,
    max_retries: Any = _UNSET,
    default_branch: Any = _UNSET,
    design_provider: Any = _UNSET,
    design_approval: Any = _UNSET,
    default_rigor: Any = _UNSET,
    publish_policy: Any = _UNSET,
    gate_verify_on_ci: Any = _UNSET,
    overlap_rebase_policy: Any = _UNSET,
    generated_rebuild_command: Any = _UNSET,
    merge_method: Any = _UNSET,
    o11y_check: Any = _UNSET,
    flag_audit: Any = _UNSET,
    actor: str = "orchestrator",
) -> dict[str, Any]:
    """Update editable parameters of a registered repository (only fields explicitly supplied).

    ``max_retries`` persists ``max_retries`` and drops any historical ``max_fix_rounds``; ``None`` or an invalid
    value raises ``ValueError`` before any write.

    All supplied values are validated before anything is written (all-or-nothing). The full
    entry (including fields that only lived in config.yaml) is persisted atomically to
    ``plugin-data/factonio/repos.json``. Passing ``None``/``""``/``"inherit"``/``"default"`` for
    ``design_provider``, ``design_approval`` or ``default_rigor`` removes the per-repo override so
    the global default applies; ``gate_verify_on_ci``, ``overlap_rebase_policy`` and ``merge_method`` clear only
    on ``None`` / ``"inherit"`` (``""`` raises); ``generated_rebuild_command`` clears only on ``None``; the
    owner-only opt-ins ``o11y_check`` / ``flag_audit`` never clear (only ``off`` / ``on``; ``None`` raises).

    Every successful write appends one immutable ``update_repo`` `trail.db` row naming the changed fields and
    ``actor`` (``human`` Dashboard, ``cli``, ``orchestrator`` agent tool); values are never recorded.
    """
    found = get_repo(slug_or_full)
    if found is None:
        raise RepoNotFoundError(f"Repository {slug_or_full!r} is not registered.")

    supplied = {
        "merge_policy": merge_policy,
        "merge_method": merge_method,
        "publish_policy": publish_policy,
        "max_retries": max_retries,
        "default_branch": default_branch,
        "design_provider": design_provider,
        "design_approval": design_approval,
        "default_rigor": default_rigor,
        "gate_verify_on_ci": gate_verify_on_ci,
        "overlap_rebase_policy": overlap_rebase_policy,
        "generated_rebuild_command": generated_rebuild_command,
        "o11y_check": o11y_check,
        "flag_audit": flag_audit,
    }
    supplied = {k: v for k, v in supplied.items() if v is not _UNSET}
    if not supplied:
        raise ValueError(
            "At least one editable field must be provided (" + ", ".join(EDITABLE_REPO_FIELDS) + ")."
        )
    validated = _validate_editable_fields(supplied)
    _refuse_auto_publish_on_local(found, validated)

    slug = str(found["slug"])
    # Serialize the whole read-modify-write: re-read the live store while holding the
    # cross-process lock and apply only the supplied fields to the fresh entry.
    with repos_store_lock():
        repos = list_repos()
        base = repos.get(slug)
        if not isinstance(base, dict):
            raise RepoNotFoundError(f"Repository {slug_or_full!r} is not registered.")
        _refuse_auto_publish_on_local(base, validated)
        entry: dict[str, Any] = dict(base)
        entry["slug"] = slug
        for field, value in validated.items():
            if field in CLEARABLE_REPO_FIELDS and value is None:
                entry.pop(field, None)
            else:
                entry[field] = value
        _migrate_retry_limit_key(entry)
        repos[slug] = entry
        save_settings({"repos": repos})

    from ..trail import record_transition

    updated = sorted(validated)
    record_transition(
        "update_repo",
        repo_slug=slug,
        phase="gate",
        actor=actor,
        why=f"Updated repository settings: {', '.join(updated)}",
        evidence={"updated_fields": updated, "repo": entry.get("repo")},
        result="updated",
    )
    return {"ok": True, "repo": entry, "updated_fields": updated}


def remove_repo(slug_or_full: str) -> dict[str, Any]:
    """Remove a repository from Factonio's settings (does not delete local files)."""
    found = get_repo(slug_or_full)
    if found is None:
        return {"ok": False, "error": f"Repository {slug_or_full!r} is not registered."}
    slug = str(found["slug"])
    with repos_store_lock():
        repos = list_repos()
        repos.pop(slug, None)
        save_settings({"repos": repos})
    return {"ok": True, "removed": slug, "repo": found.get("repo")}


def registered_checkout(repo_spec: str) -> tuple[Optional[dict[str, Any]], Optional[Path]]:
    entry = get_repo(repo_spec)
    if entry and entry.get("path"):
        path = Path(str(entry["path"])).expanduser()
        if (path / ".git").exists():
            return entry, path
    return entry, None
