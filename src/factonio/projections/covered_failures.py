"""What one rejected review round failed on (pure, zero I/O): the exact failing set a Countersign pins, shared by the
review the owner may dismiss (`rejection_dismissal`) and the summary a Countersign shows before it (`actions`).

Only the pinned Cards, the pinned panel's non-pass lanes or the pinned required reviewers count: never a passing lane,
an advisory reviewer or an earlier round. A failure's finding is its deciding run's own recorded text, one scrubbed line
per finding; text that is absent, unreadable or withheld is said to be unavailable, never replaced. A finding recorded
as non-blocking failed nothing, so it is never one of them. `stands_against` says the same set as one verified sentence,
without any of that text: a reviewer's words can be advice, and nothing here tells advice from a symptom."""

from __future__ import annotations

import json
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from ..foundation.vocabulary import HOLDOUT_REDACTED, WITHHELD_BARRIER, barrier_text, hidden_names
from ..metrics.workstream_summary import norm_phase
from ..verification.findings_ledger import recorded_severity
from ..verification.panel import verdict_bucket
from . import taxonomy
from .served import quoted, served_text
from .workstream_units import WorkstreamFacts

FINDING_MAX_CHARS = 280
FINDINGS_SHOWN = 3
SPECIALIST_REVIEW = "Required specialist reviews"
NO_FINDING_TEXT = "No finding text is available."
_PHASE_LABELS: Mapping[str, str] = dict(taxonomy.CARD_PHASES_LABELS)
_VERDICT_WORDS: Mapping[str, str] = {"reject": "Rejected", "inconclusive": "Inconclusive", "pass": "Passed"}
_FAILING = ("reject", "inconclusive")
# A recorded finding's own statement, by what recorded it; a Behavior Check serves only its symptom fields.
_BEHAVIOR_FIELDS = (("observed", "Observed"), ("expected", "Expected"))
_TEXT_FIELDS = ("issue", "message", "rule")
Row = Mapping[str, Any]


class Failure(NamedTuple):
    what: str  # the check, lane or reviewer with its Verdict
    card_id: Optional[str]  # served
    findings: Sequence[str] = ()  # scrubbed one-line texts
    name: Optional[str] = None  # ``what`` without its Verdict; ``None``: not recorded or withheld
    bucket: str = "inconclusive"  # `verdict_bucket`
    notes: str = "none"  # how much of what the reviewer recorded ``findings`` holds (`_served`)


class CoveredChecks(NamedTuple):
    review: str  # the review's served name
    round_index: Optional[int]
    failing: Sequence[Row]  # the pinned failing Cards
    lanes: Sequence[Row]  # every lane of the pinned panel
    against: Sequence[Row]  # its lanes that did not pass
    failures: Sequence[Failure]


def text(value: Any, roots: Sequence[str]) -> str:
    """One served line; a withheld value reads as the redaction marker, never as absent."""
    return served_text(str(value), roots=roots) or HOLDOUT_REDACTED


def failure(name: Optional[str], verdict: Any, card_id: Any, noted: tuple[list[str], str], roots: Sequence[str]) -> Failure:
    """``noted``: its findings and `_served` state. A check without a ``name`` is called one in ``what`` and never guessed."""
    word = _VERDICT_WORDS.get(str(verdict), taxonomy.humanize(str(verdict or "no verdict")))
    return Failure(f"{text(name or 'Check', roots)} · {word}", text(card_id, roots), noted[0], served_text(name, roots=roots),
                   verdict_bucket(verdict) or "none", noted[1])


# --- finding text --------------------------------------------------------------------------------------------------


def _statement(item: Any, behavior: bool) -> Optional[str]:
    if not isinstance(item, Mapping):
        return item if isinstance(item, str) and not behavior else None
    if behavior:
        said = [f"{label}: {item[k].strip()}" for k, label in _BEHAVIOR_FIELDS
                if isinstance(item.get(k), str) and item[k].strip()]
        return " ".join(s if s.endswith((".", "!", "?")) else f"{s}." for s in said) or None
    return next((item[k] for k in _TEXT_FIELDS if isinstance(item.get(k), str) and item[k].strip()), None)


def _says(item: Any) -> bool:
    """Was anything recorded beside the entry's own classification?"""
    parts = [v for k, v in item.items() if k not in ("id", "kind", "severity", "status")] if isinstance(item, Mapping) else [item]
    return any(p.strip() if isinstance(p, str) else p for p in parts)


def _served_finding(item: Any, said: Optional[str], roots: Sequence[str]) -> Optional[str]:
    safe = barrier_text(said, hidden_names(item, ())) if said else WITHHELD_BARRIER
    return None if safe == WITHHELD_BARRIER else served_text(safe, FINDING_MAX_CHARS, roots)


