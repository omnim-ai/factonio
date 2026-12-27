"""`GET /v2/work/active`: the Work tab's one index of what needs the owner and what is moving; `GET /v2/work/all`: the whole
history, searched and paged; and the ``work_view`` of one Workstream's detail (Thin Shell).

`projections.work` and `projections.work_all` own the grouping, counts and words. This shell lends it the global inbox read the plugin already
memoizes, one batched pause read and the clock per request, and is mounted on the plugin router.
"""

from __future__ import annotations

import importlib
import time
from typing import Any, Callable, NamedTuple, Optional

from fastapi import APIRouter, Request

from . import bootstrap, validation, work_done
from .v2_envelope import v2_error, v2_public, v2_query

_schemas = bootstrap.schemas
_work = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.work")
_work_all = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.work_all")
_memo = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.memo")
_orchestrator = importlib.import_module(f"{bootstrap.PKG_NAME}.orchestrator")


class Reads(NamedTuple):
    """The plugin's own `/v2` reads; the first two raise the ``503`` when their store is unavailable."""

    inbox: Callable[[], tuple[Any, dict[str, Any]]]  # the global ``(scope read, inbox body)``
    registry: Callable[[], dict[str, Any]]
    full_name: Callable[[str, dict[str, Any]], str]  # of a registered slug, else ``ValueError``
    roots: Callable[[dict[str, Any]], tuple[str, ...]]
    attention: Callable[[Any, tuple[str, ...]], tuple[dict[str, Any], Any]]  # ``(detail, refs)`` of one view


def _index(reads: Reads, roots: tuple[str, ...]) -> Any:
    """`work.work_index`, built once per distinct set of views and inbox items."""
    read, body = reads.inbox()
    return _memo.get_or_compute(("v2_work_index", roots), (read.versions, body["version"]), lambda: _work.work_index(
        read.views, body["items"], lambda view: reads.attention(view, roots)[0], validation.scrub_public))


def with_work_view(detail: dict[str, Any], view: Any, refs: dict[str, Any], paused: Optional[bool], now_ms: int) -> dict[str, Any]:
    """``detail`` (of ``view``, with its inbox ``refs``) with its ``work_view``; no read of its own."""
    return {**detail, "work_view": _work.work_view(detail, view[1], refs["items"], paused, now_ms)}


def _filter(params: dict[str, str], repos: dict[str, Any], reads: Reads) -> Optional[Any]:
    if "repo" not in params:
        return None
    try:
        return _work.RepoFilter(params["repo"], reads.full_name(params["repo"], repos))
    except ValueError as exc:
        raise v2_error(422, "invalid_request", str(exc)) from None


def _parsed(params: dict[str, str], chosen: Optional[Any]) -> Any:
    try:
        return _work_all.parse_query(params, chosen)
    except ValueError as exc:
        raise v2_error(422, "invalid_request", str(exc)) from None


def mount(router: APIRouter, reads: Reads) -> None:
    """Declare the routes on ``router``."""

    def read_index(repos: dict[str, Any]) -> tuple[Any, dict[str, Any], int]:
        """``(index, pause states, now)``. Read per request, outside the memo: no view version keys a pause state or the clock."""
        index = _index(reads, reads.roots(repos))
        return index, _orchestrator.listed_paused([e["workstream"] for e in index.workstreams]), int(time.time() * 1000)

    @router.get("/v2/work/active", responses={
        200: {"model": _schemas.WorkActiveResponse}, **{code: {"model": _schemas.V2Error} for code in (422, 503)}})
    def v2_work_active(request: Request) -> Any:
        """Every Workstream outside history once, by what it needs, with its inbox items; ``repo`` (a registered slug)
        filters. ``422`` for any other query, ``503`` when a store is unreadable, never a false empty list."""
        params = v2_query(request, _work.QUERY_PARAMS)
        repos = reads.registry()
        chosen = _filter(params, repos, reads)
        return v2_public(_schemas.WorkActiveResponse, _work.active_view(*read_index(repos), chosen))

    @router.get("/v2/work/all", responses={
        200: {"model": _schemas.WorkAllResponse}, **{code: {"model": _schemas.V2Error} for code in (409, 422, 503)}})
    def v2_work_all(request: Request) -> Any:
        """One page of every Workstream, Done ones included, by the Monday week it was created in ``tz`` (an IANA zone, else
        UTC), newest first: ``repo`` (a registered slug), ``status`` (5-state) and ``q`` (1..200 characters: title, slug, Unit
        title or Change number) filter it, ``limit`` 1..200, ``before=<next_cursor>``. Counts cover the whole result. ``409
        stale_snapshot`` when it changed since ``before`` was served, ``422`` for any other bad query, ``503`` when a store is
        unreadable, never a false empty list."""
        params = v2_query(request, _work_all.QUERY_PARAMS)
        repos = reads.registry()
        query = _parsed(params, _filter(params, repos, reads))
        try:
            index, paused, now_ms = read_index(repos)
            body = _work_all.all_view(index.workstreams, lambda entry: _work.history_row(entry, paused, now_ms), query)
            return v2_public(_schemas.WorkAllResponse, body)
        except _work_all.StaleSnapshot as exc:
            raise v2_error(409, "stale_snapshot", str(exc)) from None

    router.include_router(work_done.router(read_index, reads.registry, lambda params, repos: _filter(params, repos, reads), reads.attention))
