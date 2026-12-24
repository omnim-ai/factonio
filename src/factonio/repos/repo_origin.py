"""Git `origin` URL parsing and origin/registry identity consistency checks for Repository registration."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from ..foundation.ports import RepoIdentity
from ..foundation.git_cli import clean_git_env, run_git_ro
from ..foundation.validators import (
    DEFAULT_GITHUB_HOST, DEFAULT_GITLAB_HOST, parse_forge_repo_spec, is_network_remote_url, normalize_repo,
)

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]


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


def parse_github_origin(url: str, *, host: Optional[str] = None) -> Optional[str]:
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


# The forges' own SSH-over-443 hosts.
_SSH_HOST_ALIASES = {"ssh.github.com": DEFAULT_GITHUB_HOST, "altssh.gitlab.com": DEFAULT_GITLAB_HOST}


def remote_names_repo(url: str, ident: RepoIdentity) -> bool:
    """Whether the network remote ``url`` is the registered Repository on its registered host (GitHub or GitLab, nested
    paths included). An ``http(s)`` URL's port (its scheme's default when it has none) must be the registered one; any
    other port is transport."""
    split = _split_origin(url)
    if split is None or not split[0].isascii():
        return False
    want = ident.host or (DEFAULT_GITLAB_HOST if ident.forge == "gitlab" else DEFAULT_GITHUB_HOST)
    default_port = {"http": "80", "https": "443"}.get(url.partition("://")[0].lower())
    (host, _, port), (want_host, _, want_port) = split[0].lower().partition(":"), want.partition(":")
    if default_port is not None and (port or default_port) != (want_port or default_port):
        return False
    return _SSH_HOST_ALIASES.get(host, host) == want_host and \
        split[1].strip("/").removesuffix(".git").lower() == ident.path.lower()


# The port a URL scheme implies, so an explicit default port still names the same forge host.
_DEFAULT_PORTS: dict[str, str] = {"https": "443", "http": "80", "ssh": "22", "git": "9418"}


def forge_remote_path(url: str, *, forge: str, host: Optional[str]) -> Optional[str]:
    """The lowercased repository path of a network remote URL on exactly the registered forge host, else ``None``.

    Stricter than `parse_github_origin`: the URL's port must be the registered one (or its scheme's default when none
    is registered), because another port can be another forge. Userinfo is ignored and never returned.
    """
    split = _split_origin(url)
    if split is None or not split[0].isascii() or not _userinfo_fits_scheme(url):
        return None
    expected = host or (DEFAULT_GITLAB_HOST if forge == "gitlab" else DEFAULT_GITHUB_HOST)
    port = _DEFAULT_PORTS.get(url.partition("://")[0].lower(), "")
    if split[0].lower() not in (expected, f"{expected}:{port}"):
        return None
    try:
        path = parse_forge_repo_spec(f"https://{expected}/{split[1]}", default_host=expected,
                                     max_segments=2 if forge == "github" else None)[0]
    except ValueError:
        return None
    return path.lower()


def _git_query(checkout: Path, *args: str) -> subprocess.CompletedProcess:
    """One read-only git query on exactly ``checkout`` (never an enclosing repository)."""
    env = {**clean_git_env(), "GIT_CEILING_DIRECTORIES": str(checkout.parent)}
    return run_git_ro(list(args), cwd=checkout, text=False, env=env, capture_errors=True)


def _git_lines(checkout: Path, *args: str) -> Optional[list[str]]:
    """The output lines of one `_git_query`, or ``None`` when git fails."""
    proc = _git_query(checkout, *args)
    if proc.returncode != 0:
        return None
    return os.fsdecode(proc.stdout).removesuffix("\n").split("\n")


def _config_absent(checkout: Path, key: str) -> bool:
    """Whether git positively reports ``key`` unset (exit 1, no output); a value, even an empty one, or any other git
    failure is ``False``. A name git cannot store as a key also exits 1, so nothing can be configured under it."""
    proc = _git_query(checkout, "config", "--get-all", key)
    return proc.returncode == 1 and not proc.stdout


def _effective_urls(checkout: Path, remote: str, *, push_only: bool = False) -> Optional[set[str]]:
    """Every effective push URL of ``remote`` (after ``insteadOf`` / ``pushInsteadOf``), and every fetch URL unless
    ``push_only``; ``None`` when it is missing or git would not use those URLs."""
    if remote not in (_git_lines(checkout, "remote") or []):
        return None
    # Whatever the remote's URLs say, git fetches and pushes a name through its `remotes.<name>` group first, and a
    # `vcs` remote through its own helper.
    if not all(_config_absent(checkout, key) for key in (f"remotes.{remote}", f"remote.{remote}.vcs")):
        return None
    found: set[str] = set()
    for direction in (["--push"],) if push_only else ([], ["--push"]):
        urls = _git_lines(checkout, "remote", "get-url", *direction, "--all", remote)
        if urls is None:
            return None
        found.update(urls)
    return found


def remote_repo_path(checkout: Path, remote: str, *, forge: str, host: Optional[str]) -> Optional[str]:
    """The one repository that every effective fetch and push URL of ``remote`` reaches on the registered host,
    lowercased; ``None`` when it is missing, ambiguous or elsewhere."""
    paths = {forge_remote_path(url, forge=forge, host=host) for url in _effective_urls(checkout, remote) or ()}
    return paths.pop() if len(paths) == 1 else None


def remote_pushes_to_repo(checkout: Path, remote: str, ident: RepoIdentity) -> bool:
    """Whether every effective push URL of ``remote`` is the registered Repository (`remote_names_repo`). A publish never
    uses the fetch URL, which may be a local mirror."""
    urls = _effective_urls(checkout, remote, push_only=True)
    return bool(urls) and all(remote_names_repo(url, ident) for url in urls or ())


def remote_push_path(checkout: Path, remote: str) -> Optional[str]:
    """The one filesystem location every effective push URL of ``remote`` names, else ``None``."""
    urls = _effective_urls(checkout, remote, push_only=True) or set()
    url = urls.pop() if len(urls) == 1 else ""
    return url if url and url.isprintable() and not is_network_remote_url(url) else None


def is_mirror_remote(checkout: Path, remote: str) -> bool:
    """Whether pushing to ``remote`` may mirror every ref: ``False`` only when git reports the setting unset, or reads
    every configured value as a false boolean (``no``, ``off``, ``0``, ...)."""
    key = f"remote.{remote}.mirror"
    if _config_absent(checkout, key):
        return False
    values = _git_lines(checkout, "config", "--type=bool", "--get-all", key)
    return values is None or set(values) != {"false"}


def git_origin_url(path: Path) -> Optional[str]:
    """The checkout's raw ``origin`` URL (``None`` when not a checkout or no ``origin`` remote)."""
    if not (path / ".git").exists():
        return None
    proc = _facade._run_git_ro(["remote", "get-url", "origin"], cwd=path)
    if proc.returncode != 0:
        return None
    return (proc.stdout or "").strip() or None


