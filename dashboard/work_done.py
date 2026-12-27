"""`POST /v2/work/done`: the owner's one confirmation of a review `GET /v2/work/done-review` served (Thin Shell).

`projections.work_done` decides whether a target is as reviewed, `orchestrator.workstream_done` closes it. This shell refuses
a worker before the body or a store is read and lends each target's fresh read to its write transaction.
"""

from __future__ import annotations

import importlib
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError

from . import bootstrap, validation
from .v2_envelope import as_v2_error, v2_error, v2_public, v2_query

_schemas = bootstrap.schemas
_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_done = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.work_done")
_pins = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.pins")

OWNER_ONLY = "Marking work Done is owner-only: it cannot be confirmed from a Factonio worker."


def _refuse_worker() -> None:
    if _config.in_worker_context():
        raise v2_error(403, "forbidden", OWNER_ONLY)


def _confirmed(payload: Any) -> tuple[str, list[dict[str, Any]]]:
    """``(review, entries)`` of a strictly validated body; ``422`` on anything else, naming fields but never values."""
    model = _schemas.WorkDoneRequest
    with as_v2_error():
        body = validation.require_json_object(payload)
        try:
            model.model_validate(body)
        except ValidationError as exc:
            known = dict.fromkeys(str(e["loc"][0]) for e in exc.errors() if e["loc"] and e["loc"][0] in model.model_fields)
            fields = f" Check: {', '.join(known)}." if known else ""
            raise validation.unprocessable(f"The body takes exactly the served review, its entries and confirmed: true.{fields}") from None
        validation.require_confirmed(body)  # the wire model's ``Literal[True]`` also equals the number 1
    return body["review"], body["entries"]


def mount(router: APIRouter, reviewed: Any, mark: Callable[..., dict[str, Any]], json_body: Callable[..., Any],
          documents_body: Callable[[Any], Any]) -> None:
    """Declare the route on ``router``. ``reviewed``: `work.Reviewed`; ``mark``: `control_actions.mark_reviewed_done`;
    ``json_body``: the dependency that reads the body, which runs after `_refuse_worker`, a dependency of the route."""
    body = Depends(json_body)

    @router.post("/v2/work/done", dependencies=[Depends(_refuse_worker)], responses={
        200: {"model": _schemas.WorkDoneResponse}, **{code: {"model": _schemas.V2Error} for code in (403, 409, 422)}})
    @documents_body(_schemas.WorkDoneRequest)
    def v2_work_done(request: Request, payload: Any = body) -> Any:
        """The owner's one confirmation of a served review: every entry is checked again and closed, or not, on its own.
        ``403`` in a worker before the body is read, ``422`` for a malformed body, ``409`` when the review and its entries are
        not exactly what was served; none of these writes. ``200`` has one result per entry, in review order."""
        v2_query(request, ())
        review, entries = _confirmed(payload)
        if not reviewed.is_served(review, entries):
            raise v2_error(409, "conflict", _done.CONFLICT)

        def differs(entry: dict[str, Any], tconn: Any, cards: Any) -> Optional[tuple[str, str]]:
            verdict: Optional[tuple[str, str]] = _done.judge(entry, reviewed.standing(entry["workstream"], trail_conn=tconn), _pins.cards_digest(cards))
            return verdict

        def kept_open(name: str) -> Optional[tuple[str, str]]:
            verdict: Optional[tuple[str, str]] = _done.judge_repeat(reviewed.standing(name))
            return verdict

        return v2_public(_schemas.WorkDoneResponse, mark(entries, differs, kept_open, lambda name: _done.target_key(review, name)))
