"""Define Card guardrails: identify the worker's Define Card, refuse its tool calls while its own worktree holds
a modified tracked file or its primary output is missing at the deadline (role drift), and check its
declared outputs before `kanban_complete`.

Core: `verification.define_outputs`, `define_handoff_failures`, `handoff_message`, `role_drift_decision` and the `role_drift_*`
formatters are pure. Shell: `load_define_card` reads the Card row once per process (read-only),
`read_handoff_state` reads the declared outputs and promise decisions, `role_drift_findings` reads the Card's
worktree, clock and primary output.
"""

from __future__ import annotations

import functools
import os
import re
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..foundation.git_cli import clean_git_env, parse_status_z, run_git_ro
from ..foundation.run_files import (
    DocumentChanged, is_public_document, observe_public_document, private_names, read_public_pair, scan_scenarios,
)
from ..foundation.store_kanban import read_task_row, resolve_kanban_db_path
from ..foundation.vocabulary import SPEC_MODES, contains_holdout_reference
from ..verification.define_outputs import (
    ACCEPTANCE_MISSING, CONTRACT_STAMP_INVALID, INVESTIGATE_MODE, DefineCard, HandoffState, contract_failures,
    define_card_from_row, spec_failures, use_case_failures,
)
from ..verification.retry_assessment import promise_changed_failures, promise_digest
from ..verification.use_cases import LINE_BREAK_RE
from .guards import PRIVATE_PROMISE, promise_change_allowed, public_promise

_SAFE_SUFFIX_RE = re.compile(r"\.[A-Za-z0-9]{1,10}")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
HANDOFF_PREFIX = "BLOCKED: kanban_complete define handoff:"
ROLE_DRIFT_PREFIX = "BLOCKED: role_drift:"
ROLE_DRIFT_MAX_FILES = 10
PRIMARY_OUTPUT_LIMIT_SECONDS = 1800
_CARD_LOAD_LOCK = threading.Lock()
# One checkout that reports modified tracked files: ``(checkout path, sorted paths relative to it)``.
DriftFinding = tuple[Path, tuple[str, ...]]


@dataclass(frozen=True)
class RoleDrift:
    modified: tuple[DriftFinding, ...] = ()
    overdue: Optional[str] = None  # the primary output still missing or empty at the deadline

    def __bool__(self) -> bool:
        return bool(self.modified or self.overdue)


def load_define_card(card_id: str) -> Optional[DefineCard]:
    """The worker's Define Card, read once per process from ``kanban.db`` (read-only). ``None`` when the database
    file or the row is absent or the Card is not a Define Card; any other error propagates (not cached). Lookups are
    serialised so concurrent first calls (parallel tool calls, delegated children) read the row once."""
    with _CARD_LOAD_LOCK:
        return _cached_define_card(str(resolve_kanban_db_path()), card_id)


def _read_define_card(db_path: str, card_id: str) -> Optional[DefineCard]:
    row = read_task_row(db_path, card_id, (
        "id, title, body, skills, tenant AS workstream, workspace_path, workspace_kind, status, current_run_id, (SELECT "
        "r.started_at FROM task_runs r WHERE r.id = tasks.current_run_id AND r.task_id = tasks.id) AS run_started_at"))
    if row is None:
        return None
    card, claimed = define_card_from_row(row), row["status"] == "running" or row["current_run_id"] is not None
    if card is not None and claimed and not isinstance(card.run_started_at, int):
        raise RuntimeError(f"the current run of Card {card_id} has no readable start time")
    return card


_cached_define_card = functools.lru_cache(maxsize=64)(_read_define_card)
clear_define_card_cache = _cached_define_card.cache_clear


def private_promise_refusal(card_id: str) -> Optional[str]:
    """Do not let an amendment stop on a question the owner cannot read. Leaves the cached Card to the guards that own it."""
    card = _read_define_card(str(resolve_kanban_db_path()), card_id)
    if card and card.amendment and card.amendment.digest and card.spec_path:
        text = _read_text(card.spec_path)
        if text and promise_digest(text) != card.amendment.digest and public_promise(text) is None:
            return PRIVATE_PROMISE
    return None


# --- pure handoff checks ----------------------------------------------------------------------------------------


def _undeclared(card: DefineCard) -> bool:
    if card.mode == INVESTIGATE_MODE:
        return card.report_path is None
    if card.mode in SPEC_MODES:
        return None in (card.spec_path, card.acceptance_path, card.scenario_dir)
    return True


