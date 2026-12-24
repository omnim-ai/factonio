"""Host resource slots (filesystem shell of `harness.resource_queue`), shared by every process under one root
``HERMES_HOME``.

The owner declares the pools in ``<root>/plugin-data/factonio/resources.json``. Each request is one ticket file
``resource-queue/<pool>.<seq>`` whose owner keeps an exclusive `flock` on it. The kernel drops that lock with its last
holder, so a dead or cancelled request stops counting without a timeout, and a slow one is never evicted. The
lock belongs to the open file: a duplicate of `ResourceLease.fd` held elsewhere keeps the slots after `close`.

An `flock` on the directory itself serializes every state change and is never held while waiting or running. The
directory must not be deleted while jobs run. `replace_policy` saves the owner's reviewed pools under that same lock
and refuses to lower or remove a pool with live requests. Before editing the file by hand, let such a pool drain.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import secrets
import stat
import time
from typing import Callable, Iterator, Optional

from ...config.config import PLUGIN_ID, in_worker_context
from ...foundation.store_kanban import get_root_hermes_home_path
from ..checked_directory import DIR_OPEN, open_checked_dir
from ..resource_policy import (
    STALE, Replacement, ReplacementConflict, check_replacement, encode_policy, preview_proof,
)
from ..resource_queue import (
    RESOURCE_NAME_RE, PoolState, ResourceError, ResourceRequest, Ticket, decode_ticket, encode_ticket, parse_policy,
    pool_state, pool_states, required_capacity,
)

POLICY_NAME = "resources.json"
QUEUE_DIR = "resource-queue"
MAX_STATE_BYTES = 256 * 1024
POLL_SECONDS = 0.1
_TICKET_NAME = re.compile(rf"({RESOURCE_NAME_RE.pattern})\.([1-9][0-9]{{0,17}})")
_FILE_OPEN = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
_UNSAFE_POLICY = ("host resource policy must be a regular file with one link, owned by you and not writable by group or "
                  "others (chmod 600)")
_NO_POLICY = "this host has no resource policy"
_UNSAFE_STATE = "resource scheduling state has an unsafe owner, type or permissions"
OWNER_ONLY = "Host resource pools are owner-only: a Factonio worker cannot change them."
# Signs previews. Never stored, so a restart needs a fresh review; a new key after each save retires earlier previews.
_PREVIEW_KEY = {"key": secrets.token_bytes(32)}


@contextlib.contextmanager
def _refusing() -> Iterator[None]:
    """Any `OSError` as a `ResourceError` without its path."""
    try:
        yield
    except OSError as exc:
        reason = str(exc) if exc.errno is None else exc.strerror
        raise ResourceError(f"host resource state is unavailable: {reason}") from exc


def _open_file(dir_fd: int, name: str, flags: int, forbidden_bits: int, error: str) -> int:
    """The descriptor of our own single-link regular file ``name``, never through a symlink."""
    fd = os.open(name, flags | _FILE_OPEN, 0o600, dir_fd=dir_fd)
    st = os.fstat(fd)
    if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1 and not st.st_mode & forbidden_bits:
        return fd
    os.close(fd)
    raise PermissionError(error)


def _read_all(fd: int) -> bytes:
    with os.fdopen(fd, "rb", closefd=False) as fh:
        raw = fh.read(MAX_STATE_BYTES + 1)
    if len(raw) > MAX_STATE_BYTES:
        raise ResourceError("host resource file is too large")
    return raw


def _open_data_dir(create: bool) -> Optional[int]:
    """The checked ``<root>/plugin-data/factonio`` descriptor, or None when it does not exist (made when ``create``)."""
    fd: Optional[int] = None
    try:
        fd = os.open(get_root_hermes_home_path(), DIR_OPEN & ~os.O_NOFOLLOW)
        for name, forbidden in (("plugin-data", 0o002), (PLUGIN_ID, 0o022)):
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, 0o700, dir_fd=fd)
            child = open_checked_dir(fd, name, forbidden, None, 0o700, _UNSAFE_STATE)
            os.close(fd)
            fd = child
        return fd
    except OSError as exc:
        if fd is not None:
            os.close(fd)
        if isinstance(exc, FileNotFoundError):
            return None
        raise


@contextlib.contextmanager
def _data_dir(*, create: bool = False) -> Iterator[Optional[int]]:
    fd = _open_data_dir(create)
    try:
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


def _read_policy(data: int) -> Optional[dict[str, int]]:
    """The owner's pools, or None without a policy file."""
    try:
        fd = _open_file(data, POLICY_NAME, os.O_RDONLY, 0o022, _UNSAFE_POLICY)
    except FileNotFoundError:
        return None
    try:
        return parse_policy(_read_all(fd))
    finally:
        os.close(fd)


