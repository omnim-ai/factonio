#!/usr/bin/env python3
"""Disposable, worker-guarded Factonio Dashboard session for Verify workers (#597).

Run from the checkout under review. Each run creates a private Hermes home under an existing safe parent, initializes
its `kanban.db` and `trail.db`, records a `start_workstream` decision and one ready Build Card per Workstream through
Factonio's own Card creation gate, and serves this checkout's Dashboard API router on IPv4 loopback behind a fresh
per-run bearer header. `--scene plan-review` adds a disposable registered Repository with `plan_approval: ask` and
two Workstreams whose Define completed a public `spec.md`: one awaiting the owner's plan review, one whose review asked
for changes. The worker identity, ancestry checks and delegation fence stay in force: reads (status, Cards,
trail, Workstreams, the Inbox and its items) succeed, Inbox actions are not served (404), and owner-only actions
(pause, resume) return the Dashboard's own 403. With `--seed` the run starts instead from one validated declarative
seed (Repositories and specialist policies, Workstreams, Cards, Verify rounds and Trail), written once into this run's
own fresh stores before serving, never with owner authority. Nothing is copied from, or written to, a real Hermes
home; Ctrl-C or SIGTERM stops the listener and removes this run's files.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hmac
import http.client
import json
import os
import pwd
import re
import secrets
import shutil
import signal
import socket
import stat
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

TOOLS_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:  # the seed modules sit next to this script; tests load it by path
    sys.path.insert(0, str(TOOLS_DIR))

from verify_fixture_examples import render_examples  # noqa: E402  (stdlib only, after the path above)
API_PREFIX = "/api/plugins/factonio"
DEFAULT_WORKSTREAM = "verify-demo"
MAX_WORKSTREAMS = 8
RUN_PREFIX = "factonio-verify-"
WORKER_PROFILE = "factonio"
FENCE_MARKER = "HERMES_DELEGATED_CHILD_CONTEXT"
PLAN_SCENE = "plan-review"
PLAN_REPO = "verify/sample"
# The plan-review scene's Workstreams and the plan review state each serves (`GET /v2/workstreams/<name>`).
PLAN_WORKSTREAMS = {"verify-plan": "pending", "verify-plan-revision": "revision_requested"}
PLAN_SPEC = ("# Verify fixture plan\n\n## Goals\n- Rename the sample greeting.\n\n## Proposed work\n- Update "
             "`README.md` and its test.\n\n## Acceptance criteria\n- The greeting reads Hello.\n\n## Task DAG\n"
             "1. `rename`: Rename the greeting (depends on: none)\n")
PLAN_FEEDBACK = "Keep the old greeting as an alias."
# Worker identity the session keeps exactly as inherited (the ancestry probe also still reads the parent processes).
IDENTITY_KEYS = frozenset({"HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKSPACE", "HERMES_KANBAN_RUN_ID",
                           "HERMES_KANBAN_CLAIM_LOCK", "HERMES_TENANT", FENCE_MARKER})
# Store and profile selectors that must never reach the session: it resolves every store from its own home.
DROPPED_KEYS = frozenset({"HERMES_KANBAN_DB", "HERMES_KANBAN_HOME", "HERMES_PROFILE_NAME", "HERMES_MANAGED_DIR"})
# Only these Dashboard routes are served (path below `API_PREFIX`); everything else is 404 after authentication.
ROUTES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GET", re.compile(r"/status")),
    ("GET", re.compile(r"/cards")),
    ("GET", re.compile(r"/trail")),
    ("GET", re.compile(r"/v2/workstreams(?:/[^/]+)?")),
    ("GET", re.compile(r"/v2/inbox(?:/[^/]+)?")),
    ("POST", re.compile(r"/workstreams/[^/]+/(?:pause|resume)")),
)

EPILOG = """\
example (two terminals; `--json` needs curl >= 7.82):
  python3 -B tools/verify_fixture.py --workstream verify-demo --workstream verify-second
    -> one JSON line on stdout once the session is ready:
       {"home": "<disposable HERMES_HOME>", "base_url": "http://127.0.0.1:<port>/api/plugins/factonio",
        "header_file": "<private 0600 curl header file>", "cards": {"verify-demo": "t_...", ...}}
  B=<base_url>; H=<header_file>; W=verify-demo
  curl -q --noproxy '*' -si -H "@$H" "$B/status"                  # 200, "ok": true
  curl -q --noproxy '*' -si "$B/status"                           # 401 (missing, invalid or another run's header)
  curl -q --noproxy '*' -si -H "@$H" "$B/cards?workstream=$W"     # 200, the ready Build Card in "cards"
  curl -q --noproxy '*' -si -H "@$H" "$B/trail?workstream=$W"     # 200, its start_workstream in "decisions"
  curl -q --noproxy '*' -si -H "@$H" "$B/v2/workstreams/$W"       # 200, "paused": false
  curl -q --noproxy '*' -si -H "@$H" "$B/v2/workstreams"          # 200, lists every seeded Workstream
  curl -q --noproxy '*' -si -H "@$H" "$B/v2/inbox?scope=global"   # 200, "items" (empty until a Card needs you), "summary"
  curl -q --noproxy '*' -si -H "@$H" "$B/v2/inbox/<item id>"      # 200 for an open item's "id" (404 once closed)
  curl -q --noproxy '*' -si -H "@$H" --json '{"confirmed":true}' "$B/workstreams/$W/pause"   # 403, owner-only
  (the same POST to .../resume is 403 too; repeat the reads: nothing changed)
  Ctrl-C (or kill -TERM <pid>) stops the session: the listener closes and the home and header file are removed.