def _is_prose(rel: str, kind: str) -> bool:
    return kind in ("file", "empty") and rel.endswith(".md")


def _entry_label(rel: str, kind: str) -> str:
    """A barrier-clean label for a non-prose entry: its safe extension, ``no extension`` or ``not a regular file``."""
    if kind == "other":
        return "not a regular file"
    suffix = Path(rel).suffix
    if not suffix:
        return "no extension"
    return suffix if _SAFE_SUFFIX_RE.fullmatch(suffix) and not contains_holdout_reference(suffix) else "other extension"


def _not_prose_line(bad: list[tuple[str, str]]) -> str:
    labels = sorted({_entry_label(rel, kind) for rel, kind in bad})
    shown = ", ".join(labels[:5]) + (f", +{len(labels) - 5} more" if len(labels) > 5 else "")
    verb = "entry in the hidden scenario directory is" if len(bad) == 1 else \
        "entries in the hidden scenario directory are"
    return f"scenarios_not_prose: {len(bad)} {verb} not a prose .md file ({shown})."


def _document_failures(card: DefineCard, scenario_dir: Path, state: HandoffState) -> list[str]:
    """What is wrong with `spec.md` and `acceptance.md`: as one generated pair on a stamped Card, else each by itself."""
    promise = promise_changed_failures(card.amendment_stamped, card.amendment, state.spec_text, approved=state.promise_approved)
    if promise and state.spec_text and public_promise(state.spec_text) is None:
        promise = ["promise_changed: " + PRIVATE_PROMISE]
    if card.generated:
        assert card.spec_path is not None and state.contract is not None  # `read_handoff_state` reads it for this Card
        spec, acceptance, entries = state.contract
        return contract_failures(spec, acceptance, card.spec_path.parent / "holdout", entries) + promise
    failures = spec_failures(scenario_dir, state) + promise
    if state.acceptance_text is None:
        return [*failures, ACCEPTANCE_MISSING]
    return failures + use_case_failures("acceptance.md", state.acceptance_text)


def define_handoff_failures(card: DefineCard, state: HandoffState) -> tuple[str, ...]:
    """The failed check lines (``<check>: <detail>``, empty when the handoff is complete). Lines carry check names,
    counts and extensions only, never a path or file name."""
    if _undeclared(card):
        mode = card.mode or "unknown"
        return (f"outputs_undeclared: the Card header does not declare every output path of mode `{mode}` as one "
                f"absolute path.",)
    if card.generated is False:
        return (CONTRACT_STAMP_INVALID,)
    if card.mode == INVESTIGATE_MODE:
        return () if state.report_ok else (
            "report_missing: the investigation report is missing or empty at the Investigation report path.",)
    assert card.scenario_dir is not None  # narrowed by _undeclared
    failures = _document_failures(card, card.scenario_dir, state)
    if not any(kind == "file" and rel.endswith(".md") for rel, kind in state.scenario_entries):
        failures.append("scenarios_missing: the hidden scenario directory holds no non-empty prose .md file.")
    bad = [(rel, kind) for rel, kind in state.scenario_entries if kind != "dir" and not _is_prose(rel, kind)]
    if bad:
        failures.append(_not_prose_line(bad))
    return tuple(failures)


def handoff_message(failures: tuple[str, ...]) -> str:
    lines = "\n".join(f"- {line}" for line in failures)
    return (f"{HANDOFF_PREFIX} {len(failures)} check(s) failed.\n{lines}\n"
            f"Fix each one, then call kanban_complete again.")


# --- shell: read the declared outputs ---------------------------------------------------------------------------


def _regular_stat(path: Optional[Path]) -> Optional[os.stat_result]:
    """``os.stat`` of a regular file, ``None`` when ``path`` is undeclared, missing or not a regular file."""
    if path is None:
        return None
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return st if stat.S_ISREG(st.st_mode) else None


def _nonempty_readable(path: Optional[Path]) -> bool:
    if _regular_stat(path) is None:
        return False
    assert path is not None
    with open(path, "rb") as fh:  # an unreadable output raises instead of reading as missing
        return bool(fh.read(1))


def _read_text(path: Optional[Path]) -> Optional[str]:
    if _regular_stat(path) is None:
        return None
    assert path is not None
    text = path.read_text(encoding="utf-8", errors="replace")
    return text if text else None


