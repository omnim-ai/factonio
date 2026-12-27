"""`GET /v2/work/done-review` and `POST /v2/work/done`: the owner's review of every finished Workstream and its one
confirmation (Thin Shell, mounted by `dashboard/work.py`).

`projections.work_done` owns the entries, their pins and the binding, `orchestrator.reviewed_done` the writes. This shell
refuses a worker before the body or a store is read, keeps the secret reviews are bound with (this process's own: after a
restart the owner reviews again) and lends each target's fresh read to its write transaction.
"""

from __future__ import annotations

import importlib
import os
import secrets
import sqlite3
import time
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError

from . import bootstrap, validation
from .v2_envelope import as_v2_error, v2_error, v2_public, v2_query
from .v2_writes import DocumentedBodyRoute, documents_body, json_body

_PKG = bootstrap.PKG_NAME
_schemas = bootstrap.schemas
_config = importlib.import_module(f"{_PKG}.config.config")
_store_kanban = importlib.import_module(f"{_PKG}.foundation.store_kanban")
_validators = importlib.import_module(f"{_PKG}.foundation.validators")
_orchestrator = importlib.import_module(f"{_PKG}.orchestrator")
_reviewed_done = importlib.import_module(f"{_PKG}.orchestrator.reviewed_done")
_trail = importlib.import_module(f"{_PKG}.trail")
_watermark = importlib.import_module(f"{_PKG}.projections.watermark")
_work = importlib.import_module(f"{_PKG}.projections.work")
_facts = importlib.import_module(f"{_PKG}.projections.work_facts")
_done = importlib.import_module(f"{_PKG}.projections.work_done")
_workstreams = importlib.import_module(f"{_PKG}.projections.workstreams")

OWNER_ONLY = "Marking work Done is owner-only: it cannot be confirmed from a Factonio worker."
_SECRET = secrets.token_bytes(32)

Attention = Callable[[Any, tuple[str, ...]], tuple[dict[str, Any], Any]]


def _refuse_worker() -> None:
    if _config.in_worker_context():
        raise v2_error(403, "forbidden", OWNER_ONLY)


async def _body(request: Request) -> Any:
    return await json_body(request, v2_error, _validators.no_duplicate_keys)


_BODY = Depends(_body)  # read only after `_refuse_worker`, a dependency of the route


def _stores() -> tuple[str, ...]:
    """The profile and the two stores a review is of."""
    paths = (_store_kanban.resolve_kanban_db_path(), _trail.trail_db_path())
    return (os.environ.get("HERMES_HOME", ""), *(os.path.realpath(p) for p in paths), *_watermark.store_identities())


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


def _standing(name: str, attention: Attention, **lent: Any) -> Optional[Any]:
    """Work's own view of one Workstream, read now; ``None`` when it is gone. ``lent``: the open write transaction its pause
    state is read in (`orchestrator.listed_paused`)."""
    views = _workstreams.load_scope(only=name).views
    if not views:
        return None
    detail, refs = attention(views[0], _workstreams.host_roots(_config.list_repos()))
    [entry] = _work.work_index(views, refs["items"], lambda _: detail, validation.scrub_public).workstreams
    return _done.standing(entry, _orchestrator.listed_paused([name], **lent)[name], int(time.time() * 1000))


def router(read_index: Callable[[dict[str, Any]], tuple[Any, dict[str, Any], int]], registry: Callable[[], dict[str, Any]],
           chosen: Callable[[dict[str, str], dict[str, Any]], Optional[Any]], attention: Attention) -> APIRouter:
    """Both routes, over the reads of the Work index that `dashboard/work.py` lends."""
    out = APIRouter(route_class=DocumentedBodyRoute)

    @out.get("/v2/work/done-review", responses={
        200: {"model": _schemas.WorkDoneReviewResponse}, **{code: {"model": _schemas.V2Error} for code in (422, 503)}})
    def v2_work_done_review(request: Request) -> Any:
        """Every Workstream of the Finished group of ``/v2/work/active`` under the same ``repo``, whole and in its order, each
        with its ``pin``; and the ``review`` that confirms exactly these, else the ``disabled_reason``. Reads only."""
        params = v2_query(request, _work.QUERY_PARAMS)
        repos = registry()
        repo = chosen(params, repos)
        entries, disabled = _done.review(*read_index(repos), repo, _config.in_worker_context())
        entries = validation.scrub_public(entries)  # bound as they are served
        review = None if disabled is not None else _done.bind(_SECRET, _stores(), repo.slug if repo else None, entries, secrets.token_hex(8))
        return v2_public(_schemas.WorkDoneReviewResponse,
                         {"entries": entries, "count": len(entries), "review": review, "disabled_reason": disabled})

    @out.post("/v2/work/done", dependencies=[Depends(_refuse_worker)], responses={
        200: {"model": _schemas.WorkDoneResponse}, **{code: {"model": _schemas.V2Error} for code in (403, 409, 422)}})
    @documents_body(_schemas.WorkDoneRequest)
    def v2_work_done(request: Request, payload: Any = _BODY) -> Any:
        """The owner's one confirmation of a served review: every entry is checked again and closed, or not, on its own.
        ``403`` in a worker before the body is read, ``422`` for a malformed body, ``409`` when the review and its entries are
        not exactly what was served; none of these writes. ``200`` has one result per entry, in review order."""
        v2_query(request, ())
        review, entries = _confirmed(payload)
        if not _done.is_bound(_SECRET, _stores(), review, entries):
            raise v2_error(409, "conflict", _done.CONFLICT)

        def differs(entry: dict[str, Any], tconn: sqlite3.Connection, cards: Any) -> Optional[tuple[str, str]]:
            try:
                now = _standing(entry["workstream"], attention, trail_conn=tconn)
            except (_watermark.StoreUnavailableError, ValueError, OSError):
                return "unreadable", _reviewed_done.UNCONFIRMED
            verdict: Optional[tuple[str, str]] = _done.judge(entry, now, _facts.cards_digest(cards))
            return verdict

        def is_closed(name: str) -> bool:
            now = _standing(name, attention)
            return now is not None and now.closed

        checks = _reviewed_done.Checks(differs, is_closed, lambda name: _done.target_key(review, name))
        return v2_public(_schemas.WorkDoneResponse, _reviewed_done.mark_reviewed_done(entries, checks))

    return out
