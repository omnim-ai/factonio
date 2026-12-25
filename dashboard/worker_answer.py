"""`POST /v2/inbox/{item_id}/answer`: the owner's answer to a worker's question, or the resume it still owes (Thin Shell).

The caller is refused (``403``) before the body or the item is read, by the worker rule of the Retry decision
(`dashboard.v2_writes`). `projections.worker_answers` decides what may be sent and words every refusal;
`orchestrator.worker_answer` writes. The route is mounted here, on the plugin router.
"""

from __future__ import annotations

import importlib
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, Request

from . import bootstrap, v2_writes, validation

_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_core = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.worker_answers")
_shell = importlib.import_module(f"{bootstrap.PKG_NAME}.orchestrator.worker_answer")
_validators = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.validators")
_schemas = bootstrap.schemas

Error = Callable[[int, str, str], Exception]
STATUS = {"not_found": 404, "conflict": 409, "stale_snapshot": 409, "resume_pending": 409, "answer_saved": 409,
          "store_unavailable": 503}


def serve(inbox: dict[str, Any]) -> dict[str, Any]:
    """``inbox`` with every answer and resume that cannot be sent now disabled, naming why. Read on each request: the
    caller, the host and a pause are no part of the memoized Inbox."""
    names = {i["workstream"] for i in inbox["items"] if _core.is_answerable(i)}
    reasons = {ws: why for ws, why in _shell.unavailable_reasons(names).items() if why is not None}
    if not reasons:
        return inbox
    return {**inbox, "items": [_core.withheld(i, reasons[i["workstream"]]) if i["workstream"] in reasons else i
                               for i in inbox["items"]]}


def answer(item_id: str, payload: Any, load_item: Callable[[str], Optional[dict[str, Any]]], error: Error
           ) -> dict[str, Any]:
    """``{ok: true}`` once the answer is saved and its Card resumed; every other end raises ``error``."""
    pins = _core.pins_of(validation.require_json_object(payload))
    if pins is None:
        raise error(422, "invalid_request", "The body takes exactly the pins of a served answer or resume action, and "
                                            "confirmed: true.")
    item = load_item(item_id)
    try:
        if item is None or not _core.matches(item, pins):
            raise _shell.explain(_core.current_key(item), pins)
        _shell.submit(item["card_id"], item["workstream"], pins)
    except _core.AnswerRefused as exc:
        raise error(STATUS[exc.code], exc.code, exc.message) from None
    return {"ok": True}


def mount(router: APIRouter, load_item: Callable[[str], Optional[dict[str, Any]]], boundary: Any, query: Any,
          error: Error) -> None:
    """Declare the route on ``router`` with the plugin's `/v2` helpers: its item read, its error ``boundary`` and its
    strict ``query`` reader."""

    def refuse_worker() -> None:  # 403 before the body is read
        if _config.in_worker_context():
            raise error(403, "forbidden", _core.OWNER_ONLY)

    async def read_body(request: Request) -> Any:
        return await v2_writes.json_body(request, error, _validators.no_duplicate_keys)

    body = Depends(read_body)

    @router.post("/v2/inbox/{item_id}/answer", dependencies=[Depends(refuse_worker)], responses={
        200: {"model": _schemas.WorkerAnswerResponse},
        **{code: {"model": _schemas.V2Error} for code in (403, 404, 409, 422, 503)}})
    @v2_writes.documents_body(_schemas.WorkerAnswerRequest)
    def v2_inbox_answer(item_id: str, request: Request, payload: Any = body) -> Any:
        """The owner's one answer to a worker's question (one comment on the asking Card, then its resume), or only the
        resume a saved answer still owes. ``200`` only once the Card is resumed (queued, not yet running)."""
        query(request, ())
        with boundary():
            result = answer(item_id, payload, load_item, error)
        return _schemas.WorkerAnswerResponse.model_validate(result).model_dump(mode="json")
