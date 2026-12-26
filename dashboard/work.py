"""`GET /v2/work/active`: the Work tab's one index of what needs the owner and what is moving, and the ``work_view`` of one
Workstream's detail (Thin Shell).

`projections.work` owns the grouping, counts and words. This shell lends it the global inbox read the plugin already
memoizes, one batched pause read and the clock, and is mounted on the plugin router.
"""

from __future__ import annotations

import importlib
import time
from typing import Any, Callable, NamedTuple, Optional

from fastapi import APIRouter, Request

from . import bootstrap
from .v2_envelope import v2_error, v2_public, v2_query

_schemas = bootstrap.schemas
_work = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.work")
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
        read.views, body["items"], lambda view: reads.attention(view, roots)[0]))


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


def mount(router: APIRouter, reads: Reads) -> None:
    """Declare the route on ``router``."""

    @router.get("/v2/work/active", responses={
        200: {"model": _schemas.WorkActiveResponse}, **{code: {"model": _schemas.V2Error} for code in (422, 503)}})
    def v2_work_active(request: Request) -> Any:
        """Every Workstream outside history once, by what it needs, with its inbox items; ``repo`` (a registered slug)
        filters. ``422`` for any other query, ``503`` when a store is unreadable, never a false empty list."""
        params = v2_query(request, _work.QUERY_PARAMS)
        repos = reads.registry()
        chosen = _filter(params, repos, reads)
        index = _index(reads, reads.roots(repos))
        # Read per request, outside the memo: no view version keys a pause state or the clock.
        paused = _orchestrator.listed_paused([e["workstream"] for e in index.workstreams])
        return v2_public(_schemas.WorkActiveResponse, _work.active_view(index, paused, int(time.time() * 1000), chosen))