def git_origin_owner_repo(path: Path, host: Optional[str] = None) -> Optional[str]:
    """``owner/repo`` of the checkout's ``origin`` remote on ``host`` (``None`` when absent or another forge)."""
    url = git_origin_url(path)
    return None if url is None else parse_github_origin(url, host=host)


def assert_origin_on_host(checkout: Path, host: Optional[str]) -> None:
    """A checkout's network ``origin`` must live on exactly ``host`` (github.com when ``None``).

    A GitHub Enterprise checkout's ``origin`` (when it has one) must always parse on ``host``; on github.com a
    filesystem-path origin (e.g. a local bare mirror) stays allowed, while a network origin must parse as a
    repository on github.com (a host-only match such as ``https://github.com/../x`` is refused, as is any foreign or
    lookalike forge).
    """
    url = git_origin_url(checkout)
    if url is None or (host is None and not is_network_remote_url(url)):
        return
    if parse_github_origin(url, host=host) is None:
        # Never echo ``url``: its userinfo may carry a password or token.
        raise ValueError(
            f"Checkout path {checkout} has an origin remote that is not a repository on {host or DEFAULT_GITHUB_HOST}"
        )


def refuse_malformed_network_origin(checkout: Path) -> None:
    """Path-only registration (no repo, no explicit ``local_only``) infers a local-only repository only for a
    checkout without a network ``origin`` (none, or a filesystem mirror) or with a github.com repository origin; a
    malformed network origin such as ``https://github.com/not-a-repository`` fails closed instead of downgrading."""
    url = git_origin_url(checkout)
    if url is not None and is_network_remote_url(url) and parse_github_origin(url) is None:
        # Never echo ``url``: its userinfo may carry a password or token.
        raise ValueError(
            f"Checkout path {checkout} has a network origin remote that is not a repository on {DEFAULT_GITHUB_HOST}; "
            "pass the repository explicitly (with --host for GitHub Enterprise) or request a local-only registration"
        )


def same_repo(candidate: Any, full_repo: str) -> bool:
    """Case-insensitive ``owner/repo`` identity; anything that is not a string never matches."""
    return isinstance(candidate, str) and candidate.strip().lower() == full_repo.lower()


def stored_host(entry: Any) -> Optional[str]:
    """The entry's non-default ``host`` lowercased (``None`` for github.com, local-only or no host)."""
    raw = entry.get("host") if isinstance(entry, dict) else None
    host = raw.strip().lower() if isinstance(raw, str) else None
    return None if not host or host == "github.com" else host


def forge_name(host: Optional[str], local_only: bool, forge: Optional[str] = None) -> str:
    if local_only:
        return "local-only"
    default = DEFAULT_GITLAB_HOST if forge == "gitlab" else DEFAULT_GITHUB_HOST
    return f"{forge} ({host or default})" if forge and forge != "github" else host or default


def assert_origin_consistent(checkout: Path, origin: Optional[str], full_repo: str) -> None:
    """A checkout whose GitHub ``origin`` names another repository is never adopted (no clone would fix it)."""
    if origin is not None and not same_repo(origin, full_repo):
        raise ValueError(f"Checkout path {checkout} has origin {origin}, not {full_repo}")
