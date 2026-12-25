"""The private host resources of publish previews (#473): everything one preview owns outside its record.

Below ``work/preview/`` (``0700``, no fallback; `work_root` never sweeps it and ``cache prune`` never lists it):

- ``<preview_id>/``: the attempt's checkout ``wt/``, its ``data/``, ``result.json``, its routing ``hint`` and the
  ``command`` now running for it;
- ``.jobs/<preview_id>.<job>``: held under ``flock`` for the whole life of that run, so a free or missing lock proves
  the run is dead. No process id is trusted for that;
- ``.ports/<port>``: a symlink whose target text is the preview id. Creating it is the atomic reservation;
- ``.lock``: held by whoever starts or ends a run, or takes or gives back a port, never while a command runs.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import re
import signal
import socket
import time
from pathlib import Path
from typing import Iterator, Optional

from ..harness import remove_temp_dir
from ..harness.checked_directory import open_checked_dir
from ..harness.work_root import usable_work_root, work_root_path

_JOB_RE = re.compile(r"([0-9a-f]{32})\.([0-9]+)")
_ID_RE = re.compile(r"[0-9a-f]{32}")
_PORT_ATTEMPTS = 100
_ORPHAN_EXIT_S = 5.0


def _private_dir(path: Path) -> Path:
    """``path``, created ``0700`` when absent; `OSError` unless it is a private real directory of this user."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(path, 0o700)
    os.close(open_checked_dir(None, path, 0o077, None, 0o700, "unusable preview directory"))
    return path


def preview_root() -> Path:
    return _private_dir(usable_work_root() / "preview")


def attempt_dir(preview_id: str) -> Path:
    """The attempt's own directory (never created here)."""
    return work_root_path() / "preview" / preview_id


def checkout_dir(preview_id: str) -> Path:
    return attempt_dir(preview_id) / "wt"


def data_dir(preview_id: str) -> Path:
    return attempt_dir(preview_id) / "data"


def result_path(preview_id: str) -> Path:
    return attempt_dir(preview_id) / "result.json"


def create_attempt(preview_id: str) -> Path:
    """A fresh attempt directory with its empty data directory; `FileExistsError` when the id was used before."""
    path = preview_root() / preview_id
    os.mkdir(path, 0o700)
    os.mkdir(path / "data", 0o700)
    return path


# --- locks -------------------------------------------------------------------------------------------------------


def _open_lock(path: Path, *, create: bool) -> int:
    return os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | (os.O_CREAT if create else 0), 0o600)


@contextlib.contextmanager
def action_lock() -> Iterator[None]:
    """Makes "store a transition and hold the lock of the run it opens" one step for every other process."""
    fd = _open_lock(preview_root() / ".lock", create=True)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _jobs_dir() -> Path:
    return _private_dir(preview_root() / ".jobs")


def hold_job(preview_id: str, job: int) -> int:
    """The held lock of a run as a descriptor; a child that inherits it keeps it held. `OSError` when it is taken."""
    fd = _open_lock(_jobs_dir() / f"{preview_id}.{job}", create=True)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise
    return fd


def job_running(preview_id: str, job: int) -> bool:
    """Whether some process still holds the run's lock. Ask under `action_lock`, else a run may be about to start."""
    try:
        fd = _open_lock(_jobs_dir() / f"{preview_id}.{job}", create=False)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def jobs_of(preview_id: str) -> list[int]:
    found = (_JOB_RE.fullmatch(name) for name in os.listdir(_jobs_dir()))
    return sorted(int(m[2]) for m in found if m and m[1] == preview_id)


def wait_for_jobs(preview_id: str, *, before: Optional[int] = None) -> None:
    """Block until every run of the attempt (older than ``before``) has ended. Each is bounded and, once fenced, stops
    its command itself."""
    for job in jobs_of(preview_id):
        if before is not None and job >= before:
            continue
        with contextlib.suppress(FileNotFoundError):
            fd = _open_lock(_jobs_dir() / f"{preview_id}.{job}", create=False)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            finally:
                os.close(fd)


# --- ports -------------------------------------------------------------------------------------------------------


def _ports_dir() -> Path:
    return _private_dir(preview_root() / ".ports")


def _bind_loopback() -> Optional[list[socket.socket]]:
    """Sockets bound to one free port on every loopback address this host has; ``None`` when ``::1`` has it taken."""
    held = [socket.socket(socket.AF_INET, socket.SOCK_STREAM)]
    try:
        held[0].bind(("127.0.0.1", 0))
        with contextlib.suppress(OSError):  # no IPv6 on this host
            held.append(socket.socket(socket.AF_INET6, socket.SOCK_STREAM))
        for six in held[1:]:
            six.bind(("::1", held[0].getsockname()[1]))
    except OSError as exc:
        if len(held) == 2 and exc.errno == errno.EADDRNOTAVAIL:  # IPv6 without a loopback address
            held.pop().close()
            return held
        release(held)
        if exc.errno == errno.EADDRINUSE:
            return None
        raise
    return held


