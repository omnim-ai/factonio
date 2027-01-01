"""One public line per ledger event. Only named fields cross the information barrier."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .. import ledger
from ..foundation.vocabulary import is_host_path_value, scrub_host_paths, scrub_public
from ..ledger import checks, closures
from ..ledger.landings import landing_rows
from ..ledger.publications import publication_rows

Row = dict[str, Any]
Histories = Mapping[str, list[ledger.Event]]
SAID = ("intervention_request", "role_drift", "blocker_recheck", "verification_fix")
_LABELS = {
    "request.accepted": "Request accepted", "plan.submitted": "Plan submitted", "plan.adopted": "Plan adopted",
    "attempt.started": "Build started", "attempt.reported": "Build reported", "round.opened": "Review opened",
    "check.reported": "Review reported", "decision.asked": "Asked the owner", "decision.withdrawn": "Question withdrawn",
    "decision.made": "Owner chose", "note.recorded": "Note", "observation.recorded": "Recorded",
    "action.requested": "Requested", "action.settled": "Action finished",
}
_PHASE = {"design_assigned": "design", "design_started": "design", "plan": "define", "attempt": "build", "check": "verify", "round": "verify", "review_cards": "verify",
          "build_card": "build", "specialist_card": "verify", "publish": "publish", "land": "merge", "finish_land": "merge"}


def _words(value: Any) -> str:
    return re.sub(r"[a-fA-F0-9]{40,64}", lambda m: m[0][:8], str(value or "").replace("_", " "))


def _public_evidence(code: str, evidence: Row) -> Row:
    if code == "role_drift" and isinstance(evidence.get("checkouts"), list):
        return dict(evidence, checkouts=[{k: v for k, v in c.items() if k != "checkout_id"}
                                         for c in evidence["checkouts"]])
    return evidence


def _receipt(d: Row, evidence: Row) -> None:
    keys = ("pair_id", "eval_phase", "winner", "winner_label", "scores", "decided_by", "judge_vendor", "verdicts",
            "from_schema_version", "schema_version", "converted_setup_command", "verify_md_updated", "base_commit", "stack",
            "features", "hooks", "routes", "cli_commands", "force", "proof", "doctor_ok", "failed_hooks", "failed_mutations",
            "failed_probes", "evidence_survived")
    evidence.update({k: d[k] for k in keys if k in d})
    if d["kind"] == "bootstrap_verify" and d.get("result") in ("written", "overwritten"):
        evidence["files"] = [".factonio/verify.md", ".factonio/harness.json"]


def _review(d: Row, evidence: Row) -> None:
    evidence.update({k: d[k] for k in ("pr_number", "rigor", "verify_code_task_id", "verify_behavior_task_id",
                                        "panel_id", "vendors", "round_id") if k in d})
    evidence["head_sha"] = d["head"]
    if d.get("panel_lanes"):
        evidence["panel_lanes"] = [{k: lane[k] for k in ("vendor", "verify_code_task_id", "verify_behavior_task_id") if k in lane}
                                   for lane in d["panel_lanes"]]


def _description(event: ledger.Event, parent: ledger.Event | None, evidence: Row, label: str, why: str, result: Any) -> tuple[str, str, Any]:
    kind, d = event.type, event.data
    if kind == "decision.asked":
        label = d["question"]
    elif kind == "decision.made":
        options = parent.data.get("options", []) if parent and parent.type == "decision.asked" else []
        answer = next((o["label"] for o in options if o["id"] == d["option"]), _words(d["option"]))
        if d["kind"] == "worker_question":
            result = "recorded"
        label += ": " + answer
        evidence.update(answer=answer, option=d["option"], note=why)
        evidence["question"] = event.cause
        why = parent.data.get("question", why) if parent else why
        label += ": " + _words(d["field"]) if d.get("field") else ""
    elif kind == "action.settled":
        label = _words(parent.data.get("kind")).capitalize() if parent else label
        result = d["outcome"]
    elif kind in ("observation.recorded", "action.requested"):
        label += ": " + _words(d["kind"])
    elif kind == "check.reported":
        result = d["verdict"]
        label = f"{_words(d['lane']).title()} Check: {result}"
        evidence.update({k: d[k] for k in ("model", "vendor", "verdict") if k in d})
    elif kind == "attempt.started":
        label += f" (attempt {d['number']})"
        if isinstance(d.get("repro_linked"), bool):
            evidence["repro_linked"] = d["repro_linked"]
    elif kind == "attempt.reported":
        result = "reported" if d["head"] else "no revision"
    return label, why, result


def _intake(d: Row, evidence: Row) -> tuple[str, str, str]:
    if d["kind"] == "issue_intake_triage":
        evidence.update({k: d[k] for k in ("issue_numbers", "counts", "stop_the_line", "actionable", "verify_existing_fix",
                                          "issues_truncated", "pr_dedup_truncated")})
        result = "stop_the_line" if d["stop_the_line"] else "actionable" if d["actionable"] else "no_action"
        why = (f"Triaged {len(d['issue_numbers'])} issues: {len(d['stop_the_line'])} stop-the-line, "
               f"{len(d['actionable'])} actionable.")
        return "Issue triaged", result, why
    evidence.update({k: d[k] for k in ("issue_number", "pr_number", "base_sha", "head_sha", "base_sha_source", "verdict")})
    for side in ("before", "after"):
        evidence[side] = {k: d[side][k] for k in ("independent_runs", "reproduced_count", "not_reproduced_count")}
    why = (f"PR #{d['pr_number']}: {_words(d['verdict'])}. The issue appeared in "
           f"{d['before']['reproduced_count']} of {d['before']['independent_runs']} runs before the change and "
           f"{d['after']['reproduced_count']} of {d['after']['independent_runs']} after it.")
    return "Issue fix verified", d["verdict"], why


def _line(event: ledger.Event, context: Row, parent: ledger.Event | None) -> Row:
    d, kind, label = event.data, event.type, _LABELS[event.type]
    result = d.get("result")
    why = d.get("why") or d.get("reason") or d.get("note") or ""
    code = kind
    evidence = {k: v for k, v in context.items() if k in ("unit", "change_id", "branch", "lane", "round_id") and v is not None}
    phase = d.get("phase") or context.get("phase")
    if kind == "note.recorded" or kind == "observation.recorded" and d.get("kind") in (*SAID, "transition"):
        code = d.get("code", kind)
        evidence = _public_evidence(code, d.get("evidence", {}))
        why = d["text"]
        label = "Note" if code == "note" else _words(code.replace(".", " ")).capitalize()
    elif kind == "request.accepted":
        why = d["title"]
        evidence.update(title=why, request=d["request"], mode=d["mode"])
        if d.get("escaped_from"):
            evidence["escaped_from"] = d["escaped_from"]
    elif kind == "round.opened":
        _review(d, evidence)
    elif kind == "observation.recorded" and d.get("kind") in ("issue_intake_triage", "issue_intake_verify_fix"):
        code, phase = d["kind"], "intake"
        label, result, why = _intake(d, evidence)
    elif kind == "observation.recorded" and d.get("kind") in ("harness_migrate", "bootstrap_verify", "skill_eval"):
        code = d["kind"]
        phase = "eval" if code == "skill_eval" else "harness"
        label = _words(code).capitalize()
        _receipt(d, evidence)
        if code == "skill_eval":
            result = "no_winner" if d["winner"] == "none" else "decided"
        elif code == "harness_migrate":
            why = f"Migrated harness from schema_version {d['from_schema_version']} to {d['schema_version']}."
    else:
        label, why, result = _description(event, parent, evidence, label, why, result)
    return {"decision": code, "phase": phase, "card_id": context.get("card_id"), "repo_slug": context.get("repo"),
            "why": why, "label": label, "evidence": evidence, "result": result if isinstance(result, str) else None}


def _reported(line: Row, opened: ledger.Event, latest_build: dict[Any, int]) -> None:
    if latest_build.get(opened.data.get("unit"), 0) > opened.seq:
        line["evidence"]["late"] = True
        line["label"] += " (late)"


def stream_rows(events: list[ledger.Event]) -> list[Row]:
    """Follow causes and board delivery receipts, never infer a Unit from the Card title."""
    by_id = {e.id: e for e in events}
    receipts = {r["id"]: r for r in [*checks.summaries(events), *landing_rows([events]),
                                    *publication_rows([events]), *closures.closure_rows([events])]}
    from .reserved_rows import delivered
    # A reserved start is no step of its own: the next event of its chain says whether the Workstream started.
    reserved = {e.id for e in events if e.type == "observation.recorded" and e.data.get("kind") == "define_start"}
    return [r for r in _lines(events, by_id, receipts, delivered(events, by_id)) if r["id"] not in reserved]


def _lines(events: list[ledger.Event], by_id: dict[str, ledger.Event], receipts: dict[str, Row], cards: dict[str, str]) -> list[Row]:
    contexts: dict[str, Row] = {}
    rows: dict[str, Row] = {}
    repo = None
    latest_build: dict[Any, int] = {}
    for e in events:
        d = e.data
        if e.type == "attempt.started":
            latest_build[d["unit"]] = e.seq
        if e.type == "request.accepted":
            repo = d["repo"]
        parent = by_id.get(e.cause or "")
        facts = d.get("facts") or d.get("target") or d.get("receipt") or {}
        values = {**(facts if isinstance(facts, dict) else {}), **d}
        # A correction links two statements, not two steps of the same Card.
        context = {} if d.get("correction") else dict(contexts.get(e.cause or "", {}))
        context["repo"] = d.get("slug") or repo or d.get("repo") or context.get("repo") or (e.stream[5:] if e.stream.startswith("repo:") else None)
        if e.type == "note.recorded" or d.get("kind") in ("issue_intake_triage", "issue_intake_verify_fix"):
            context["repo"] = d.get("repo") or repo
        context["card_id"] = cards.get(e.id) or values.get("card_id") or d.get("parent") or d.get("card") or context.get("card_id")
        context["phase"] = _PHASE.get(str(d.get("kind"))) or _PHASE.get(e.type.partition(".")[0]) or context.get("phase")
        if e.type == "request.accepted":
            context["phase"] = "build" if d.get("skip_define") else "define"
        context.update({k: values[k] for k in ("unit", "change_id", "branch", "lane", "round_id") if k in values})
        if values.get("pr_number"):
            context["change_id"] = values["pr_number"]
        contexts[e.id] = context
        line = _line(e, context, parent)
        if e.type == "check.reported" and parent and parent.type == "round.opened":
            _reported(line, parent, latest_build)
        if receipt := receipts.get(e.id):
            line.update(receipt)
            # Closing a Change need not include a reason. Keep the action label in that case.
            line["label"] = receipt.get("why") or line["label"]
        sup = e.cause if d.get("correction") and e.type in ("note.recorded", "observation.recorded") else None
        if sup and sup in rows:
            rows[sup]["superseded_by"].append(e.id)
            rows[sup]["is_superseded"] = True
        rows[e.id] = dict(line, type=e.type, id=e.id, ts=e.at, seq=e.seq, actor=e.actor,
                          workstream=None if e.stream == "factory" or e.stream.startswith("repo:") else e.stream,
                          supersedes_id=sup, superseded_by=[], is_superseded=False)
    return list(rows.values())


def history_rows(histories: Histories) -> list[Row]:
    try:
        rows = [r for events in histories.values() for r in stream_rows(events)]
    except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ledger.LedgerUnavailable("An event record is damaged.") from exc
    for row in rows:
        if is_host_path_value(row.get("repo_slug")):
            row["repo_slug"] = "[path]"
    public = []
    for row in sorted(rows, key=lambda r: -r["seq"]):
        # Redaction may remove a whole field. Keep the row shape without restoring withheld text.
        clean = scrub_host_paths(row)
        public.append(scrub_public({k: clean.get(k) for k in row}))
    return public
