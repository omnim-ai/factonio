"""`GET /v2/insights` and `GET /v2/insights/detail` wire schemas (part of `dashboard/schemas.py`).

Stdlib + Pydantic only, like `dashboard/schemas.py`, which loads this file by path and re-exports every model in its
``__all__`` (the single source of `src/desktop/types/api.generated.ts`). `_Wire` repeats the `schemas._Wire` config;
`tests/test_insights_performance_detail.py` pins that they agree.
"""

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, model_validator

__all__ = [
    "InsightsPassTally", "InsightsEscapes", "InsightsRetries", "InsightsBucket", "InsightsTile", "InsightsPhaseDuration",
    "InsightsResponse", "InsightsPerformancePoint", "InsightsPerformanceSeries", "InsightsPerformance",
    "InsightsPerformanceResponse", "InsightsDetailGroup", "InsightsDetailContributor", "InsightsDetailResponse",
    "InsightsCallDistribution", "InsightsHookTiming", "InsightsContributorResponse",
]

_WIRE = ConfigDict(extra="forbid", strict=True)
_FINITE_WIRE = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class _Wire(BaseModel):
    """Base of every wire model: unknown keys are rejected and nothing is coerced."""

    model_config = _WIRE


class InsightsPassTally(_Wire):
    """``pass`` of ``total`` verdicts in one bucket; `pass` is a keyword, so fields use `__annotations__` (no alias)."""

    __annotations__ = {"pass": int, "total": int}


class InsightsEscapes(_Wire):
    escaped: int
    verified: int


class InsightsRetries(_Wire):
    retries: int
    units: int


class InsightsBucket(_Wire):
    start_ms: int
    end_ms: int
    code_check: InsightsPassTally
    behavior_check: InsightsPassTally
    escapes: InsightsEscapes
    retries: InsightsRetries
    workstreams_started: int


class InsightsTile(_Wire):
    """A KPI folded from the bucket series: ``value = numerator / denominator`` (null when it is 0)."""

    model_config = _FINITE_WIRE

    key: str  # open enum: code_check_pass_rate | behavior_check_pass_rate | escape_rate | avg_retries | workstreams_count
    label: str
    value: Optional[float]
    previous: Optional[float]
    delta: Optional[float]
    numerator: int
    denominator: int


class InsightsPhaseDuration(_Wire):
    model_config = _FINITE_WIRE

    phase: str
    label: str
    median_seconds: Optional[float]
    p90_seconds: Optional[float]
    count: int


class InsightsResponse(_Wire):
    """`GET /v2/insights`: contiguous equal-width buckets (oldest first), tiles folded from them, phase durations."""

    range: Literal["24h", "7d", "30d", "all"]
    repo: Optional[str]
    buckets: list[InsightsBucket]
    tiles: list[InsightsTile]
    phase_durations: list[InsightsPhaseDuration]
    generated_ms: int

    @model_validator(mode="after")
    def _contiguous(self) -> "InsightsResponse":
        spans = [(b.start_ms, b.end_ms) for b in self.buckets]
        widths = {end - start for start, end in spans}
        if not spans or len(widths) != 1 or min(widths) <= 0:
            raise ValueError("buckets must be non-empty and of one positive width")
        if any(b[0] != a[1] for a, b in zip(spans, spans[1:], strict=False)):
            raise ValueError("buckets must be contiguous, oldest first")
        return self


PerformanceState = Literal["ok", "partial", "empty", "unavailable"]


class _PerformanceStats(_Wire):
    model_config = _FINITE_WIRE

    count: int
    median: Optional[float]
    p90: Optional[float]

    @model_validator(mode="after")
    def _null_exactly_when_empty(self) -> "_PerformanceStats":
        if self.count < 0 or any((v is None) != (self.count == 0) for v in (self.median, self.p90)):
            raise ValueError("statistics must be null exactly when count is 0")
        return self


