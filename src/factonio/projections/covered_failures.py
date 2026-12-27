"""What one rejected review round failed on (pure, zero I/O): the exact failing set a Countersign pins, shared by the
review the owner may dismiss (`rejection_dismissal`) and the summary a Countersign shows before it (`actions`).

Only the pinned Cards, the pinned panel's non-pass lanes or the pinned required reviewers count: never a passing lane,
an advisory reviewer or an earlier round. A failure's finding is its deciding run's own recorded text, one scrubbed line
per finding; text that is absent, unreadable or withheld is said to be unavailable, never replaced. A finding recorded
as non-blocking failed nothing, so it is never one of them."""

from __future__ import annotations

import json
import re
from functools import partial
from typing import Any, Callable, Mapping, NamedTuple, Optional, Sequence

from ..foundation.vocabulary import HOLDOUT_REDACTED, WITHHELD_BARRIER, barrier_text, hidden_names
from ..metrics.workstream_summary import norm_phase
from ..verification.findings_ledger import recorded_severity
from ..verification.panel import verdict_bucket
from . import taxonomy
from .served import plain_line, served_text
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
    symptoms: Sequence[str] = ()  # those of them a question may repeat (`served.plain_line`)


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


Read = Callable[[Any, int, Sequence[str]], Optional[str]]  # `served_text` or `plain_line`


def _named(name: Any, verdict: Any, card_id: Any, said: Callable[[Read], Sequence[str]], roots: Sequence[str]) -> Failure:
    word = _VERDICT_WORDS.get(str(verdict), taxonomy.humanize(str(verdict or "no verdict")))
    return Failure(f"{text(name, roots)} · {word}", text(card_id, roots), said(served_text), said(plain_line))


# --- finding text --------------------------------------------------------------------------------------------------


def _statement(item: Any, behavior: bool) -> Optional[str]:
    if not isinstance(item, Mapping):
        return item if isinstance(item, str) and not behavior else None
    if behavior:
        said = [f"{label}: {item[k].strip()}" for k, label in _BEHAVIOR_FIELDS
                if isinstance(item.get(k), str) and item[k].strip()]
        return " ".join(s if s.endswith((".", "!", "?")) else f"{s}." for s in said) or None
    return next((item[k] for k in _TEXT_FIELDS if isinstance(item.get(k), str) and item[k].strip()), None)


def finding_texts(items: Any, roots: Sequence[str], *, behavior: bool = False, read: Read = served_text) -> list[str]:
    """Each blocking finding (`recorded_severity`) as one scrubbed line; one that states nothing readable or is withheld
    is left out, as is one ``read`` refuses."""
    out = []
    for item in items if isinstance(items, (list, tuple)) else ():
        if recorded_severity(item) != "blocking":
            continue
        said = _statement(item, behavior)
        safe = barrier_text(said, hidden_names(item, ())) if said else WITHHELD_BARRIER
        line = None if safe == WITHHELD_BARRIER else read(safe, FINDING_MAX_CHARS, roots)
        if line is not None:
            out.append(line)
    return out


def _recorded(raw: Any) -> Any:
    try:
        return json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return None


def _card_findings(card: Row, facts: WorkstreamFacts, read: Read) -> list[str]:
    """The findings (else an inconclusive check's disclosed limits) of the run that decided ``card``: its newest, only
    when it recorded the Verdict the Card serves. An earlier run's are history; a limit never explains a rejection."""
    run = (facts.runs.get(str(card.get("id"))) or ({},))[-1]
    bucket = verdict_bucket(card.get("verdict"))
    if bucket not in _FAILING or verdict_bucket(run.get("verdict")) != bucket:
        return []
    behavior = norm_phase(card) == "verify-behavior"
    found = finding_texts(_recorded(run.get("findings")), facts.host_roots, behavior=behavior, read=read)
    if found or behavior or bucket != "inconclusive":
        return found
    return finding_texts(_recorded(run.get("limits")), facts.host_roots, read=read)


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
    names = {str(c.get("id")): _PHASE_LABELS.get(str(norm_phase(c)), "Check") for c in (*failing, *lanes)}
    failures = [_named(names[str(c.get("id"))], c.get("verdict"), c.get("id"), partial(_card_findings, c, facts), roots)
                for c in failing]
    failures += [_named(f"{names[str(c.get('id'))]} ({c.get('panel_vendor') or 'panel lane'})", c.get("verdict"),
                        c.get("id"), partial(_card_findings, c, facts), roots) for c in against]
    review = f"AI review panel {text(panel, roots)}" if panel is not None else " and ".join(sorted(set(names.values())))
    # Every lane passed, yet the panel did not (one vendor).
    return CoveredChecks(review, index, failing, lanes, against, failures or [Failure(f"{review} · Inconclusive", None)])


def reviewer_rows(review: Row, reviewer_ids: Sequence[str]) -> list[Row]:
    """The rows of exactly ``reviewer_ids`` in one decided specialist review, by id."""
    wanted = set(reviewer_ids)
    return sorted((r for r in review.get("reviewers") or () if r.get("id") in wanted), key=lambda r: str(r["id"]))


def reviewer_failures(rows: Sequence[Row], roots: Sequence[str]) -> list[Failure]:
    """Each failing reviewer with its recorded findings, else the reason it gave."""
    def said(row: Row, read: Read) -> list[str]:
        """Its findings; its reason only when none of them can be shown at all, not when a question may not repeat them."""
        found = finding_texts(row.get("findings"), roots)
        return finding_texts(row.get("findings") if found else [row.get("reason")], roots, read=read)

    return [_named(r.get("name") or r["id"], r.get("verdict") or r.get("state"), r.get("card_id"), partial(said, r), roots)
            for r in rows]


def review_line(review: str, round_index: Any) -> str:
    """The review and its round in one line."""
    return review + ("" if round_index is None else f" · Round {round_index}")


def _quoted(finding: str) -> str:
    """A finding in quotation marks it cannot close itself, so no recorded text reads as another failure."""
    return "\u201c" + re.sub("[\u201c\u201d]", '"', finding) + "\u201d"


def summary(review: str, failures: Sequence[Failure]) -> str:
    """The plain-text failures a Countersign of ``review`` covers, numbered, each with its findings; one line, as every
    served label is."""
    out = [f"Covers {len(failures)} failure{'' if len(failures) == 1 else 's'} of {review}:"]
    for n, failure in enumerate(failures, 1):
        shown, more = failure.findings[:FINDINGS_SHOWN], len(failure.findings) - FINDINGS_SHOWN
        said = " ".join(map(_quoted, shown)) + (f" and {more} more." if more > 0 else "")
        out.append(f"({n}) {failure.what}: {said or NO_FINDING_TEXT}")
    return " ".join(out)
