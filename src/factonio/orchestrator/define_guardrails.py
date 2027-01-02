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
from ..foundation.run_files import private_names, read_public_document
from ..foundation.store_kanban import read_task_row, resolve_kanban_db_path
from ..foundation.vocabulary import SPEC_MODES, contains_holdout_reference
from ..trail.reader_text import references_scenario
from ..verification.define_outputs import INVESTIGATE_MODE, DefineCard, HandoffState, define_card_from_row
from ..verification.definition import Definition, DefinitionRefused, decode_definition, specification_view
from ..verification.retry_assessment import promise_changed_failures, promise_digest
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
    from .. import ledger
    from ..ledger.plans import amendment_request, governing_plan
    from ..verification.retry_assessment import AmendmentStamps
    from .run_documents import original_promise

    mode = amendment = unit = None
    if row["workstream"] and "factonio:define" in (row["skills"] or ""):
        events = ledger.read(row["workstream"])
        plan = governing_plan(events)
        request = amendment_request(events, card_id)
        if plan.origin and (plan.card_id == card_id or request):
            mode = plan.origin.data["mode"]
        if request:
            unit = request.data["unit"]
            amendment = AmendmentStamps(request.data["reason"], request.cause, original_promise(events, request))
    card = define_card_from_row(row, requested_mode=mode, amendment=amendment, unit=unit)
    claimed = row["status"] == "running" or row["current_run_id"] is not None
    if card is not None and claimed and not isinstance(card.run_started_at, int):
        raise RuntimeError(f"the current run of Card {card_id} has no readable start time")
    return card


_cached_define_card = functools.lru_cache(maxsize=64)(_read_define_card)
clear_define_card_cache = _cached_define_card.cache_clear


def _unreadable_change(card: DefineCard, definition: Definition) -> bool:
    from .. import ledger
    from ..ledger.plans import amendment_request, governing_plan
    from .run_documents import recorded_promise

    if not card.amendment or not card.amendment.digest or promise_digest(definition) == card.amendment.digest:
        return False
    events = ledger.read(card.workstream)
    request = amendment_request(events, card.card_id)
    prior = governing_plan(events[:request.n - 1]).submission if request else None
    if not prior:
        return True
    before, digest = recorded_promise(prior)
    return digest != card.amendment.digest or public_promise(before, definition, digest) is None


def private_promise_refusal(card_id: str) -> Optional[str]:
    """Do not let an amendment stop on a question the owner cannot read. Leaves the cached Card to the guards that own it."""
    card = _read_define_card(str(resolve_kanban_db_path()), card_id)
    if card and card.amendment and card.amendment.digest and card.primary_path:
        try:
            _, definition = read_definition(card.primary_path.parent)
        except DefinitionRefused:
            return PRIVATE_PROMISE
        if _unreadable_change(card, definition):
            return PRIVATE_PROMISE
    return None


def _undeclared(card: DefineCard) -> bool:
    if card.mode == INVESTIGATE_MODE:
        return card.primary_path is None
    return (card.mode not in SPEC_MODES or not card.primary_path or card.primary_path.name != "definition.json"
            or not card.scenario_dir)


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


def _document_failures(card: DefineCard, state: HandoffState) -> list[str]:
    definition = state.definition
    if not definition:
        return [state.problem or "definition.json is missing or empty."]
    failures = promise_changed_failures(card.amendment_stamped, card.amendment, definition, approved=state.promise_approved)
    for needed, field in ((card.mode == "bug", "regression"), (card.escaped, "gap_analysis"),
                          (card.arena == "judge", "synthesis")):
        if needed and not getattr(definition, field):
            failures.append(f"definition.json needs `{field}` for this Card.")
    return failures


def define_handoff_failures(card: DefineCard, state: HandoffState) -> tuple[str, ...]:
    """The failed check lines (``<check>: <detail>``, empty when the handoff is complete). Lines carry check names,
    counts and extensions only, never a path or file name."""
    if _undeclared(card):
        mode = card.mode or "unknown"
        return (f"outputs_undeclared: the Card header does not declare every output path of mode `{mode}` as one "
                f"absolute path.",)
    if card.mode == INVESTIGATE_MODE:
        return () if state.report_ok else (
            "report_missing: the investigation report is missing or empty at the Investigation report path.",)
    failures = _document_failures(card, state)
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


def read_definition(folder: Path) -> tuple[str, Definition]:
    text, why = read_public_document(folder, "definition.json")
    if text is None:
        raise DefinitionRefused(f"definition.json {why or 'is missing or empty'}.")
    definition = decode_definition(text.encode())
    root = folder / "holdout"
    specification = specification_view(definition)
    names = {str(root)}
    for rel, kind in private_names(root):
        if kind != "dir":
            names.update((rel, rel.rsplit("/", 1)[-1]))
    if references_scenario(specification, names):
        reason = "definition.json refers to private verification material."
        if str(root) in specification:
            reason = f"definition_references_private_material: {reason}"
        raise DefinitionRefused(reason)
    return text, definition


def read_handoff_state(card: DefineCard) -> HandoffState:
    if card.mode == INVESTIGATE_MODE:
        return HandoffState(report_ok=_nonempty_readable(card.primary_path))
    if not card.primary_path or not card.scenario_dir:
        return HandoffState()
    entries = private_names(card.scenario_dir)
    try:
        text, definition = read_definition(card.primary_path.parent)
    except DefinitionRefused as exc:
        return HandoffState(problem=str(exc), scenario_entries=entries)
    # The approval names the promise by its digest. What a later filter would hide in it takes nothing back.
    approved = promise_change_allowed(card.card_id, card.workstream, card.unit, card.amendment, definition)
    if not approved and _unreadable_change(card, definition):
        return HandoffState(problem="promise_changed: " + PRIVATE_PROMISE, scenario_entries=entries)
    return HandoffState(text, definition, scenario_entries=entries, promise_approved=approved)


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
    info = _regular_stat(card.primary_path)
    return role_drift_decision(card, elapsed=elapsed, primary_ok=bool(info and info.st_size),
                               modified=((checkout, files),) if checkout is not None and files else ())