plan-review scene (adds "plan_reviews" to the ready record: each Workstream's Define Card and served state):
  python3 -B tools/verify_fixture.py --scene plan-review
  curl -q --noproxy '*' -si -H "@$H" "$B/v2/workstreams/verify-plan"            # 200, "plan_review" "pending"
  curl -q --noproxy '*' -si -H "@$H" "$B/v2/workstreams/verify-plan-revision"   # 200, "revision_requested"
  curl -q --noproxy '*' -si -H "@$H" "$B/v2/inbox?scope=global"   # 200, one "plan_review" item (verify-plan)
  curl -q --noproxy '*' -si -H "@$H" "$B/v2/inbox/<that item id>" # 200, "plan_review": text, digest, actions
    (its approve / request_changes / hold actions are disabled for the worker; POST /plan-decision is not served)
  verify-plan-revision: the owner's recorded request_changes and its ready Define revision; no Inbox item.

seeded sessions (--seed JSON, or --seed - with the JSON on stdin; at most once and never with --workstream):
  The seed is the only input: it is validated whole, then applied once, offline, inside this run's new home before
  the session serves. Each declared Repository is registered without a clone or forge call, with its specialist
  reviewer policy; each Workstream gets one start_workstream, its Cards (stamped targets, parents, Units and
  verdicts, created in declaration order with each Build's lanes right after it), one spawn_verify receipt per
  Verify round and its Trail entries; each numbered Change gets an open Merge Gate snapshot at its Build's head and
  base. Nothing else appears: no default Workstream, no extra Build, no forge refresh and no worker dispatch, even on
  repeated reads. The ready line's "cards" maps each Workstream to its Card ids in creation order; readiness first
  checks the board stores exactly the seeded Cards (archived ones included), then reads back every live Card,
  parent, Unit, target, verdict and Trail decision through the listener. As on a real board, /v2/workstreams lists
  only Workstreams with a live (non-archived) Card: one with no Cards or only archived ones keeps its Trail and
  stored Cards, is absent from that list and its detail answers 404. Repeating a seed starts an independent
  session; nothing is ever reseeded.
  format (JSON objects; a missing, unknown or duplicate key, a non-finite number or a boolean for a number is
  refused):
    {"repos": [{"repo": "owner/name", "specialist_reviewers": [{"id", "name", "role": "required|advisory",
     "brief"}]}], "workstreams": [{"name", "repo": "owner/name" (optional), "cards": [CARD], "trail": [ENTRY]
     (optional)}]}
    CARD   {"id": "t_<8-16 hex>", "phase": define|design|build|verify-code|verify-behavior|verify-formal|
           verify-specialist, "status": triage|todo|ready|running|blocked|scheduled|review|done|archived} plus
           optional "title", "unit", "parents" (earlier Card ids of this Workstream), "verdict" (pass|reject|
           inconclusive, a done check only), "target" (a build Card that is running, blocked, review, done or
           archived) and "verify" (a done build Card with a target). Archived Cards stay out of live lists.
    TARGET {"pr_number": N} (an open Change) or {"branch": "name"} (unpublished), plus "base_branch" and the full
           "head_sha", on the Workstream's repo; Workstreams of one repo naming the same pr_number agree on its
           head_sha and base_branch (each Workstream's newest Build of it counts)
    VERIFY {"code": LANE, "behavior": LANE} (standard) or {"panel": [{"vendor": "openai", "code": LANE,
           "behavior": LANE}, {"vendor": "anthropic", ...}]} (2 to 4 distinct vendors, rigor high), plus optional
           "specialists": [{"reviewer": "<policy id>", "id", "status", "verdict"}] naming each reviewer of the
           repo's policy once. One spawn_verify receipt names every lane.
    LANE   {"id", "status", "verdict"}: a new Card id (never also listed in "cards") that inherits the Build's Unit,
           target and parent; a done lane needs pass, reject or inconclusive, any other status no verdict.
    ENTRY  {"decision": note|approve_design|request_design_revision, "phase": define|design|build|verify, "why"}
           plus optional "card_id" (a Card of this Workstream; a design Card for a Design decision), "result" and
           "evidence" (an object). start_workstream and spawn_verify are generated, never entered.
  limits: 65536 bytes of JSON, 8 Workstreams, 8 Repositories, 8 reviewers per Repository, 128 Cards in all (lanes
  included), 32 Trail entries per Workstream, 8 parents per Card, 2 to 4 panel members, title 200, why 1000 and
  result 80 characters, evidence 4096 bytes nested at most 4 deep; no control characters or Information Barrier
  references in any text. No paths, home selectors or executable input are accepted. An invalid seed exits 2 with a
  diagnostic naming the field and the rule (never its value), before anything is created.
  authority: seeding is not owner authority. The session keeps the worker identity, ancestry and delegation fence;
  every product policy, Card and Trail writer still refuses protected worker-origin writes (in a worker,
  `hermes factonio specialists set <repo> <id> ... --confirm` exits 1, owner-only, even for a Repository's first
  policy), and policy edits, countersigns and Design decisions are not served here (404, nothing changes).
  capture: `python3 -B tools/capture_readme_media.py --serve-only --react real --port "$P" --seed "$S"` takes one
  read-only snapshot of a short-lived seeded session's public reads, stops it, then serves the real React sidebar
  of that snapshot at http://127.0.0.1:$P/__harness/sidebar.html?pane=480 (its Needs you items open). It never
  serves demo data, the session credential or a path, and forwards no action: inside the page every plugin request
  except its snapshot reads (each action and write included) answers 404, and the capture listener itself serves
  only GET (any other HTTP method answers 501 Unsupported method).

""" + render_examples() + """
refusals: an invalid or duplicate --workstream, an invalid or repeated --seed (or one with --workstream or
--scene), or a parent
that is missing, untrusted, or at or inside a real Hermes home (its root above a named profile, an alias, a symlink or a
pinned store included) exits 2 before anything is created; protected paths report `unsafe`. A failed setup (a seeded
store not provably this run's own fresh store included) exits 1 after removing what it created. Display the header
file's contents nowhere: it is this run's only credential.
"""


class Refused(Exception):
    """An admission refusal: exit 2 before anything is created."""


class SetupError(Exception):
    """Setup or readiness failed after the run directory existed: exit 1 after cleanup."""


class Interrupted(BaseException):
    """SIGINT / SIGTERM / SIGHUP."""


# --- facts -------------------------------------------------------------------------------------------------------

Identity = tuple[int, int]


@dataclasses.dataclass(frozen=True)
class Place:
    """One path's spelling (absolute, normalized, never resolved), resolution and filesystem identity."""

    label: str
    spelled: str
    resolved: Optional[str]  # None: resolution failed (loop, permission): indeterminate
    identity: Optional[Identity]  # None: absent


@dataclasses.dataclass(frozen=True)
class ParentFacts:
    place: Place
    traversal: bool
    is_dir: bool
    trusted: bool
    chain: tuple[Identity, ...]  # identities of the resolved parent and every ancestor


@dataclasses.dataclass(frozen=True)
class Fence:
    marker: str  # the inherited `HERMES_DELEGATED_CHILD_CONTEXT` ("" when absent, "1" fences every board)
    root: Optional[str]  # the resolved fenced root the session keeps (inherited, else the protected root home)
    pins: tuple[Place, ...]


def place(label: str, raw: str) -> Place:
    spelled = os.path.normpath(os.path.abspath(os.path.expanduser(raw)))
    try:
        resolved = str(Path(spelled).resolve(strict=False))
    except (OSError, RuntimeError):
        return Place(label, spelled, None, None)
    try:
        st = os.stat(resolved)
    except FileNotFoundError:
        return Place(label, spelled, resolved, None)
    except OSError:
        return Place(label, spelled, None, None)
    return Place(label, spelled, resolved, (st.st_dev, st.st_ino))


def _root_of(home: str) -> str:
    path = Path(os.path.normpath(home))
    return str(path.parent.parent) if path.parent.name == "profiles" else str(path)


def _default_hermes_root() -> Optional[str]:
    try:
        from hermes_constants import get_default_hermes_root
    except ImportError:
        return None
    try:
        return str(get_default_hermes_root())
    except Exception:  # an unresolvable Hermes root is covered by the spelled homes below
        return None


def protected_places(env: Mapping[str, str], user_home: str) -> list[Place]:
    """Every real Hermes home, root and pinned store the original environment names (spelled and resolved)."""
    raw: list[tuple[str, str]] = []
    home = env.get("HERMES_HOME", "").strip()
    if home:
        raw += [("active Hermes home", home), ("root Hermes home", _root_of(home)),
                ("resolved root Hermes home", _root_of(os.path.realpath(home)))]
    hermes_root = _default_hermes_root()
    if hermes_root:
        raw.append(("default Hermes root", hermes_root))
    for key in ("HOME", "HERMES_REAL_HOME"):
        if env.get(key, "").strip():
            raw.append((f"{key}/.hermes", os.path.join(env[key].strip(), ".hermes")))
    raw.append(("user ~/.hermes", os.path.join(user_home, ".hermes")))
    for key in ("HERMES_KANBAN_HOME", "HERMES_KANBAN_WORKSPACES_ROOT", "HERMES_KANBAN_DB"):
        if env.get(key, "").strip():
            raw.append((key, env[key].strip()))
    if env.get("HERMES_KANBAN_DB", "").strip():
        raw.append(("pinned board directory", os.path.dirname(env["HERMES_KANBAN_DB"].strip())))
    marker = env.get(FENCE_MARKER, "").strip()
    if marker and marker != "1":
        raw.append(("delegated root", marker))
    return [place(label, value) for label, value in raw]


def fence_facts(env: Mapping[str, str], protected: Sequence[Place]) -> Fence:
    marker = env.get(FENCE_MARKER, "").strip()
    root_home = next((p for p in protected if p.label == "root Hermes home"), None)
    fallback = root_home or next((p for p in protected if p.label == "user ~/.hermes"), None)
    if marker and marker != "1":
        root = place("delegated root", marker).resolved
    else:
        root = fallback.resolved if fallback else None
    pins = tuple(place("HERMES_KANBAN_DB", env[k].strip()) for k in ("HERMES_KANBAN_DB",) if env.get(k, "").strip())
    return Fence(marker, root, pins)


def _trusted_dir(st: os.stat_result) -> bool:
    """Owned by this user (or root with the sticky bit) and not writable by others unless sticky."""
    sticky = bool(st.st_mode & stat.S_ISVTX)
    owner_ok = st.st_uid == os.getuid() or (st.st_uid == 0 and sticky)
    return owner_ok and (sticky or not st.st_mode & (stat.S_IWGRP | stat.S_IWOTH))


def parent_facts(raw: str) -> ParentFacts:
    here = place("parent", raw)
    traversal = os.pardir in Path(os.path.expanduser(raw)).parts
    chain: list[Identity] = []
    is_dir = trusted = False
    if here.resolved is not None:
        try:
            st = os.stat(here.resolved)
            is_dir, trusted = stat.S_ISDIR(st.st_mode), _trusted_dir(st)
            for ancestor in (Path(here.resolved), *Path(here.resolved).parents):
                a = os.stat(ancestor)
                chain.append((a.st_dev, a.st_ino))
        except OSError:
            is_dir = False
    return ParentFacts(here, traversal, is_dir, trusted, tuple(chain))


def default_parent(user_home: str) -> str:
    """The user's existing cache directory, else the user's home (both are still admitted like an explicit parent)."""
    cache = os.path.join(user_home, ".cache")
    return cache if os.path.isdir(cache) else user_home


# --- pure admission policy ---------------------------------------------------------------------------------------

def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def admit_workstreams(names: Sequence[str], validate: Callable[[str], str]) -> list[str]:
    chosen = list(names) or [DEFAULT_WORKSTREAM]
    if len(chosen) > MAX_WORKSTREAMS:
        raise Refused(f"at most {MAX_WORKSTREAMS} --workstream values are allowed")
    out: list[str] = []
    for name in chosen:
        try:
            valid = validate(name)
        except ValueError as exc:
            raise Refused(f"invalid --workstream {name!r}: {exc}") from None
        if valid in out:
            raise Refused(f"duplicate --workstream {name!r}")
        out.append(valid)
    return out


def admit_seed(values: Sequence[str], workstreams: Sequence[str]) -> Any:
    """The validated plan of the one ``--seed`` (``-``: stdin), or ``None`` without one; `Refused` (exit 2, before
    anything is created) for a repeated seed, a seed with ``--workstream`` or an invalid seed, never echoing it."""
    if not values:
        return None
    from verify_fixture_seed import MAX_SEED_BYTES, SeedError, parse_seed

    if len(values) > 1 or workstreams:
        raise Refused("--seed is given once and never with --workstream")
    raw = sys.stdin.buffer.read(MAX_SEED_BYTES + 1) if values[0] == "-" else \
        values[0].encode("utf-8", "surrogateescape")
    try:
        return parse_seed(raw, github_identity)
    except SeedError as exc:
        raise Refused(f"invalid --seed: {exc}") from None


def github_identity(spec: str) -> tuple[str, str]:
    """The canonical ``(owner/name, slug)`` of a github.com ``owner/name`` (`add_repo`'s own identity resolution);
    ``ValueError`` for anything else (a URL, another host or a local-only name)."""
    from factonio.foundation.validators import OWNER_REPO_RE
    from factonio.repos.registry import resolve_add_identity

    if not OWNER_REPO_RE.fullmatch(spec):
        raise ValueError("not a GitHub owner/name")
    full, slug, host, local_only, _ = resolve_add_identity(spec, forge="github")
    if host is not None or local_only:
        raise ValueError("not a github.com Repository")
    return full, slug


def _protected_hit(parent: Place, chain: Sequence[Identity], protected: Place) -> Optional[str]:
    if protected.resolved is None:
        return f"unsafe: the protected {protected.label} {protected.spelled!r} cannot be resolved"
    spellings = {parent.spelled, parent.resolved or parent.spelled}
    roots = {protected.spelled, protected.resolved}
    if any(_within(s, r) for s in spellings for r in roots) or (protected.identity in chain):
        return f"unsafe: parent {parent.spelled!r} is at or inside the {protected.label} {protected.spelled!r}"
    return None


def admit_parent(parent: ParentFacts, protected: Sequence[Place], fence: Fence) -> None:
    """Refuse a parent at or inside any protected place (spelling, resolution or identity), an unusable parent, or a
    pinned store the session's fence would not keep protected."""
    where = parent.place.spelled
    if parent.traversal or parent.place.resolved is None:
        raise Refused(f"unsafe: parent {where!r} uses '..' or cannot be resolved")
    if not parent.is_dir:
        raise Refused(f"parent {where!r} is not an existing directory")
    if not parent.trusted:
        raise Refused(f"unsafe: parent {where!r} is not owned by this user or is writable by others")
    for item in protected:
        hit = _protected_hit(parent.place, parent.chain, item)
        if hit:
            raise Refused(hit)
    if fence.marker != "1":
        for pin in fence.pins:
            if fence.root is None or pin.resolved is None or not _within(pin.resolved, fence.root):
                raise Refused(f"unsafe: the pinned board {pin.spelled!r} lies outside the delegation fence")


def isolated_env(env: Mapping[str, str], run: Path, protected: Sequence[Place], fence: Fence) -> dict[str, str]:
    """The session's environment: worker identity and the inherited fence kept (a fence on the protected root added
    when none was inherited), every home, store, profile, cache and temp location moved into ``run``."""
    roots = {r for p in protected for r in (p.spelled, p.resolved) if r}

    def live(value: str) -> bool:
        return os.path.isabs(value) and any(_within(os.path.normpath(value), r) for r in roots)

    out = {k: v for k, v in env.items() if k in IDENTITY_KEYS or not (
        k in DROPPED_KEYS or k.startswith("HERMES_SESSION_") or (k.startswith("HERMES_") and live(v)))}
    hermes, tmp = run / "hermes", str(run / "tmp")
    out.update({
        "HOME": str(run / "home"), "HERMES_REAL_HOME": str(run / "home"), "HERMES_HOME": str(hermes),
        "HERMES_PROFILE": WORKER_PROFILE, "HERMES_KANBAN_BOARD": "default",
        "HERMES_KANBAN_WORKSPACES_ROOT": str(hermes / "kanban" / "workspaces"),
        "XDG_CACHE_HOME": str(run / "cache"), "XDG_CONFIG_HOME": str(run / "config"),
        "XDG_DATA_HOME": str(run / "data"), "XDG_STATE_HOME": str(run / "state"),
        "TMPDIR": tmp, "TMP": tmp, "TEMP": tmp, "HERMES_SCRATCH_DIR": tmp,
    })
    if not fence.marker:
        out[FENCE_MARKER] = fence.root or "1"
    return out


def route_allowed(method: str, path: str) -> bool:
    if not path.startswith(API_PREFIX + "/"):
        return False
    rest = path[len(API_PREFIX):]
    return any(method == m and pattern.fullmatch(rest) for m, pattern in ROUTES)


# --- the owned run directory -------------------------------------------------------------------------------------

class OwnedDir:
    """A fresh 0700 child of an admitted parent, removed only while it is still the directory this run created."""

    def __init__(self, parent: ParentFacts, name: str) -> None:
        assert parent.place.resolved is not None and parent.chain
        self.parent_fd = os.open(parent.place.resolved, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        self.name, self.path = name, Path(parent.place.resolved) / name
        try:
            st = os.fstat(self.parent_fd)
            if (st.st_dev, st.st_ino) != parent.chain[0]:
                raise Refused(f"unsafe: parent {parent.place.spelled!r} changed during admission")
            os.mkdir(name, 0o700, dir_fd=self.parent_fd)  # exclusive: an existing entry is never adopted
        except (Refused, OSError):
            os.close(self.parent_fd)
            raise
        try:
            mine = os.stat(name, dir_fd=self.parent_fd, follow_symlinks=False)
        except OSError:
            with contextlib.suppress(OSError):  # still empty: rmdir never removes content
                os.rmdir(name, dir_fd=self.parent_fd)
            os.close(self.parent_fd)
            raise
        self.identity: Identity = (mine.st_dev, mine.st_ino)

    def intact(self) -> bool:
        """Still this run's directory, reachable at the absolute path the session publishes (a renamed ancestor fails)."""
        try:
            held = os.stat(self.name, dir_fd=self.parent_fd, follow_symlinks=False)
            named = os.stat(self.path, follow_symlinks=False)
        except OSError:
            return False
        return (stat.S_ISDIR(held.st_mode) and (held.st_dev, held.st_ino) == (named.st_dev, named.st_ino) == self.identity
                and self.path.resolve() == self.path)

    def remove(self) -> None:
        try:
            st = os.stat(self.name, dir_fd=self.parent_fd, follow_symlinks=False)
            if stat.S_ISDIR(st.st_mode) and (st.st_dev, st.st_ino) == self.identity:
                shutil.rmtree(self.name, dir_fd=self.parent_fd)
            else:
                _err(f"left {str(self.path)!r} in place: it is no longer the directory this run created")
        except FileNotFoundError:
            pass
        finally:
            os.close(self.parent_fd)


# --- session -----------------------------------------------------------------------------------------------------

def _err(message: str) -> None:
    print(f"verify_fixture: {message}", file=sys.stderr, flush=True)


def _make_dirs(run: Path) -> None:
    for sub in ("home", "hermes", "tmp", "cache", "config", "data", "state"):
        (run / sub).mkdir(mode=0o700)
    (run / "hermes" / "kanban" / "workspaces").mkdir(parents=True, mode=0o700)


def verify_isolation(run: Path, fence: Fence) -> None:
    """Every store the session can reach resolves inside ``run``, it runs with worker authority, and the original
    pinned boards stay fenced."""
    from agent.delegation_context import kanban_path_is_fenced
    from hermes_cli import kanban_db

    from factonio.config import config
    from factonio.foundation import store_kanban
    from factonio.trail import store as trail_store

    hermes = run / "hermes"
    effective = {
        "HERMES_HOME": store_kanban.get_hermes_home_path(), "root home": store_kanban.get_root_hermes_home_path(),
        "Kanban home": kanban_db.kanban_home(), "board": store_kanban.resolve_kanban_db_path().parent,
        "Decision Trail": trail_store.trail_db_path().parents[2], "temp dir": Path(tempfile.gettempdir()).parent,
    }
    wrong = sorted(name for name, path in effective.items() if Path(path).resolve() not in (hermes, run))
    if wrong:
        raise SetupError(f"cannot prove isolation: {', '.join(wrong)} resolve outside the disposable home")
    if not config.in_worker_context():
        raise SetupError("cannot prove worker authority for the session")
    if any(not kanban_path_is_fenced(pin.spelled) for pin in fence.pins):
        raise SetupError("the original pinned board would not stay fenced")


def _git_checkout(path: Path) -> None:
    """A real one-commit Git checkout at ``path`` (the scene's registered Repository; nothing is pushed)."""
    import subprocess

    git = ["git", "-c", "user.name=verify-fixture", "-c", "user.email=verify-fixture@example.invalid",
           "-c", "commit.gpgsign=false", "-C", str(path)]
    path.mkdir(parents=True, mode=0o700)
    (path / "README.md").write_text("# sample\nHi\n", encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "README.md"], ["commit", "-qm", "initial"]):
        subprocess.run([*git, *args], check=True, capture_output=True, timeout=60)


def seed_plan_review(run: Path) -> dict[str, dict[str, str]]:
    """The plan-review scene: a registered Repository under plan ``ask`` and, per `PLAN_WORKSTREAMS`, a completed
    canonical Define with a public `spec.md`; the revision Workstream adds the owner's ``request_changes`` (written
    like `orchestrator.plan_decision`, the owner's own write, which a worker cannot make) and its ready Define
    revision."""
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio import trail
    from factonio.config.config import PLUGIN_ID, kanban_spawn_lock, spec_file_path
    from factonio.foundation import store_kanban
    from factonio.metrics import plan_review
    from factonio.orchestrator.plan_gate import read_plan
    from factonio.repos import add_repo, update_repo

    _git_checkout(run / "home" / "dev" / "sample")
    slug = str(add_repo(PLAN_REPO, local_path=str(run / "home" / "dev" / "sample"), clone=False,
                        inspect_remote=False)["repo"]["slug"])
    update_repo(slug, plan_approval="ask", actor="human")
    board, out = store_kanban.resolve_kanban_db_path(), {}
    for ws, state in PLAN_WORKSTREAMS.items():
        trail.log_decision("start_workstream", workstream=ws, repo_slug=slug, phase="define", result="spawned",
                           evidence={"mode": "feature"}, why="Disposable Verify fixture (tools/verify_fixture.py)")
        card_kw: dict[str, Any] = dict(
            workstream=ws, assignee=WORKER_PROFILE, created_by=PLUGIN_ID, skills=["factonio:define"],
            body=f"- Repository: `{PLAN_REPO}`\nSeeded by tools/verify_fixture.py; never dispatched.")
        with kanban_spawn_lock(board), store_kanban.open_board() as conn:
            card = str(store_kanban.create_workstream_task(conn, title=f"[define] {ws}: plan review", **card_kw))
        spec = spec_file_path(ws)
        spec.parent.mkdir(parents=True, exist_ok=True)
        spec.write_text(PLAN_SPEC, encoding="utf-8")
        with connect_closing() as conn:
            if kanban_db.claim_task(conn, card) is None or not kanban_db.complete_task(conn, card, summary="plan"):
                raise SetupError(f"the Define Card of {ws!r} could not be completed")
        out[ws] = {"define_card": card, "state": state}
        if state == "revision_requested":
            facts, view, _ = read_plan(ws)
            if view is None or view["state"] != "pending":
                raise SetupError(f"the plan of {ws!r} is not pending review")
            row = trail.log_decision(
                plan_review.PLAN_DECISION, workstream=ws, repo_slug=slug, phase="define", card_id=card, actor="human",
                why="Owner request changes (seeded by tools/verify_fixture.py)", result="changes_requested",
                evidence=plan_review.decision_evidence(facts, view, "request_changes", PLAN_FEEDBACK))
            with kanban_spawn_lock(board), store_kanban.open_board() as conn:
                out[ws]["revision_card"] = str(store_kanban.create_workstream_task(
                    conn, title=f"[define] {ws}: plan review (plan revision)", **card_kw,
                    idempotency_key=plan_review.revision_key(str(row["id"]))))
    return out


def seed(names: Sequence[str]) -> dict[str, str]:
    """Initialize both stores and give each Workstream its `start_workstream` decision and one ready Build Card."""
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio import trail
    from factonio.config.config import kanban_spawn_lock
    from factonio.foundation import store_kanban
    from factonio.trail.store import connect as trail_connect

    with connect_closing():
        pass
    trail_connect(create=True).close()
    board = store_kanban.resolve_kanban_db_path()
    cards: dict[str, str] = {}
    for ws in names:
        row = trail.record_transition("start_workstream", workstream=ws, phase="build", result="spawned",
                                      why="Disposable Verify fixture (tools/verify_fixture.py)")
        if not row or not row.get("id"):
            raise SetupError(f"the start_workstream decision for {ws!r} was not recorded")
        with kanban_spawn_lock(board), store_kanban.open_board() as conn:
            cards[ws] = str(store_kanban.create_workstream_task(
                conn, workstream=ws, title=f"[build] {ws}: disposable Verify fixture", assignee=WORKER_PROFILE,
                skills=["factonio:build"], body="Seeded by tools/verify_fixture.py; never dispatched."))
    return cards


def seed_plan(plan: Any, run: Path, owned: OwnedDir, fence: Fence) -> dict[str, list[str]]:
    """Materialize the validated seed ``plan`` once, inside this run's own home, then prove again that every store
    resolves there, that the session still has worker authority and that the original boards stay fenced (the seeded
    writes never needed, and never got, owner authority). ``{workstream: Card ids in creation order}``."""
    from verify_fixture_store import materialize

    materialize(plan, owned)
    verify_isolation(run, fence)
    if not owned.intact():
        raise SetupError("the run directory was replaced while seeding")
    return {ws.name: [card.id for card in ws.cards] for ws in plan.workstreams}


def _no_kick(*args: Any, **kwargs: Any) -> None:
    return None


def confine_background_io() -> Callable[[], None]:
    """Reads may kick a forge Merge Gate refresh or the summary drainer on a daemon thread; this session is offline,
    so in this process both kicks start nothing. Returns the undo (in-process callers restore the product's own)."""
    from factonio import repos, summaries

    saved = repos.kick_gate_refresh_if_due, summaries.kick_drainer_if_pending
    repos.kick_gate_refresh_if_due = summaries.kick_drainer_if_pending = _no_kick

    def undo() -> None:
        repos.kick_gate_refresh_if_due, summaries.kick_drainer_if_pending = saved

    return undo


def write_header(run: Path, token: str) -> Path:
    path = run / "session.header"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(f"Authorization: Bearer {token}\n")
    return path


def build_app(token: str) -> Any:
    from fastapi import FastAPI
    from starlette.responses import JSONResponse

    from dashboard import plugin_api

    expected = f"Bearer {token}".encode("ascii")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(plugin_api.router, prefix=API_PREFIX)

    @app.middleware("http")
    async def guard(request: Any, call_next: Any) -> Any:
        given = request.headers.get("authorization", "").encode("latin-1", "replace")
        if not hmac.compare_digest(given, expected):
            return JSONResponse({"detail": "Unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
        if not route_allowed(request.method, request.url.path):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return await call_next(request)

    return app


class Listener:
    def __init__(self, token: str) -> None:
        import uvicorn

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        config = uvicorn.Config(build_app(token), log_level="warning", access_log=False, lifespan="off")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.sock]},
                                       name="verify-fixture-listener", daemon=True)

    def start(self, timeout: float = 30.0) -> None:
        self.thread.start()
        waited = 0.0
        while not self.server.started:
            if not self.thread.is_alive() or waited >= timeout:
                raise SetupError("the loopback listener did not start")
            self.thread.join(0.05)
            waited += 0.05

    def stop(self) -> None:
        self.server.should_exit = True
        if self.thread.is_alive():
            self.thread.join(10)
        if self.thread.is_alive():
            self.server.force_exit = True
            self.thread.join(5)
        self.sock.close()


def fetch(base: str, path: str, header: Optional[str] = None, body: Optional[bytes] = None) -> tuple[int, Any]:
    """One loopback request (never through a proxy) to ``base`` (``http://127.0.0.1:<port><prefix>``)."""
    hostport, _, prefix = base.removeprefix("http://").partition("/")
    conn = http.client.HTTPConnection(hostport, timeout=60)
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if header:
        name, _, value = header.partition(":")
        headers[name.strip()] = value.strip()
    try:
        conn.request("POST" if body is not None else "GET", f"/{prefix}{path}", body=body, headers=headers)
        res = conn.getresponse()
        return res.status, json.loads(res.read() or b"null")
    finally:
        conn.close()


def check_ready(base: str, header: str, cards: Mapping[str, str],
                plans: Optional[Mapping[str, Mapping[str, str]]] = None) -> None:
    """Readiness is real: the guard refuses a missing header, and every populated read works over the listener."""
    _check_guard(base, header)
    _check_listed(base, header, set(cards) | set(plans or ()))
    for ws, card in cards.items():
        problems = _read_problems(base, header, ws, card)
        if problems:
            raise SetupError(f"Workstream {ws!r} is not observable: {'; '.join(problems)}")
    problems = _plan_problems(base, header, plans) if plans else []
    if problems:
        raise SetupError(f"the plan-review scene is not observable: {'; '.join(problems)}")


def _plan_problems(base: str, header: str, plans: Mapping[str, Mapping[str, str]]) -> list[str]:
    """Each scene Workstream serves its plan review state, and the Inbox exactly one readable pending review."""
    problems = []
    for ws, seeded in plans.items():
        code, body = fetch(base, f"/v2/workstreams/{ws}", header)
        if code != 200 or (body.get("plan_review") or {}).get("state") != seeded["state"]:
            problems.append(f"GET /v2/workstreams/{ws} returned {code} without plan_review {seeded['state']!r}")
    code, body = fetch(base, "/v2/inbox?scope=global", header)
    items = [i for i in body.get("items", []) if i.get("kind") == "plan_review"] if code == 200 else []
    pending = [ws for ws, seeded in plans.items() if seeded["state"] == "pending"]
    if [i.get("workstream") for i in items] != pending:
        return [*problems, f"GET /v2/inbox returned {code} without exactly the pending plan review"]
    for item in items:
        code, detail = fetch(base, f"/v2/inbox/{item['id']}", header)
        review = detail.get("plan_review") if code == 200 else None
        if not review or review.get("state") != "pending" or not review.get("text") or not review.get("actions"):
            problems.append(f"GET /v2/inbox/<plan item> returned {code} without the pending plan text and actions")
    return problems


def _check_guard(base: str, header: str, repos: Optional[int] = None) -> None:
    """The session refuses a request without its header and answers `/status` (``repos``: its Repository count)."""
    if fetch(base, "/status")[0] != 401:
        raise SetupError("the session accepted a request without its header")
    code, body = fetch(base, "/status", header)
    if code != 200 or not (isinstance(body, dict) and body.get("ok") is True
                           and (repos is None or body.get("repos_count") == repos)):
        counted = "" if repos is None else f" and the {repos} seeded Repositories"
        raise SetupError(f"GET /status returned {code} without ok{counted}")


def _check_listed(base: str, header: str, names: set[str]) -> None:
    code, body = fetch(base, "/v2/workstreams", header)
    listed = {w.get("workstream") for w in body.get("workstreams", [])} if code == 200 else None
    if listed != names:
        raise SetupError("GET /v2/workstreams does not list exactly the seeded Workstreams with a live Card")


def _read_problems(base: str, header: str, ws: str, card: str) -> list[str]:
    problems = []
    code, body = fetch(base, f"/cards?workstream={ws}", header)
    if code != 200 or [(c.get("id"), c.get("status")) for c in body.get("cards", [])] != [(card, "ready")]:
        problems.append(f"GET /cards returned {code} without exactly its ready Build Card")
    code, body = fetch(base, f"/trail?workstream={ws}", header)
    if code != 200 or [d.get("decision") for d in body.get("decisions", [])] != ["start_workstream"]:
        problems.append(f"GET /trail returned {code} without exactly its start_workstream decision")
    code, body = fetch(base, f"/v2/workstreams/{ws}", header)
    if code != 200 or body.get("paused") is not False:
        problems.append(f"GET /v2/workstreams/{ws} returned {code} without paused: false")
    return problems


def _card_facts(card: Mapping[str, Any]) -> tuple[Any, ...]:
    """A served Card's identity, status, parents, Unit and target (with its head only on a Build: a lane's served
    head is the one its run reported)."""
    pr, local = card.get("pr") or {}, card.get("local_target") or {}
    ref = pr.get("number") if pr else local.get("branch")
    head = (pr or local).get("head_sha") if card.get("phase") == "build" else None
    target = (ref, head) if pr or local else None
    return (card.get("id"), card.get("status"), tuple(sorted(card.get("parents") or ())), card.get("unit"), target)


def _planned_facts(card: Any) -> tuple[Any, ...]:
    t = card.target
    target = None if t is None else (t.branch or t.pr_number, t.head_sha if card.phase == "build" else None)
    return (card.id, card.status, tuple(sorted(card.parents)), card.unit, target)


def check_seeded(base: str, header: str, plan: Any) -> None:
    """Readiness of a seeded session: the guard refuses a missing header, `/status` counts the seeded Repositories,
    the board stores exactly the planned Cards (archived ones included), the Workstream list names exactly the
    seeded Workstreams the product's own live-Workstream rule finds (a Workstream with no live Card is not listed),
    and every Workstream's live Cards, Trail and (when listed) detail read back as planned through the listener."""
    _check_guard(base, header, len(plan.repos))
    live = _stored_live_workstreams(plan)
    _check_listed(base, header, live)
    for ws in plan.workstreams:
        problems = _seeded_problems(base, header, ws, ws.name in live)
        if problems:
            raise SetupError(f"Workstream {ws.name!r} does not read back as seeded: {'; '.join(problems)}")
    _check_inbox(base, header)


def _stored_live_workstreams(plan: Any) -> set[str]:
    """The seeded Workstreams `metrics.scope_workstream_ids` (the Workstream list's own scope rule) finds on this
    run's board, read only; `SetupError` unless the board stores exactly the planned Cards with their statuses and
    that rule names no Workstream beyond the seed."""
    from factonio import metrics
    from factonio.foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, open_board_ro

    with open_board_ro() as conn:
        rows = conn.execute(f"SELECT id, status, {KANBAN_WORKSTREAM_COLUMN} FROM tasks").fetchall()
        live = set(metrics.scope_workstream_ids(conn, None))
    planned = {(c.id, c.status, ws.name) for ws in plan.workstreams for c in ws.cards}
    if {tuple(r) for r in rows} != planned:
        raise SetupError("the board does not store exactly the seeded Cards and statuses")
    if not live <= {ws.name for ws in plan.workstreams}:
        raise SetupError("the board has a live Workstream the seed does not declare")
    return live


def _seeded_problems(base: str, header: str, ws: Any, listed: bool) -> list[str]:
    problems = []
    code, body = fetch(base, f"/cards?workstream={ws.name}", header)
    want = sorted(_planned_facts(c) for c in ws.cards if c.status != "archived")
    if code != 200 or sorted(_card_facts(c) for c in body.get("cards", [])) != want:
        problems.append(f"GET /cards returned {code} without exactly its live Cards, parents, Units and targets")
    verdicts = {c.id: c.verdict for c in ws.cards if c.verdict is not None and c.status != "archived"}
    if code == 200 and verdicts != {c["id"]: c.get("verdict") for c in body["cards"] if c["id"] in verdicts}:
        problems.append("GET /cards does not report the seeded verdicts")
    code, body = fetch(base, f"/trail?workstream={ws.name}&limit=1000", header)
    planned = ["start_workstream", *("spawn_verify" for _ in ws.rounds), *(e.decision for e in ws.trail)]
    if code != 200 or [d.get("decision") for d in reversed(body.get("decisions", []))] != planned:
        problems.append(f"GET /trail returned {code} without exactly its seeded decisions in order")
    code, body = fetch(base, f"/v2/workstreams/{ws.name}", header)
    if listed and (code != 200 or body.get("paused") is not False):
        problems.append(f"GET /v2/workstreams/{ws.name} returned {code} without paused: false")
    elif not listed and code != 404:  # the detail serves only a live Workstream
        problems.append(f"GET /v2/workstreams/{ws.name} returned {code} for a Workstream with no live Card")
    return problems


def _check_inbox(base: str, header: str) -> None:
    code, body = fetch(base, "/v2/inbox?scope=global", header)
    if code != 200 or not isinstance(body.get("items"), list):
        raise SetupError(f"GET /v2/inbox returned {code}")
    for item in body["items"]:
        if fetch(base, f"/v2/inbox/{item.get('id')}", header)[0] != 200:
            raise SetupError("an open Inbox item does not read back")


# Signals that arrived while allocation was in flight (None: not deferring): raised once cleanup is owned.
_held: Optional[list[int]] = None


def _on_signal(signum: int, frame: Any) -> None:
    if _held is not None:
        _held.append(signum)
        return
    raise Interrupted(signum)


def _hold_signals() -> None:
    global _held
    _held = []


def _release_signals() -> None:
    global _held
    pending, _held = _held, None
    if pending:
        raise Interrupted(pending[0])


def _ignore_signals() -> None:
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)


def _join_new_threads(before: set[int]) -> None:
    """Background work a read kicked (e.g. the Merge Gate refresher) writes under the home: wait before removal."""
    for thread in threading.enumerate():
        if thread.ident not in before and thread is not threading.current_thread():
            thread.join(10)


def gather_facts(args: argparse.Namespace, env: Mapping[str, str]) -> tuple[ParentFacts, list[Place], Fence, list[str]]:
    """The admission inputs, read from the original environment before anything changes."""
    user_home = pwd.getpwuid(os.getuid()).pw_dir
    protected = protected_places(env, user_home)
    fence = fence_facts(env, protected)
    parent = parent_facts(args.parent if args.parent is not None else default_parent(user_home))
    return parent, protected, fence, list(args.workstream or [])


def serve(run: Path, owned: OwnedDir, names: Sequence[str], fence: Fence, plan: Any = None,
          scene: Optional[str] = None) -> int:
    """Set up, prove and serve one session: the Workstreams ``names`` plus ``scene``, or the validated seed ``plan``."""
    before = {t.ident for t in threading.enumerate() if t.ident is not None}
    listener: Optional[Listener] = None
    undo: Callable[[], None] = _no_kick
    try:
        _make_dirs(run)
        os.chdir(run)
        tempfile.tempdir = None
        verify_isolation(run, fence)
        cards: Any = seed(names) if plan is None else seed_plan(plan, run, owned, fence)
        plans = seed_plan_review(run) if scene == PLAN_SCENE else {}
        undo = confine_background_io()
        token = secrets.token_urlsafe(32)
        header_file = write_header(run, token)
        listener = Listener(token)
        listener.start()
        base = f"http://127.0.0.1:{listener.port}{API_PREFIX}"
        if plan is None:
            check_ready(base, f"Authorization: Bearer {token}", cards, plans)
        else:
            check_seeded(base, f"Authorization: Bearer {token}", plan)
        if not owned.intact():
            raise SetupError("the run directory was replaced during setup")
        record: dict[str, Any] = {"home": str(run / "hermes"), "base_url": base, "header_file": str(header_file),
                                  "cards": cards}
        print(json.dumps({**record, "plan_reviews": plans} if plans else record), flush=True)
        try:
            while listener.thread.is_alive():
                listener.thread.join(0.5)
        except Interrupted:
            return 0
        raise SetupError("the loopback listener stopped unexpectedly")
    finally:
        _ignore_signals()
        if listener is not None:
            listener.stop()
        _join_new_threads(before)
        undo()
        os.chdir("/")


def run(args: argparse.Namespace) -> int:
    original = dict(os.environ)
    parent, protected, fence, requested = gather_facts(args, original)
    if parent.place.resolved is None:
        raise Refused(f"unsafe: parent {parent.place.spelled!r} cannot be resolved")
    name = RUN_PREFIX + secrets.token_hex(8)
    planned = Path(parent.place.resolved) / name
    os.environ.clear()
    os.environ.update(isolated_env(original, planned, protected, fence))
    for path in (str(PLUGIN_ROOT), str(PLUGIN_ROOT / "src"), str(TOOLS_DIR)):
        sys.path.insert(0, path)
    from factonio.foundation.validators import validate_workstream_slug

    plan = admit_seed(args.seed or [], requested)
    names = admit_workstreams(requested, validate_workstream_slug) if plan is None else []
    if args.scene == PLAN_SCENE and (plan is not None or set(names) & set(PLAN_WORKSTREAMS)):
        raise Refused(f"--scene {PLAN_SCENE} is never combined with --seed or a duplicate --workstream: "
                      f"{', '.join(PLAN_WORKSTREAMS)} belong to --scene {PLAN_SCENE}")
    admit_parent(parent, protected, fence)
    _hold_signals()  # a handled signal before `owned` exists and its cleanup is armed would leak the directory
    try:
        owned = OwnedDir(parent, name)
    except BaseException:
        _release_signals()
        raise
    try:
        _release_signals()
        return serve(planned, owned, names, fence, plan, args.scene)
    finally:
        _ignore_signals()
        owned.remove()


def parse_args(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python3 -B tools/verify_fixture.py", description=__doc__,
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workstream", action="append", metavar="NAME",
                        help=f"seed this Workstream (repeatable; default: {DEFAULT_WORKSTREAM})")
    parser.add_argument("--scene", choices=(PLAN_SCENE,),
                        help=f"also seed the {PLAN_SCENE} scene: {', '.join(PLAN_WORKSTREAMS)} (see below)")
    parser.add_argument("--seed", action="append", metavar="JSON",
                        help="start from this declarative seed instead of the default Workstream (once; `-` reads it "
                             "from stdin; never with --workstream): see the seed format below")
    parser.add_argument("--parent", metavar="DIR",
                        help="existing safe directory for this run's new unique directory "
                             "(default: the user's ~/.cache, else the user's home)")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _on_signal)
    try:
        return run(args)
    except Refused as exc:
        _err(str(exc))
        return 2
    except Interrupted:
        _err("interrupted before the session was ready")
        return 1
    except Exception as exc:  # every other setup failure: reported without a traceback, after cleanup
        _err(f"setup failed: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