def finding_texts(items: Any, roots: Sequence[str], *, behavior: bool = False) -> list[str]:
    """Each blocking finding (`recorded_severity`) as one scrubbed line; one that states nothing readable or is withheld
    is left out."""
    lines = [_served_finding(i, _statement(i, behavior), roots) for i in (items if isinstance(items, (list, tuple)) else ())
             if recorded_severity(i) == "blocking"]
    return [line for line in lines if line is not None]


def _held(items: Any) -> list[Any]:
    """What was recorded in ``items``: each entry that `_says` something; a value that is no list is one malformed entry."""
    if items is None:
        return []
    return [i for i in items if _says(i)] if isinstance(items, (list, tuple)) else [items]


def _served(lines: list[str], listed: int, left_out: int = 0) -> tuple[list[str], str]:
    """``lines``, the text Details lists, with how much that is of what was recorded: ``listed`` entries of the kind it
    lists and ``left_out`` ones it never does. ``shown``: all; ``part``; ``withheld``: none, their text is unsafe or
    malformed; ``unlisted``: none, though nothing was withheld; ``none``: nothing was recorded."""
    if not listed + left_out:
        return lines, "none"
    if lines:  # `summary` counts the lines past `FINDINGS_SHOWN` without their text
        return lines, "shown" if listed + left_out == len(lines) <= FINDINGS_SHOWN else "part"
    return lines, "withheld" if listed and not left_out else "unlisted"


def _recorded(raw: Any) -> Any:
    try:
        return json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return raw


def check_notes(bucket: Optional[str], findings: Any, limits: Any, prior: Any, roots: Sequence[str], *, behavior: bool
                ) -> tuple[list[str], str]:
    """The `_served` notes of a check that came to ``bucket``: its blocking findings, else an inconclusive Code Check's
    disclosed limits. Its advisories, its evidence that a ``prior`` finding is still open and an inconclusive Behavior
    Check's limits are recorded too, but Details never lists them. A limit never explains a rejection."""
    held, limited = _held(findings), _held(limits) if bucket == "inconclusive" else []
    lines, listed = finding_texts(findings, roots, behavior=behavior), sum(recorded_severity(i) == "blocking" for i in held)
    still_open = [i for i in _held(prior) if not (isinstance(i, Mapping) and i.get("status") == "fixed")]
    left_out = len(held) - listed + len(still_open)
    if lines or behavior:
        return _served(lines, listed, left_out + len(limited))
    return _served(finding_texts(limited, roots), listed + len(limited), left_out)


def _card_findings(card: Row, facts: WorkstreamFacts) -> tuple[list[str], str]:
    """The `check_notes` of the run that decided ``card``: its newest, only when it recorded the Verdict the Card serves. An
    earlier run's are history."""
    run = (facts.runs.get(str(card.get("id"))) or ({},))[-1]
    bucket = verdict_bucket(card.get("verdict"))
    if bucket not in _FAILING or verdict_bucket(run.get("verdict")) != bucket:
        return [], "none"
    return check_notes(bucket, _recorded(run.get("findings")), _recorded(run.get("limits")), _recorded(run.get("prior")),
                       facts.host_roots, behavior=norm_phase(card) == "verify-behavior")


# --- the failing set of each scope ---------------------------------------------------------------------------------


def covered_checks(cards: Sequence[Row], pins: Row, facts: WorkstreamFacts, rounds: Sequence[Sequence[Row]]
                   ) -> Optional[CoveredChecks]:
    """The built-in failures ``pins`` (``verify_card_ids``, ``panel_id``) cover among a Unit's ``cards``; ``None`` when
    a pinned Card or panel is not here."""
    by_id, panel, roots = {str(c.get("id")): c for c in cards}, pins.get("panel_id"), facts.host_roots
    lanes = [c for c in cards if panel is not None and c.get("panel_id") == panel]
    if any(cid not in by_id for cid in pins["verify_card_ids"]) or (panel is not None and not lanes):
        return None
    failing = [by_id[cid] for cid in pins["verify_card_ids"]]
    against = [c for c in lanes if verdict_bucket(c.get("verdict")) in _FAILING]
    ids = {str(c.get("id")) for c in (*failing, *lanes)}
    index = max((i for i, rnd in enumerate(rounds, 1) if any(str(c.get("id")) in ids for c in rnd)), default=None)
    names = {str(c.get("id")): _PHASE_LABELS.get(str(norm_phase(c))) for c in (*failing, *lanes)}
    failures = [failure(names[str(c.get("id"))], c.get("verdict"), c.get("id"), _card_findings(c, facts), roots) for c in failing]
    failures += [failure(f"{names[str(c.get('id'))] or 'Check'} ({c.get('panel_vendor') or 'panel lane'})", c.get("verdict"),
                         c.get("id"), _card_findings(c, facts), roots) for c in against]
    review = f"AI review panel {text(panel, roots)}" if panel is not None else " and ".join(sorted({n or "Check" for n in names.values()}))
    # Every lane passed, yet the panel did not (one vendor).
    return CoveredChecks(review, index, failing, lanes, against, failures or [Failure(f"{review} · Inconclusive", None, name=review)])