def release(held: list[socket.socket]) -> None:
    for sock in held:
        sock.close()


def reserve_port(preview_id: str) -> tuple[int, list[socket.socket]]:
    """A free loopback port reserved for ``preview_id`` until `discard`, with bound sockets that keep every other
    process off it. `release` them right before the command that listens on it."""
    ports = _ports_dir()
    for _ in range(_PORT_ATTEMPTS):
        held = _bind_loopback()
        if held is None:
            continue
        port = held[0].getsockname()[1]
        try:
            with action_lock():  # never between the owner check and the unlink of a `discard`
                os.symlink(preview_id, ports / str(port))
        except FileExistsError:  # reserved by a preview whose service is not listening now
            release(held)
            continue
        except BaseException:
            release(held)
            raise
        return port, held
    raise OSError("no free loopback port could be reserved")


def _reservations() -> list[tuple[Path, str]]:
    ports, found = _ports_dir(), []
    for name in os.listdir(ports):
        with contextlib.suppress(FileNotFoundError):  # given back since it was listed
            if (ports / name).is_symlink():
                found.append((ports / name, os.readlink(ports / name)))
    return found


# --- the running command -----------------------------------------------------------------------------------------


def _birth(pid: int) -> Optional[str]:
    """What tells this process from any other that had or will have ``pid``: the boot and its start time. ``None``
    where the kernel does not say (no ``/proc``): such a process is never signalled."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes()
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        return None
    return f"{boot}:{stat.rpartition(b')')[2].split()[19].decode('ascii')}"


def record_command(preview_id: str, pid: int) -> None:
    """Remember the foreground command, the leader of its own process group, in case this run is killed."""
    birth = _birth(pid)
    if birth is not None:
        (attempt_dir(preview_id) / "command").write_text(json.dumps([pid, birth]), encoding="ascii")


def forget_command(preview_id: str) -> None:
    (attempt_dir(preview_id) / "command").unlink(missing_ok=True)


def stop_orphan(preview_id: str) -> None:
    """Kill the command a dead run left behind, only while its leader is provably the recorded process. Call it only
    once that run is known to be dead."""
    try:
        pid, birth = json.loads((attempt_dir(preview_id) / "command").read_text(encoding="ascii"))
    except (OSError, ValueError, TypeError):  # none, or the run died while it was writing it
        return
    if type(pid) is not int or pid <= 1 or birth is None or _birth(pid) != birth:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)
    deadline = time.monotonic() + _ORPHAN_EXIT_S
    while _birth(pid) == birth and time.monotonic() < deadline:
        time.sleep(0.02)


# --- removal -----------------------------------------------------------------------------------------------------


def mark_cleaned(preview_id: str) -> None:
    """The approved cleanup command succeeded: only files are left to remove, so it never needs to run again."""
    (attempt_dir(preview_id) / "cleaned").touch(mode=0o600)


def cleaned(preview_id: str) -> bool:
    return (attempt_dir(preview_id) / "cleaned").is_file()


def remove_material(preview_id: str) -> bool:
    """Remove the attempt's checkout, data and result; True when nothing of them is left."""
    paths = (checkout_dir(preview_id), data_dir(preview_id), result_path(preview_id))
    return all([remove_temp_dir(path) for path in paths])


def discard(preview_id: str) -> bool:
    """Give back everything of an attempt that owes nothing any more; True when nothing is left. Never call it under
    `action_lock`, which it takes."""
    if not remove_temp_dir(attempt_dir(preview_id)):
        return False
    with action_lock():  # another remover may have freed the port, and a new attempt may reserve it at any time
        for link, owner in _reservations():
            if owner == preview_id:
                link.unlink(missing_ok=True)
    for job in jobs_of(preview_id):
        (_jobs_dir() / f"{preview_id}.{job}").unlink(missing_ok=True)
    return True


def residue() -> set[str]:
    """Every preview id with something on disk. List it before reading the store: a new attempt is stored first."""
    if not (work_root_path() / "preview").is_dir():
        return set()
    jobs = (_JOB_RE.fullmatch(name) for name in os.listdir(_jobs_dir()))
    names = {*os.listdir(preview_root()), *(owner for _link, owner in _reservations()), *(m[1] for m in jobs if m)}
    return {name for name in names if _ID_RE.fullmatch(name)}