class InsightsPerformancePoint(_PerformanceStats):
    start_ms: int
    end_ms: int
    state: PerformanceState


class InsightsPerformanceSeries(_PerformanceStats):
    metric: str  # open enum: `projections.performance.METRICS` ids
    unit: Literal["seconds", "tokens", "calls"]
    state: PerformanceState
    previous_median: Optional[float]
    change_pct: Optional[float]
    points: list[InsightsPerformancePoint]


class InsightsPerformance(_Wire):
    """Opaque ``snapshot``, selected worker ``phase`` / ``route`` (null = all), their choices; no Cards or calls."""

    snapshot: str
    phase: Optional[str]
    route: Optional[str]
    phases: list[str]
    routes: list[str]
    series: list[InsightsPerformanceSeries]


class InsightsPerformanceResponse(InsightsResponse):
    """`GET /v2/insights?performance=1`: the legacy payload plus ``performance`` over the same buckets."""

    performance: InsightsPerformance

    @model_validator(mode="after")
    def _aligned(self) -> "InsightsPerformanceResponse":
        spans = [(b.start_ms, b.end_ms) for b in self.buckets]
        if any([(p.start_ms, p.end_ms) for p in s.points] != spans for s in self.performance.series):
            raise ValueError("performance points must share the quality bucket bounds")
        return self


# --- /v2 insights/detail ----------------------------------------------------------------------------------------

DETAIL_PAGE_SIZE = 20


class InsightsDetailGroup(_PerformanceStats):
    """One breakdown row: worker ``phase`` / ``route_model`` (``kind`` and ``optional`` null) or one ``hook``."""

    by: Literal["phase", "route_model", "hook"]
    label: str
    kind: Optional[str]
    optional: Optional[bool]


class InsightsDetailContributor(_Wire):
    """One contributing Card attempt or receipt; ``card_id`` only when exactly evidenced, worker labels or null."""

    model_config = _FINITE_WIRE

    key: str
    card_id: Optional[str]
    ended_ms: int
    value: float
    phase: Optional[str]
    route: Optional[str]
    model: Optional[str]


class InsightsDetailResponse(_PerformanceStats):
    """`GET /v2/insights/detail`: one bucket's statistics, breakdowns and a page of contributors (value descending)."""

    snapshot: str
    metric: str
    start_ms: int
    end_ms: int
    groups: list[InsightsDetailGroup]
    contributors: list[InsightsDetailContributor]
    next_cursor: Optional[str]

    @model_validator(mode="after")
    def _page(self) -> "InsightsDetailResponse":
        if self.end_ms <= self.start_ms or len(self.contributors) > min(self.count, DETAIL_PAGE_SIZE):
            raise ValueError("a detail page holds at most 20 of count contributors inside a positive bucket")
        values = [c.value for c in self.contributors]
        if values != sorted(values, reverse=True):
            raise ValueError("contributors are ordered by value, highest first")
        return self


class InsightsCallDistribution(_PerformanceStats):
    metric: Literal["call_seconds", "output_tokens"]
    max: Optional[float]

    @model_validator(mode="after")
    def _max(self) -> "InsightsCallDistribution":
        if (self.max is None) != (self.count == 0):
            raise ValueError("max must be null exactly when count is 0")
        return self


class InsightsHookTiming(_Wire):
    model_config = _FINITE_WIRE

    name: str
    kind: str
    optional: bool
    seconds: Optional[float]


class InsightsContributorResponse(_Wire):
    """`GET /v2/insights/detail?key=`: one contributor's statistics, call distributions, throughput and hooks."""

    model_config = _FINITE_WIRE

    snapshot: str
    metric: str
    start_ms: int
    contributor: InsightsDetailContributor
    statistics: dict[str, Optional[float]]
    call_state: Optional[Literal["ok", "partial", "empty", "expired", "unavailable"]]
    distributions: list[InsightsCallDistribution]
    tokens_per_second: Optional[float]
    hooks: list[InsightsHookTiming]
