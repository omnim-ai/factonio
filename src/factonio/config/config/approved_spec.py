"""The approved revision admitted work reads (#472): the owner-only, content-addressed snapshot of the exact
Specification bytes the owner approved (`runs/<workstream>/approved/<sha256>.md`, outside `holdout/`), written once and
verified by `read_approved_spec` at the Card creation point and again when a stamped worker starts
(`orchestrator.plan_gate`), and `spec_link`, the one Specification link of every Design and Build producer (Build,
Design, Arena Design candidates and judges)."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from ...foundation.confined_fs import read_confined
from ...foundation.store_kanban import get_root_hermes_home_path
from ...foundation.validators import safe_workstream_dirname
from ...foundation.vocabulary import PLAN_MAX_BYTES, PLUGIN_ID, parse_stamp
from .settings import run_data_dir, spec_file_path


APPROVED_DIR = "approved"


def _approved_rel(name: str, digest: str) -> str:
    hexdigest = isinstance(digest, str) and len(digest) == 64 and set(digest) <= set("0123456789abcdef")
    if not hexdigest or safe_workstream_dirname(name) != name:
        raise ValueError("an approved Specification is named by its workstream and lowercase SHA-256")
    return f"plugin-data/{PLUGIN_ID}/runs/{name}/{APPROVED_DIR}/{digest}.md"


def approved_spec_path(workstream: str, digest: str) -> Path:
    """`runs/<workstream>/approved/<digest>.md`: the content-addressed snapshot of approved Specification bytes."""
    _approved_rel(workstream, digest)
    return run_data_dir(workstream) / APPROVED_DIR / f"{digest}.md"


class ApprovedSpecRefused(ValueError):
    """The approved snapshot is missing, symlinked, unreadable or not the stamped bytes: refused, never replaced by
    `spec.md`."""


def read_approved_spec(workstream: str, digest: str) -> bytes:
    """The bytes of `runs/<workstream>/approved/<digest>.md`, read once through a confined descriptor (no symlinked
    component, a regular file) and verified to hash to ``digest``; `ApprovedSpecRefused` otherwise."""
    rel = _approved_rel(workstream, digest)
    try:
        raw = read_confined(get_root_hermes_home_path(), rel, PLAN_MAX_BYTES + 1)
    except OSError as exc:
        raise ApprovedSpecRefused(f"the approved Specification snapshot {APPROVED_DIR}/{digest}.md of workstream "
                                  f"{workstream!r} is missing, symlinked or unreadable ({exc.strerror or exc})") from None
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ApprovedSpecRefused(f"the approved Specification snapshot {APPROVED_DIR}/{digest}.md of workstream "
                                  f"{workstream!r} does not match its approved digest")
    return raw


def approved_spec_valid(workstream: str, digest: str) -> bool:
    """Whether `read_approved_spec` accepts `runs/<workstream>/approved/<digest>.md`."""
    try:
        read_approved_spec(workstream, digest)
    except ValueError:
        return False
    return True


def snapshot_approved_spec(workstream: str, digest: str, data: bytes) -> Path:
    """Write the approved bytes ``data`` once to the read-only, content-addressed `approved/<digest>.md` of the run
    directory (outside `holdout/`) and verify them; ``ValueError`` when ``data`` does not hash to ``digest`` or an
    existing snapshot does not (a tampered snapshot is refused, never repaired or replaced by `spec.md`)."""
    path = approved_spec_path(workstream, digest)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("the approved Specification bytes do not match the approved digest")
    if not os.path.lexists(path):
        path.parent.mkdir(mode=0o700, exist_ok=True)
        if path.parent.is_symlink():
            raise ValueError(f"the approved Specification directory of workstream {workstream!r} is a symlink")
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".approved-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o400)
            try:
                os.link(tmp, path)  # write once: a concurrent writer's identical snapshot wins
            except FileExistsError:
                pass
        finally:
            os.unlink(tmp)
    if not approved_spec_valid(workstream, digest):
        raise ValueError(f"the approved Specification snapshot {APPROVED_DIR}/{digest}.md of workstream "
                         f"{workstream!r} is missing or does not match its approved digest; nothing was created "
                         "(remove the snapshot to let the next admission rewrite it)")
    return path


def spec_link(workstream: str, plan_line: str) -> Path:
    """The Specification a Design or Build Card links: the canonical `spec.md` without a plan approval (``plan_line``
    ``""``, plan ``auto``), else the approved snapshot of its stamped digest, never the mutable `spec.md`
    (`snapshot_approved_spec`, written and verified at the Card creation point)."""
    if not plan_line:
        return spec_file_path(workstream)
    stamp = parse_stamp(plan_line)
    if stamp is None:
        raise ValueError("the plan approval stamp does not parse; nothing was created")
    return approved_spec_path(workstream, stamp[1])