def reviewer_rows(review: Row, reviewer_ids: Sequence[str]) -> list[Row]:
    """The rows of exactly ``reviewer_ids`` in one decided specialist review, by id."""
    wanted = set(reviewer_ids)
    return sorted((r for r in review.get("reviewers") or () if r.get("id") in wanted), key=lambda r: str(r["id"]))


def reviewer_failures(rows: Sequence[Row], roots: Sequence[str]) -> list[Failure]:
    """Each failing reviewer with its recorded findings, else the reason it gave."""
    def said(row: Row) -> tuple[list[str], str]:
        held, reason = _held(row.get("findings")), _held([row.get("reason") or ""])
        lines = finding_texts(row.get("findings"), roots)
        return _served(lines, len(held)) if lines else _served(finding_texts(reason, roots), len(held) + len(reason))

    return [failure(r.get("name") or r["id"], r.get("verdict") or r.get("state"), r.get("card_id"), said(r), roots) for r in rows]


def report_failures(reports: Sequence[Row], repo: Row, roots: Sequence[str]) -> list[Failure]:
    """The checks behind completed `findings_ledger.review_reports` of a Repository entry ``repo``, which names its reviewers."""
    names = {f"specialist:{r['id']}": r.get("name") for r in repo.get("specialist_reviewers") or () if isinstance(r, Mapping) and "id" in r}
    out = []
    for r in reports:
        lane, meta, bucket = r["lane"], r["metadata"], verdict_bucket(r["verdict"])
        if lane in ("code", "behavior"):
            notes = check_notes(bucket, meta.get("findings"), meta.get("disclosed_limits"), meta.get("prior_findings"), roots,
                                behavior=lane == "behavior")
            out.append(failure(_PHASE_LABELS.get(f"verify-{lane}"), r["verdict"], r["card_id"], notes, roots))
        else:
            row = {**meta, "id": lane.partition(":")[2], "name": names.get(lane), "verdict": r["verdict"], "card_id": r["card_id"]}
            out += reviewer_failures([row], roots)
    return out


_CAME_TO = (("reject", "rejected the change"), ("inconclusive", "reached no conclusion"), ("none", "recorded no result"))
UNNAMED = "A check whose name is not recorded"
UNLISTED_NOTES = "Review notes were recorded, but they are not available in Details."


def stands_against(failures: Sequence[Failure]) -> str:
    """Which checks stand against the change, what each came to and where the notes are: only recorded facts, no recorded
    text."""
    out = []
    for bucket, came_to in _CAME_TO:
        names = list(dict.fromkeys(f.name or UNNAMED for f in failures if f.bucket == bucket))
        if names:
            out.append(f"{', '.join(names[:-1])}{' and ' if names[1:] else ''}{names[-1]} {came_to}.")
    notes = {f.notes for f in failures}
    if notes & {"shown", "part"}:
        out.append("The review notes are in Details." if notes == {"shown"} else
                   "The review notes are in Details, except those that are missing or cannot be shown.")
    elif failures:
        out.append(UNLISTED_NOTES if "unlisted" in notes else "The review notes cannot be shown safely." if "withheld" in notes else
                   "No review notes were recorded.")
    return " ".join(out)


def review_line(review: str, round_index: Any) -> str:
    """The review and its round in one line."""
    return review + ("" if round_index is None else f" · Round {round_index}")


def summary(review: str, failures: Sequence[Failure]) -> str:
    """The plain-text failures a Countersign of ``review`` covers, numbered, each with its findings; one line, as every
    served label is."""
    out = [f"Covers {len(failures)} failure{'' if len(failures) == 1 else 's'} of {review}:"]
    for n, failure in enumerate(failures, 1):
        shown, more = failure.findings[:FINDINGS_SHOWN], len(failure.findings) - FINDINGS_SHOWN
        said = " ".join(quoted(line, FINDING_MAX_CHARS) or NO_FINDING_TEXT for line in shown) + (f" and {more} more." if more > 0 else "")
        out.append(f"({n}) {failure.what}: {said or NO_FINDING_TEXT}")
    return " ".join(out)
