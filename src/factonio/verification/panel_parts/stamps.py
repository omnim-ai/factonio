"""Card stamp patterns, trusted card-header parsing, phase classification, local-status helpers and (last) the one
validator of recorded Retry evidence.

`read_retry_row` decodes a Decision Trail row (`verification.panel.summarize_unit_retries`): a Mechanical Verification
receipt, a ``spawn_verify`` round or a recorded Panel consensus. Whatever it cannot say readably, or says twice in
conflict, is ``unknown``: never a rejection and never proof that there was none.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Mapping, NamedTuple, Optional, Sequence, TypeVar

from ...foundation.validators import full_sha_or_none, validate_unit_slug
from ...foundation.vocabulary import (
    INCONCLUSIVE_VERDICTS, MECHANICAL_VERIFY_STATUSES, PASS_VERDICTS, REJECT_VERDICTS, parse_iso,
)

_CardT = TypeVar("_CardT", bound=Mapping[str, Any])


# Panel identity (id, rigor, vendor) is parsed independently of the free-form display `model=` label,
# so no label content can make a lane vanish from aggregation.
_PANEL_TAG_RE = re.compile(r"Verification panel: `(vp_[a-z0-9]+)` \(rigor=`([^`\n]+)`, vendor=`([^`\n]+)`")
PANEL_MODEL_RE = re.compile(r", model=`([^\n]*)`\)")
# Arena identity is parsed independently of the free-form `model=` tail (see `_PANEL_TAG_RE`).
ARENA_TAG_RE = re.compile(
    r"- Arena: `(ar_[0-9a-f]{6,32})` \(role=`([^`\n]+)`, target=`([^`\n]+)`(?:, slot=`([^`\n]+)`)?, vendor=`([^`\n]+)`"
)
ARENA_ROLES: tuple[str, ...] = ("candidate", "judge")
# Generated cards stamp both the canonical ``- Workstream Mode:`` field and the ``- Mode:`` line; either parses.
MODE_LINE_RE = re.compile(r"^- (?:Workstream )?Mode: `([a-z]+)`$", re.MULTILINE)
REPORT_LINE_RE = re.compile(r"^- Investigation report path: `([^`\n]+)`$", re.MULTILINE)
# Mode contract headings stamped by `orchestrator.mode_contract_section` (incl. skip_define cards).
MODE_HEADINGS: tuple[tuple[str, str], ...] = (
    ("## Investigation Contract (read-only)", "investigate"),
    ("## Refactor Contract (behavior preservation)", "refactor"),
    ("## Behavior-Preservation Contract (refactor)", "refactor"),
    ("## Performance Contract (benchmark-checklist)", "perf"),
)
# Shared by every `MODE_HEADINGS` heading: text without it holds none of them.
MODE_HEADING_HINT = " Contract ("
REPO_LINE_RE = re.compile(r"^- Repository: `([^`\n]+)`", re.MULTILINE)
# `Unit` stamps: the orchestrator-written backticked line, or a strict single-token line (no prose).
UNIT_STAMP_RE = re.compile(r"^- Unit: `([^`\n]*)`[ \t\r]*$", re.MULTILINE)
UNIT_BARE_RE = re.compile(r"^- Unit: ([^\s`]+)[ \t\r]*$", re.MULTILINE)
# Any level-2 Markdown heading line (`^[ \t]*##(?:[ \t]|$)`, multiline), however indented and whether `##` is
# followed by spaces, a tab or nothing.
# Free-text sections a card body may carry; a body that opens with one has no trusted header at all.
_UNTRUSTED_HEADING_RE = re.compile(
    r"[ \t]*##[ \t]+(?:Request|Unit|Brief|Description|Problem|Instructions|Prior Institutional Memory)", re.IGNORECASE
)
# Evidence keys naming a spawned Code Check / Behavior Check card: canonical first, then legacy.
CODE_TASK_KEYS: tuple[str, ...] = ("verify_code_task_id", "verify_diff_task_id")
BEHAVIOR_TASK_KEYS: tuple[str, ...] = ("verify_behavior_task_id", "verify_blackbox_task_id")
_BEHAVIOR_CARD_KEYS: tuple[str, ...] = (*BEHAVIOR_TASK_KEYS, "behavior_card_id", "blackbox_card_id")


def parse_json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, str) and raw.strip():
        inner = raw[2:-2]
        # A one-string list without escapes or control characters (``["factonio:build"]``) decodes to that string.
        if raw.startswith('["') and raw.endswith('"]') and len(raw) >= 4 and '"' not in inner and "\\" not in inner \
                and inner.isprintable():
            return [inner]
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
        except ValueError:
            pass
    return []


def card_header_block(body: Any) -> str:
    """The orchestrator-written card header: everything before the first ``##`` heading after the leading one.

    Card stamps live in this header; free text (``## Request``, ``## Unit``, ``## Brief``, ...) follows it, so
    stamp parsers read only the header and untrusted prose can never forge a stamp. A body that opens with
    such a free-text heading has no header, and non-strings read as ``""`` too. CRLF and bare CR line endings
    are normalized to LF first, so a ``##\\r\\n`` heading ends the header exactly like ``##\\n``.
    """
    if not isinstance(body, str):
        return ""
    text = body.replace("\r\n", "\n").replace("\r", "\n") if "\r" in body else body
    if _UNTRUSTED_HEADING_RE.match(text):
        return ""
    return text[:_first_heading_after_start(text)]


def _first_heading_after_start(text: str) -> int:
    """Start of the first level-2 heading line after the first line (else ``len(text)``) of an LF-only text, found
    by scanning for ``##`` instead of trying a multiline regex at every position.

    One forward pass: every ``rfind`` stays inside the span the preceding ``find`` already scanned, and a failed
    candidate skips to the next line (any later ``##`` on it follows non-blank text), so the work is linear."""
    pos = text.find("\n") + 1  # the first line never holds the cut
    while pos:
        i = text.find("##", pos)
        if i == -1:
            break
        start = text.rfind("\n", pos - 1, i) + 1
        if not text[start:i].strip(" \t") and text[i + 2:i + 3] in ("", " ", "\t", "\n"):
            return start
        pos = text.find("\n", i) + 1
    return len(text)


def parse_panel_tag(body: Any) -> Optional[dict[str, Any]]:
    """Parse the ``- Verification panel: `vp_...` (rigor=..., vendor=..., model=...)`` card header stamp."""
    text = card_header_block(body)
    m = _PANEL_TAG_RE.search(text)
    if not m:
        return None
    model = PANEL_MODEL_RE.match(text, m.end())
    return {
        "panel_id": m.group(1),
        "rigor": m.group(2),
        "vendor": m.group(3),
        "model": model.group(1) if model else None,
    }


def has_pr_metadata(meta: Mapping[str, Any]) -> bool:
    return bool(meta.get("pr_number") or meta.get("published_pr") or meta.get("pr_url"))


KANBAN_UNAVAILABLE = {
    "missing": "kanban.db not found: no local verification recorded.",
    "unreadable": "kanban.db unreadable: local verification cannot be confirmed.",
}


def status_result(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "verified": False,
        "mode": "none",
        "consensus": "none",
        "reason": "",
        "panel_id": None,
        "base_branch": None,
        "lanes": [],
    }
    base.update(fields)
    return base


def evidence_id(ev: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    """First non-``None`` evidence value among ``keys`` (canonical keys listed before legacy ones)."""
    return next((ev[key] for key in keys if ev.get(key) is not None), None)


def mechanical_checks_row_matches(ev: Mapping[str, Any], *, branch: str, base_branch: str, sha: str) -> bool:
    return (evidence_id(ev, _BEHAVIOR_CARD_KEYS) is None
            and (ev.get("branch"), ev.get("base_branch"), ev.get("head_sha")) == (branch, base_branch, sha))


def phase_passed(cards: list[dict[str, Any]], phase: str) -> bool:
    return any(c["phase"] == phase and c["status"] == "done" and c["verdict"] == "pass" for c in cards)


# Exact precedence order: skills win over titles; first match wins within each table.
# Historical skills and title prefixes (implement, verify-diff, verify-blackbox) classify into the canonical phases.
# The specialist reviewer skill comes first and has no title rule: its title (which names an owner-chosen reviewer)
# is never read, so no reviewer name can make it a built-in check. The Retry-limit assessment comes first in both
# tables, so neither its skill nor its `[assess]` title can classify it as a Build or Verify Card.
_SKILL_PHASE_ORDER: tuple[tuple[str, str], ...] = (
    ("factonio:assess", "assess"),
    ("factonio:verify-specialist", "verify-specialist"),
    ("factonio:verify-diff", "verify-code"),
    ("factonio:verify-code", "verify-code"),
    ("factonio:verify-blackbox", "verify-behavior"),
    ("factonio:verify-behavior", "verify-behavior"),
    ("factonio:define", "define"),
    ("factonio:design", "design"),
    ("factonio:implement", "build"),
    ("factonio:build", "build"),
)
_TITLE_PHASE_RULES: tuple[tuple[str, Optional[str], str], ...] = (
    ("[assess]", None, "assess"),
    ("[define]", "definition:", "define"),
    ("[design]", "design:", "design"),
    ("[verify:diff]", "diff check", "verify-code"),
    ("[verify:code]", "code check", "verify-code"),
    ("[verify:blackbox]", "black-box", "verify-behavior"),
    ("[verify:behavior]", "behavior check", "verify-behavior"),
    ("[implement]", None, "build"),
    ("[build]", None, "build"),
)


_SPECIALIST_STAMP_RE = re.compile(
    r"^- Specialist reviewer: `([a-z][a-z0-9-]{0,39})` \(role=`(required|advisory)`, policy=`([0-9a-f]{64}|none)`, "
    r"brief=`([0-9a-f]{64})`\)[ \t]*$", re.MULTILINE)


def specialist_stamp_line(reviewer_id: str, role: str, policy_revision: Optional[str], brief_sha256: str) -> str:
    """The ``- Specialist reviewer: ...`` card header stamp; ``ValueError`` unless `parse_specialist_stamp` reads it
    back exactly (so a writer can never emit a stamp the readers would drop)."""
    line = (f"- Specialist reviewer: `{reviewer_id}` (role=`{role}`, policy=`{policy_revision or 'none'}`, "
            f"brief=`{brief_sha256}`)\n")
    parsed = parse_specialist_stamp(line)
    if parsed != {"reviewer_id": reviewer_id, "role": role, "policy_revision": policy_revision,
                  "brief_sha256": brief_sha256}:
        raise ValueError("specialist stamp fields must be a reviewer id, a role, a 64-hex revision or None, "
                         "and a 64-hex brief digest")
    return line


def parse_specialist_stamp(body: Any) -> Optional[dict[str, Any]]:
    """The one ``- Specialist reviewer:`` stamp of the trusted card header, else ``None`` (none, or more than one).

    Only `card_header_block` is read: the reviewer brief is rendered after the header, so its text cannot forge one.
    """
    found = _SPECIALIST_STAMP_RE.findall(card_header_block(body))
    if len(found) != 1:
        return None
    reviewer_id, role, policy, brief = found[0]
    return {"reviewer_id": reviewer_id, "role": role, "policy_revision": None if policy == "none" else policy,
            "brief_sha256": brief}


def classify_phase(task: dict[str, Any]) -> str:
    """Classify a Factonio Kanban card into its pipeline phase."""
    skill_set = {s.lower() for s in parse_json_list(task.get("skills"))}
    for skill, phase in _SKILL_PHASE_ORDER:
        if skill in skill_set:
            return phase
    title = str(task.get("title") or "").lower()
    for prefix, needle, phase in _TITLE_PHASE_RULES:
        if title.startswith(prefix) or (needle is not None and needle in title):
            return phase
    return "other"


def workstream_of(card: Mapping[str, Any]) -> str:
    return str(card.get("workstream") or "")


def group_by_workstream(cards: Iterable[_CardT]) -> dict[str, list[_CardT]]:
    """``cards`` per ``workstream`` (``""``: none), in input order."""
    out: dict[str, list[_CardT]] = {}
    for card in cards:
        out.setdefault(workstream_of(card), []).append(card)
    return out


SPAWN_VERIFY, PANEL_CONSENSUS = "spawn_verify", "verify_panel_consensus"
UNRECORDED = "unrecorded"  # a roster field its round never recorded (no Card stamp spells it)


def mappings(value: Any) -> list[Mapping[str, Any]]:
    """The objects of a list (or tuple) ``value``; anything else holds none."""
    return [v for v in value if isinstance(v, Mapping)] if isinstance(value, (list, tuple)) else []


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _roster(ev: Mapping[str, Any]) -> Any:
    """A ``spawn_verify`` row's specialist entries: ``[]`` without a roster, ``None`` for one without its reviewers."""
    roster = ev.get("specialists")
    return [] if roster is None else roster.get("reviewers") if isinstance(roster, Mapping) else None


def spawn_verify_members(ev: Mapping[str, Any]) -> dict[str, list[Optional[Mapping[str, Any]]]]:
    """Every Card a ``spawn_verify`` row names, whole or partial, with each claim the row makes about it: ``None`` for a
    built-in check (the pair or a Panel lane), its roster entry (``id``, ``role``) for a specialist reviewer."""
    members: dict[str, list[Optional[Mapping[str, Any]]]] = {}
    for lane in (*mappings(ev.get("panel_lanes")), ev):
        for keys in (CODE_TASK_KEYS, BEHAVIOR_TASK_KEYS):
            if _text(cid := evidence_id(lane, keys)):
                members.setdefault(cid, []).append(None)
    for entry in mappings(_roster(ev)):
        if _text(entry.get("card_id")):
            members.setdefault(entry["card_id"], []).append(entry)
    return members


def _spawn_readable(ev: Mapping[str, Any]) -> bool:
    """Is `spawn_verify_members` every Card the row recorded: lists of objects, each Card id text or absent, a full head
    or none, and each reviewer with an id, a known role and text digests?"""
    lanes, roster = [] if ev.get("panel_lanes") is None else ev["panel_lanes"], _roster(ev)
    if not all(isinstance(v, list) and len(mappings(v)) == len(v) for v in (lanes, roster)):
        return False
    ids = [lane.get(key) for lane in (*lanes, ev) for key in (*CODE_TASK_KEYS, *BEHAVIOR_TASK_KEYS)]
    digests = [(ev.get("specialists") or {}).get("policy_revision"), *(e.get("brief_sha256") for e in roster)]
    return all(v is None or _text(v) for v in (*ids, *digests, *(e.get("card_id") for e in roster))) \
        and (ev.get("head_sha") is None or full_sha_or_none(ev["head_sha"]) is not None) \
        and all(_text(e.get("id")) and e.get("role") in ("required", "advisory") for e in roster)


class Reviewer(NamedTuple):
    """A specialist reviewer as a Card stamp or a round's roster records it."""

    reviewer_id: str
    role: str
    policy_revision: Optional[str]
    brief_sha256: Optional[str]

    def matches(self, stamp: "Reviewer") -> bool:
        """Does this roster entry say what the Card's ``stamp`` says, in every field the roster recorded?"""
        return all(mine in (UNRECORDED, theirs) for mine, theirs in zip(self, stamp, strict=True))


def verdict_mark(verdict: Any) -> Optional[str]:
    """What a built-in check's recorded ``verdict`` proves; one outside the vocabulary proves nothing."""
    said = verdict.strip().lower() if isinstance(verdict, str) else ""
    if said in REJECT_VERDICTS:
        return "reject"
    return None if said in PASS_VERDICTS | INCONCLUSIVE_VERDICTS else "unknown"


class Role(NamedTuple):
    """Why a check governs its round: its ``reviewer`` (``None``: a built-in check) and every head its round pinned."""

    reviewer: Optional[str] = None
    pins: frozenset[str] = frozenset()


class Claim(NamedTuple):
    """One ``spawn_verify`` row naming a check: the Build ``slot`` (`rounds.Slot`) it was spawned for
    (``named``: by Card id, else by Unit and time), its rostered ``reviewer`` (``None``: a built-in check) and the head the round pinned."""

    slot: tuple[Optional[str], int]
    named: bool
    reviewer: Optional[Reviewer]
    pin: Optional[str]


class RetryRow(NamedTuple):
    """One decoded row. ``mark``: what the row itself proves about its Build (``reject``, ``unknown``, ``None``:
    nothing). ``unit`` is canonical (``None``: it names none); not ``scoped``: whose Unit it is cannot be read."""

    decision: str
    build: str
    unit: Optional[str]
    scoped: bool
    at: Optional[float]
    mark: Optional[str]
    members: Mapping[str, Sequence[Optional[Reviewer]]]
    head: Optional[str]
    panel: Optional[str]
    lanes: Sequence[str]


def _reviewers(ev: Mapping[str, Any]) -> dict[str, list[Optional[Reviewer]]]:
    policy = (ev.get("specialists") or {}).get("policy_revision", UNRECORDED)
    return {cid: [None if e is None else Reviewer(e["id"], e["role"], policy, e.get("brief_sha256", UNRECORDED))
                  for e in entries] for cid, entries in spawn_verify_members(ev).items()}


def _receipt_mark(ev: Mapping[str, Any], result: Any) -> Optional[str]:
    status = ev.get("status")
    if not isinstance(status, str) or status not in MECHANICAL_VERIFY_STATUSES \
            or (result in MECHANICAL_VERIFY_STATUSES and result != status):
        return "unknown"
    return "reject" if status == "fail" else None


def _consensus_mark(ev: Mapping[str, Any], result: Any) -> Optional[str]:
    lanes = mappings(ev.get("lanes"))
    rejected = any(lane.get("verdict") in tuple(REJECT_VERDICTS) for lane in lanes)
    if result not in ("pass", "reject", "inconclusive") or not _text(ev.get("panel_id")) \
            or not isinstance(ev.get("lanes"), list) or len(lanes) != len(ev["lanes"]) \
            or not all(_text(lane.get("task_id")) for lane in lanes) or (rejected and result != "reject"):
        return "unknown"
    return "reject" if result == "reject" else None


def _unit(ev: Mapping[str, Any]) -> tuple[Optional[str], bool]:
    """``(canonical Unit, readable)`` of a row's ``unit``: the slug rule of a Card's own stamp."""
    if ev.get("unit") is None:
        return None, True
    try:
        return validate_unit_slug(ev["unit"]), True
    except ValueError:
        return None, False


def read_retry_row(row: Mapping[str, Any]) -> RetryRow:
    """``row`` (`trail.verify_rows_from_trail`) decoded and validated once, before anything is bound to a Build."""
    raw, decision = row.get("evidence"), row.get("decision")
    ev: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    unit, scoped = _unit(ev) if ev and decision != PANEL_CONSENSUS else (None, False)
    if decision == PANEL_CONSENSUS:
        mark = _consensus_mark(ev, row.get("result"))
    elif not scoped:
        mark = "unknown"
    elif decision == SPAWN_VERIFY:
        mark = None if _spawn_readable(ev) else "unknown"
    else:
        mark = _receipt_mark(ev, row.get("result"))
    try:
        at: Optional[float] = parse_iso(str(row.get("ts"))).timestamp()
    except ValueError:
        at = None
    return RetryRow(
        str(decision), str(row.get("card_id") or ""), unit, scoped, at, mark,
        _reviewers(ev) if decision == SPAWN_VERIFY and mark is None else {}, full_sha_or_none(ev.get("head_sha")),
        ev["panel_id"] if _text(ev.get("panel_id")) else None,
        [lane["task_id"] for lane in mappings(ev.get("lanes")) if _text(lane.get("task_id"))])