def _capacity(data: int, request: ResourceRequest) -> int:
    policy = _read_policy(data)
    if policy is None:
        raise ResourceError(_NO_POLICY)
    return required_capacity(policy, request)


@contextlib.contextmanager
def _queue(data: int, *, write: bool) -> Iterator[int]:
    """The queue directory's descriptor, locked: exclusive to change the queue, shared to read it."""
    if write:
        with contextlib.suppress(FileExistsError):
            os.mkdir(QUEUE_DIR, 0o700, dir_fd=data)
    queue = open_checked_dir(data, QUEUE_DIR, 0o077, None, 0o700, _UNSAFE_STATE)
    try:
        fcntl.flock(queue, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        if not _is_entry(data, QUEUE_DIR, queue):
            raise ResourceError("resource scheduling state was replaced")
        yield queue
    finally:
        fcntl.flock(queue, fcntl.LOCK_UN)  # also frees a copy a concurrent fork inherited
        os.close(queue)


def _is_entry(dir_fd: int, name: str, fd: int) -> bool:
    """Whether ``name`` still names the open file ``fd``."""
    try:
        named = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return os.path.samestat(named, os.fstat(fd))


def _probe(queue: int, name: str, seq: int, reap: bool) -> Optional[Ticket]:
    """The ticket when its owner is live; None (removed when ``reap``) when its lock is free."""
    fd = _open_file(queue, name, os.O_RDONLY, 0o077, _UNSAFE_STATE)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if reap else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            return decode_ticket(seq, _read_all(fd))
        try:
            if reap:
                os.unlink(name, dir_fd=queue)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
        return None
    finally:
        os.close(fd)


def _live_tickets(queue: int, pool: Optional[str], *, reap: bool) -> dict[str, list[Ticket]]:
    """Live tickets in enqueue order by pool (only ``pool`` when given); an unknown entry is unprovable state."""
    fresh = os.open(".", DIR_OPEN, dir_fd=queue)  # btrfs never lists entries newer than the descriptor
    try:
        entries = [_TICKET_NAME.fullmatch(entry) for entry in os.listdir(fresh)]
    finally:
        os.close(fresh)
    if None in entries:
        raise ResourceError("resource scheduling state has an unexpected entry")
    found = [(match[1], int(match[2])) for match in entries if match]
    tickets: dict[str, list[Ticket]] = {}
    for name, seq in sorted(found):
        if pool in (None, name):
            ticket = _probe(queue, f"{name}.{seq}", seq, reap)
            if ticket is not None:
                tickets.setdefault(name, []).append(ticket)
    return tickets


def _settled_tickets(queue: int) -> dict[str, list[Ticket]]:
    """Every pool's live tickets at one instant. Owners release without the queue lock, so one scan can keep an early
    ticket yet miss a later one released after it. Under that lock tickets only disappear: two equal scans prove the
    set was live between them, and each repeat has lost a ticket."""
    tickets = _live_tickets(queue, None, reap=False)
    while (again := _live_tickets(queue, None, reap=False)) != tickets:
        tickets = again
    return tickets


def _write_ticket(fd: int, ticket: Ticket) -> None:
    data = encode_ticket(ticket)  # an admitted record is always longer than the waiting one it overwrites
    if os.pwrite(fd, data, 0) != len(data):
        raise OSError("short write")


class ResourceLease:
    """One queued request and, once `poll` admits it, its slots. Used by one thread at a time."""

    def __init__(self, request: ResourceRequest, seq: int, fd: int) -> None:
        self.request = request
        self.granted: tuple[int, ...] = ()
        self.fd: Optional[int] = fd
        self._seq = seq

    def poll(self) -> tuple[int, ...]:
        """The granted slot numbers, or ``()`` while waiting. Any error withdraws the request."""
        if self.fd is None:
            raise ResourceError("the resource request was already released")
        if not self.granted:
            try:
                with _refusing():
                    self.granted = self._try_admit(self.fd)
            except BaseException:
                self.close()
                raise
        return self.granted

    def _try_admit(self, fd: int) -> tuple[int, ...]:
        name = self.request.name
        with _data_dir() as data:
            if data is None:
                raise ResourceError(_NO_POLICY)
            with _queue(data, write=True) as queue:
                capacity = _capacity(data, self.request)
                if not _is_entry(queue, f"{name}.{self._seq}", fd):
                    raise ResourceError("resource scheduling state lost this request")
                state = pool_state(name, capacity, _live_tickets(queue, name, reap=True).get(name, []))
                if not state.head_grant or state.waiting[0].seq != self._seq:
                    return ()
                _write_ticket(fd, Ticket(self._seq, self.request.slots, state.head_grant))
                return state.head_grant

    def close(self) -> None:
        """Withdraw the request or give its slots back. The next queue change removes the ticket file."""
        fd, self.fd = self.fd, None
        if fd is None:
            return
        try:
            if not self.granted:
                fcntl.flock(fd, fcntl.LOCK_UN)  # a waiter has no job, so an inherited copy must not keep its place
        finally:
            os.close(fd)


def enqueue(request: ResourceRequest) -> ResourceLease:
    """Join the pool's queue behind every live request. A refused request queues nothing."""
    with _refusing(), _data_dir() as data:
        if data is None:
            raise ResourceError(_NO_POLICY)
        _capacity(data, request)  # a refused request creates no queue
        with _queue(data, write=True) as queue:
            capacity = _capacity(data, request)  # the owner may have replaced the pools while this waited for the lock
            live = _live_tickets(queue, request.name, reap=True).get(request.name, [])
            pool_state(request.name, capacity, live)
            seq = live[-1].seq + 1 if live else 1
            fd = _open_file(queue, f"{request.name}.{seq}", os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o077, _UNSAFE_STATE)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                _write_ticket(fd, Ticket(seq, request.slots))
            except BaseException:
                os.close(fd)
                raise
            return ResourceLease(request, seq, fd)


@contextlib.contextmanager
def resource_slots(request: ResourceRequest, on_wait: Callable[[], None] = lambda: None) -> Iterator[ResourceLease]:
    """Wait for ``request`` to be admitted and hold its slots for the body; an exception while waiting withdraws it.
    ``on_wait`` runs before every pause of the wait and may raise to give up."""
    lease = enqueue(request)
    try:
        while not lease.poll():
            on_wait()
            time.sleep(POLL_SECONDS)
        yield lease
    finally:
        lease.close()


def _queue_exists(data: int) -> bool:
    try:
        os.stat(QUEUE_DIR, dir_fd=data, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _snapshot(data: Optional[int]) -> tuple[Optional[dict[str, int]], dict[str, list[Ticket]]]:
    """The policy and every live ticket at one instant. Changes nothing."""
    if data is None:
        return None, {}
    if not _queue_exists(data):
        policy = _read_policy(data)
        if not _queue_exists(data):  # else the first request arrived meanwhile: read both under its lock
            return policy, {}
    with _queue(data, write=False) as queue:
        return _read_policy(data), _settled_tickets(queue)


def read_pools() -> tuple[PoolState, ...]:
    """One coherent snapshot of every configured pool, ordered by name. Changes nothing."""
    with _refusing(), _data_dir() as data:
        return pool_states(*_snapshot(data))


def _publish_policy(data: int, current: Optional[dict[str, int]], raw: bytes) -> None:
    """Atomically replace the policy file, still holding ``current``, with ``raw``; a failure leaves it as it was."""
    partial = f".{POLICY_NAME}.{secrets.token_hex(8)}.tmp"
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE_OPEN, 0o600, dir_fd=data)
    try:
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fh.fileno(), 0o600)
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        if _read_policy(data) != current:  # edited by hand since the check
            raise ReplacementConflict(STALE)
        os.replace(partial, POLICY_NAME, src_dir_fd=data, dst_dir_fd=data)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(partial, dir_fd=data)
        raise
    with contextlib.suppress(OSError):  # already visible to every reader: no longer a failure to save
        os.fsync(data)