def _ineligible_text(path: Path) -> Optional[str]:
    """What an older amendment is checked against when ``path`` was just observed to be no document that can be kept:
    links are followed and any bytes are decoded. `DocumentChanged` when it is one by now, which would pass these checks
    without being the version on record."""
    entry = Path(os.path.realpath(path.parent.parent), path.parent.name, path.name)
    real = Path(os.path.realpath(path))
    if _regular_stat(real) is None:
        return None
    raw = real.read_bytes()
    if real == entry and is_public_document(raw):
        raise DocumentChanged("acceptance.md changed while it was read")
    return LINE_BREAK_RE.sub("\n", raw.decode("utf-8", "replace")) or None


def read_handoff_state(card: DefineCard) -> HandoffState:
    """Read the Card's declared outputs: a missing file is state, any other `OSError` propagates. The documents of a stamped
    Card are read only by the checked reader, and not at all when its stamp already refuses it."""
    contract, handed_over = None, None
    if card.generated and card.spec_path is not None and card.scenario_dir is not None:
        spec, acceptance, every = read_public_pair(card.spec_path.parent)
        handed_over = acceptance
        contract = spec, acceptance, every  # of every Unit: an amendment Card declares only its own Unit's scenarios
        spec_text, acceptance_text, entries = spec[0], acceptance[0], private_names(card.scenario_dir)
    elif card.generated is None:
        spec_text = _read_text(card.spec_path)
        if card.amendment is not None and card.acceptance_path is not None:  # one read is both checked and kept
            handed_over = observe_public_document(card.acceptance_path.parent, card.acceptance_path.name)
            exact, problem = handed_over
            acceptance_text = LINE_BREAK_RE.sub("\n", exact) if exact is not None \
                else _ineligible_text(card.acceptance_path) if problem else None
        else:
            acceptance_text = _read_text(card.acceptance_path)
        entries = scan_scenarios(card.scenario_dir)
    else:
        spec_text, acceptance_text, entries = None, None, ()
    return HandoffState(
        spec_text=spec_text,
        acceptance_text=acceptance_text,
        report_ok=_nonempty_readable(card.report_path),
        scenario_entries=entries,
        promise_approved=promise_change_allowed(card.card_id, card.workstream, card.unit, card.amendment, spec_text),
        contract=contract,
        handed_over=None if card.amendment is None else handed_over,
    )


# --- pure role-drift messages ----------------------------------------------------------------------------------


def _shown(text: str) -> str:
    """``text`` with each C0/C1 control, DEL and Unicode line or paragraph separator escaped (``\\xNN``, or
    ``\\uNNNN`` above U+00FF), so a path can never split a refusal line, ``str.splitlines()`` included."""
    return _CONTROL_CHAR_RE.sub(lambda m: f"\\x{ord(m.group()):02x}" if ord(m.group()) < 0x100
                                else f"\\u{ord(m.group()):04x}", text)


def _drift_entry(checkout: Path, files: tuple[str, ...]) -> str:
    more = len(files) - ROLE_DRIFT_MAX_FILES
    shown = ", ".join(_shown(f) for f in files[:ROLE_DRIFT_MAX_FILES])
    return f"{_shown(str(checkout))}: {shown}" + (f" (+{more} more)" if more > 0 else "")


def _entries(drift: RoleDrift) -> list[str]:
    """The refusal's entries: each checkout with modified files, then the overdue output."""
    return ([_drift_entry(checkout, files) for checkout, files in drift.modified]
            + ([f"{_shown(drift.overdue)}: missing or empty after {PRIMARY_OUTPUT_LIMIT_SECONDS} seconds"]
               if drift.overdue else []))


def role_drift_decision(card: DefineCard, *, elapsed: Optional[float], primary_ok: bool,
                        modified: tuple[DriftFinding, ...]) -> RoleDrift:
    """The one stop decision. ``elapsed`` is the current run's age in seconds (``None``: no run). Only a factory Card
    has an output contract, so only it has a deadline; one that declares no usable primary path is overdue too."""
    overdue = card.factory and elapsed is not None and elapsed >= PRIMARY_OUTPUT_LIMIT_SECONDS and not primary_ok
    return RoleDrift(modified, str(card.primary_path or "undeclared primary output") if overdue else None)


def role_drift_reason(drift: RoleDrift) -> str:
    """The ``kanban_block`` reason the refusal hands the worker."""
    return "role_drift: " + "; ".join(_entries(drift))


