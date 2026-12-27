"""The Inbox's ``sidebar``: one question per decision over the ordered needs-you items of a scope (pure, zero I/O).

Every pending item is in exactly one question, as its ``item_id`` or as its ``review_item_id``; no item, action or total
changes. Only a Retry choice and the built-in review it was assessed on share a question, and only when `proven_pair`
shows they are the same Repository, Change, full revision, Build and deciding runs. Anything else, required specialists
included, stays its own question. A question is copy and a grouping, never a permission.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Optional

from ..verification.findings_ledger import BUILT_IN_LANES
from ..verification.panel import verdict_bucket
from .served import MISSING, QUESTION_LINE_MAX, REVIEWABLE, STALE, UNKNOWN, first_of, plain_line, plain_name

Item = Mapping[str, Any]
Fact = Mapping[str, Any]
Lines = dict[str, str]
View = tuple[Mapping[str, Any], Mapping[str, Any]]  # `workstreams.project_view`
NO_DETAIL = "The recorded reviews give no readable detail of what still fails."
NOT_SAID = "The assessment gives no readable detail of what is still open."
NO_RESULT = "A review of this round recorded no result."
_NO_TEXT = "The request has no text that can be shown here. Open it for the full record."
_UNPROVEN = {MISSING: "A design step ended without material you can review.",
             STALE: "The design material is not what was handed over for review."}
_UNCHECKED: Fact = {"state": UNKNOWN, "why": "The files of this design were not checked.", "run_id": None, "notes": None, "previews": [],
                    "revision": None}
_REVIEWS = {"review_rejection": "review", "specialist_rejection": "required specialist review"}
_GATES: Mapping[str, tuple[str, str, str]] = {  # kind -> (question, happened, why_now)
    "publish_change": ("Publish this verified branch?", "The branch passed verification.",
                       "It stays on this machine until you publish it."),
    "land_change": ("Land this change?", "The change is ready and its Merge Gate is green.", "It lands only when you say so."),
    "approve_harness": ("Approve this Repository\u2019s Harness?", "The current Harness is not approved.",
                        "Its automated checks do not run until you approve it."),
    "plan_decision": ("Start work on this plan?", "The plan is finished.",
                      "New Design or Build work does not start until you decide."),
    "merge_only_limit": ("Allow one more merge-only Build?", "This change used every merge-only Build it is allowed.",
                         "It gets no further merge-only Build until you decide."),
}
_ASKED = {"decision": ("What should the worker do?", "A worker stopped to ask for a decision.",
                       "Its work is paused until you answer."),
          "blocker": ("Can you clear what blocks this work?", "A worker stopped because something blocks it.",
                      "Its work is paused until that is resolved.")}
_MESSAGE = ("What should happen with this work?", "A worker stopped and left a message.", "Its work is paused until someone replies.")


def proven_pair(scope: Optional[Fact], rejection: Optional[Fact]) -> bool:
    """Is the review ``rejection`` (`rejection_dismissal.resolve`) exactly the one the assessment behind ``scope``
    (`retry_options.Review`) judged? Its failing Cards and lanes, by the run that decided each, must be all the built-in
    results that did not pass, in the round of the assessed Build. A check without a result leaves only a rejection
    proven. Anything missing is no proof."""
    if not scope or not rejection or not scope["read"] or not (scope["complete"] or scope["result"] == "reject"):
        return False
    target, unit = rejection["target"], scope["unit"]
    if (target["repo"], type(target["change_id"]), target["change_id"], target["unit_stamps"]) != (
            scope["repo"], type(scope["change_id"]), scope["change_id"], [] if unit is None else [unit]) \
            or target["head_sha"] != scope["head_sha"] or rejection["build_ids"] != [scope["build_card_id"]]:
        return False
    def results(rows: Sequence[Fact]) -> set[tuple[str, str]]:
        return {(str(r["card_id"]), str(r["run_id"])) for r in rows}

    judged = [r for r in scope["reviews"] if r["lane"] in BUILT_IN_LANES]  # a specialist's ruling is its own question
    shown = [*target["round"]["cards"], *target["round"]["lanes"]]
    failing = [*target["round"]["cards"], *(r for r in target["round"]["lanes"] if verdict_bucket(r["verdict"]) != "pass")]
    return bool(shown) and results(shown) <= results(judged) \
        and results(failing) == results([r for r in judged if verdict_bucket(r["verdict"]) != "pass"])


# --- what each question says ---------------------------------------------------------------------------------------


def _said(*values: Any) -> Optional[str]:
    return next((line for value in values if (line := plain_line(value, QUESTION_LINE_MAX, ())) is not None), None)


def _still_fails(rejection: Optional[Fact]) -> str:
    """The recorded findings of ``rejection`` that read as a plain problem, or that there is none."""
    return first_of([] if rejection is None else rejection["symptoms"]) or NO_DETAIL


def _review_lines(item: Item, rejection: Optional[Fact]) -> Lines:
    name = _REVIEWS[item["kind"]]
    unclear = str(item["reason"]).partition(":")[0].endswith(" inconclusive")  # the overall result; lanes and names follow
    index = None if rejection is None else rejection["round_index"]
    where = "" if index is None else f" in round {index}"
    return {"question": f"Accept this {'inconclusive' if unclear else 'failed'} {name}?",
            "happened": f"The {name} {'was inconclusive' if unclear else 'rejected the change'}{where}.",
            "remaining": _still_fails(rejection),
            "why_now": "The change cannot land on this result unless you accept it."}


def _design_lines(item: Item, detail: Optional[Fact], review: Fact) -> Lines:
    title = plain_name(item["title"], QUESTION_LINE_MAX) or "the design"
    planned = None if detail is None or detail["units"] else detail["planned_units"]
    waits = "Build" if not planned else f"Build of the {planned} planned Units" if planned > 1 else "Build of the planned Unit"
    if review["state"] != REVIEWABLE:
        return {"question": "What should happen with this design?",
                "happened": _UNPROVEN.get(review["state"], "Whether this design can be reviewed is not known."),
                "remaining": f"{review['why']} Design: {title}",
                "why_now": f"{waits} waits for your decision, and nothing here proves what you would approve."}
    return {"question": "Is this design ready to build?", "happened": "A design is ready for your review.",
            "remaining": f"To review: {title}",
            "why_now": f"{waits} waits until you approve the design or request a revision."}


def _reply_lines(item: Item) -> Lines:
    brief = item["intervention"]
    question, happened, why_now = _ASKED.get(brief["type"], _MESSAGE)
    return {"question": _said(brief["headline"]) or question, "happened": happened,
            "remaining": _said(brief["why"], item["context"]) or _NO_TEXT, "why_now": why_now}


def _gate_lines(item: Item) -> Lines:
    question, happened, why_now = _GATES[item["kind"]]
    if item["kind"] == "plan_decision" and "on hold" in str(item["reason"]):
        happened = "The plan is finished and you put it on hold."
    pins = item["actions"][0]["pins"] if item["actions"] else {}
    title, branch = plain_name(item["title"], QUESTION_LINE_MAX) or _NO_TEXT, plain_name(pins.get("branch"), QUESTION_LINE_MAX)
    if item["kind"] == "publish_change" and branch is not None:
        title = f"Branch {branch} of {pins['repo']}"
    elif item["kind"] == "land_change" and pins.get("change_id") is not None:
        title = f"Change #{pins['change_id']}: {title}"
    return {"question": question, "happened": happened, "why_now": why_now, "remaining": title}


def _still_open(item: Item, detail: Optional[Fact], scope: Optional[Fact], held: Fact, paired: bool) -> str:
    """What is left for a Retry choice whose assessment says nothing that can be shown: the findings of the paired review
    or of the required specialists that alone stand against it, a check without a result, or what fails on the current
    Merge Gate of the assessed revision."""
    if paired:
        return _still_fails(held.get("review_rejection"))
    if scope is None:
        return NOT_SAID
    special = held.get("specialist_rejection")
    if scope["specialist"] and special is not None and special["target"]["head_sha"] == scope["head_sha"]:
        return _still_fails(special)
    if not scope["complete"]:
        return NO_RESULT
    gate = next((u["merge_gate"] for u in (detail or {}).get("units", ()) if u["key"] == item["unit_key"]), None)
    current = scope["result"] == "pass" and gate is not None and not gate["stale"] and gate["head_sha"] == scope["head_sha"]
    failing = [c["label"] for c in gate["cells"] if c["state"] == "bad"] if current and gate is not None else []
    return f"Not passing on the Merge Gate: {', '.join(failing)}." if failing else NOT_SAID


def _lines(item: Item, detail: Optional[Fact], retry: Optional[Fact], held: Fact, paired: bool, design: Optional[Fact]) -> Lines:
    kind = item["kind"]
    if kind == "retry_limit_decision" and retry is not None:
        return {**retry["lines"], "remaining": retry["lines"]["remaining"] or _still_open(item, detail, retry["scope"], held, paired)}
    if kind in _REVIEWS:
        return _review_lines(item, held.get(kind))
    if design is not None:
        return _design_lines(item, detail, design)
    return _gate_lines(item) if kind in _GATES else _reply_lines(item)


# --- the index -----------------------------------------------------------------------------------------------------


def index(items: Sequence[Item], views: Sequence[View], designs: Mapping[str, Fact]) -> dict[str, Any]:
    """The ``sidebar`` of ``items`` (one scope's, already ordered) served from ``views``. ``designs`` is their
    `design_review.at`: a Design it does not name was not checked. ``outside_count`` is the caller's: only a session
    scope has one."""
    pending = [i for i in items if i["lane"] == "needs_you"]
    seen = {d["workstream"]: (d, f) for d, f in views}

    def fact(item: Item, name: str) -> Any:
        return (seen.get(item["workstream"], ({}, {}))[1].get(name) or {}).get(item["unit_key"])

    reviews: dict[tuple[Any, Any], list[Item]] = {}
    for item in pending:
        if item["kind"] == "review_rejection":
            reviews.setdefault((item["workstream"], item["unit_key"]), []).append(item)
    partner = dict[str, Item]()
    for item in pending:
        mine = reviews.get((item["workstream"], item["unit_key"]), [])
        if item["kind"] == "retry_limit_decision" and len(mine) == 1 and proven_pair(
                (fact(item, "retry") or {}).get("scope"), (fact(item, "rejections") or {}).get("review_rejection")):
            partner[item["id"]] = mine[0]
    joined = {i["id"] for i in partner.values()}
    questions = []
    for item in pending:
        if item["id"] in joined:
            continue
        retry, held = fact(item, "retry"), fact(item, "rejections") or {}
        other = partner.get(item["id"])
        design = designs.get(str(item["card_id"]), _UNCHECKED) if item["kind"] == "approve_design" else None
        questions.append({"item_id": item["id"], "review_item_id": None if other is None else other["id"],
                          **_lines(item, seen.get(item["workstream"], (None, None))[0], retry, held, other is not None, design),
                          "review_key": retry.get("review_key") if item["kind"] == "retry_limit_decision" and retry else None,
                          "design_review": None if design is None else {k: design[k] for k in ("state", "run_id", "notes", "previews", "revision")}})
    return {"count": len(questions), "outside_count": None, "questions": questions}