def replace_policy(request: Replacement, check_settings: Callable[[], None]) -> Optional[str]:
    """Preview ``request`` (its proof is returned and nothing changes) or, when it carries that proof, save it.

    Owner only (`PermissionError`). ``check_settings`` raises when the host's other settings are unusable. It runs
    first and again under the lock that serializes saves with each other and with every queue change. Refusals
    (`ResourceError`, `ReplacementConflict`) change neither the pools nor a ticket."""
    if in_worker_context():
        raise PermissionError(OWNER_ONLY)
    check_settings()
    with _refusing(), _data_dir() as data:
        current, tickets = _snapshot(data)
    check_replacement(request, current, tickets, _PREVIEW_KEY["key"])
    if request.preview is None:
        return preview_proof(_PREVIEW_KEY["key"], request)
    if request.pools == (current or {}):
        return None
    with _refusing(), _data_dir(create=True) as data:
        if data is None:
            raise ResourceError("host resource state is unavailable: the Hermes home does not exist")
        with _queue(data, write=True) as queue:
            current = _read_policy(data)
            check_replacement(request, current, _settled_tickets(queue), _PREVIEW_KEY["key"])
            check_settings()
            _publish_policy(data, current, encode_policy(request.pools))
            _PREVIEW_KEY["key"] = secrets.token_bytes(32)
    return None