def _role_drift_frame(drift: RoleDrift) -> tuple[str, str]:
    """The refusal's first and last line (after the prefix); modified files come first."""
    total = sum(len(files) for _, files in drift.modified)
    if drift.modified:
        return (f"this Define Card's checkouts hold {total} modified tracked file(s). Editing tracked files is Build "
                "work.", "Every tool except kanban_block stays refused while these files are modified.")
    return (f"this Define Card reached its {PRIMARY_OUTPUT_LIMIT_SECONDS}-second limit without its primary output.",
            "Every tool except kanban_block stays refused while that output is missing or empty.")


def role_drift_message(drift: RoleDrift) -> str:
    first, last = _role_drift_frame(drift)
    lines = "\n".join(f"- {entry}" for entry in _entries(drift))
    return (f"{ROLE_DRIFT_PREFIX} {first}\n{lines}\n"
            'Stop now. Call kanban_block with kind "needs_input" and this reason:\n'
            f"{role_drift_reason(drift)}\n{last}")


def role_drift_why(drift: RoleDrift) -> str:
    """The ``why`` of the Card's ``role_drift`` Decision Trail row."""
    if drift.modified:
        return "A Define Card's checkout holds modified tracked files; editing them is Build work."
    return "A Define Card reached its time limit without its primary output."


def role_drift_evidence(drift: RoleDrift) -> dict[str, Any]:
    """Decision Trail ``evidence`` of a ``role_drift`` row (files capped like the refusal, ``count`` uncapped). It
    gains ``primary_output`` (its file name) and ``limit_seconds`` only when that output is overdue."""
    evidence: dict[str, Any] = {
        "checkouts": [{"path": str(checkout), "files": list(files[:ROLE_DRIFT_MAX_FILES]), "count": len(files)}
                      for checkout, files in drift.modified],
        "total": sum(len(files) for _, files in drift.modified)}
    if drift.overdue:
        evidence.update(primary_output=Path(drift.overdue).name, limit_seconds=PRIMARY_OUTPUT_LIMIT_SECONDS)
    return evidence


# --- shell: read the Card's own worktree, clock and primary output ----------------------------------------------


def _modified_tracked_files(checkout: Path) -> tuple[str, ...]:
    """``git status`` of ``checkout`` itself: an absolute directory holding its own ``.git`` entry (a gitfile for a
    linked worktree or submodule). Git is pointed at it explicitly, so neither parent discovery nor the checkout's
    ``core.worktree`` / ``core.bare`` can make it read another tree, and the command line overrides the checkout's
    ``core.fsmonitor`` hook and submodule ``ignore`` settings, which could hide a modification. Anything else raises
    before git runs."""
    if not checkout.is_absolute():
        raise RuntimeError(f"checkout path {checkout} is not absolute")
    try:
        os.lstat(checkout / ".git")
    except FileNotFoundError:
        raise RuntimeError(f"{checkout} is not a git checkout (no .git entry)") from None
    proc = run_git_ro(["-c", "core.fsmonitor=false", f"--git-dir={checkout / '.git'}", f"--work-tree={checkout}",
                       "status", "--porcelain=v1", "-z", "--untracked-files=no", "--ignore-submodules=untracked"],
                      cwd=checkout, env=clean_git_env(), text=False)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"git status in {checkout} failed: {detail}")
    # Bytes, not text mode: universal newlines would report a carriage return in a file name as a newline.
    return tuple(sorted({path for _, path in parse_status_z(proc.stdout.decode("utf-8"))}))


def role_drift_findings(card: DefineCard) -> RoleDrift:
    """`role_drift_decision` over the Card's own linked worktree, run clock and primary output; any read error raises.
    A ``.git`` directory is the registered checkout: skipped before dispatch, an error once the Card runs."""
    checkout, elapsed = card.workspace, None if card.run_started_at is None else time.time() - card.run_started_at
    files: tuple[str, ...] = ()
    if card.isolated and checkout is not None and not (checkout / ".git").is_dir():
        files = _modified_tracked_files(checkout)
    elif card.isolated and elapsed is not None:
        raise RuntimeError(f"workspace {checkout} is not this Card's own worktree")
    return role_drift_decision(card, elapsed=elapsed, primary_ok=_nonempty_readable(card.primary_path),
                               modified=((checkout, files),) if checkout is not None and files else ())
