# Factonio cold sidebar journey contracts (inactive proposal)

[`factonio-cold-sidebar.json`](factonio-cold-sidebar.json) is a `journey_perf` hook object the Factonio sidebar owner
can adopt into `.factonio/harness.json`. It is **not active**: the live Harness carries no journey contract, and
adopting it, choosing when (for example after the `cold-sidebar-v2` work lands) and adding any temporary `ceiling` are
the owner's decisions, approved with `hermes factonio harness approve`.

## The bound

Every journey uses `statistic: max`, `target: 2000`, `target_comparison: lt`: every sample, including every whole
concurrent batch, must finish strictly under 2.000 s; never an average or a first-result-only figure. This is the
Factonio sidebar owner's choice (decision `d_27e321e9ff39`, 2026-12-11, superseding an earlier 1 s note), not a
factory-wide default: Factonio has no global latency target. No ceiling is proposed.

Tighter existing limits checked (any would be kept): none is committed today. The live `.factonio/harness.json` has no
`journey_perf` hook and no latency threshold (its only `report` thresholds are structure SARIF and the `o11y-traces`
required attributes), `.factonio/verify.md` states no latency budget, and the Onboard `### Scale budgets` recipe
(`o11y_check` + `max_p95_duration_ms`) is not adopted for the sidebar.

## Journeys

All three are `scope: proxy` of the Desktop sidebar cold open: they time the dashboard API reads the sidebar mounts
with and **exclude Desktop rendering**. `cache: cold` means a fresh interpreter and a fresh copy of the seeded home per
sample (empty projection memo); the router import is untimed and the OS page cache is not dropped.

| id | phase | concurrency | end boundary (`signal`) |
| --- | --- | --- | --- |
| `factonio.sidebar.cold.first-useful` | `first_useful_result` | 1 | `GET /status` and the first `GET /v2/workstreams` page both 200 with at least one row (`sidebar.workstreams`) |
| `factonio.sidebar.cold.complete` | `completion` | 1 | `/status`, every `/v2/workstreams` page listing every seeded workstream and `GET /v2/inbox` holding every seeded needs-you item (`sidebar.inbox`) |
| `factonio.sidebar.cold.concurrent-batch` | `completion` | 8 | 8 clients released together, each running the complete read set; one sample is the whole batch, first request start to last parsed response, failing if any client fails (`sidebar.batch`) |

Workload (`workload.scale`): 177 workstreams, 6 Kanban cards each (a done Define, 4 done Builds carrying a Change, one
Build blocked `needs_input`) and 2,000 Decision Trail rows, seeded with a fixed RNG seed through the public Hermes
Kanban (`create_task`, `complete_task`, `block_task`) and Factonio trail (`log_decision`) APIs into a temporary home.
Card ids and timestamps come from Hermes and differ between runs; counts, titles, statuses and metadata do not.
Samples: 10 measured after 1 warmup, no failure allowed, 30 s timeout.

## Reproduce

```sh
PYTHONPATH=src python3 tools/journeys/cold_sidebar_probe.py --scale proposal --out build/factonio/journeys/cold-sidebar.json
hermes factonio harness journeys <checkout with the proposal adopted> --evidence build/factonio/journeys/cold-sidebar.json --json
```

`--scale smoke` (3 workstreams, 1 sample per journey) only proves the probe runs; its evidence echoes the smoke
workload and never satisfies the proposal (`evidence_mismatch`). The probe needs a Python with Hermes and FastAPI
importable, and writes nothing outside `--out` and its temporary directory.

## Measured on current main (reported target misses)

Probe at `a0d3ea19`, dashboard API code identical to `main` @ `8488af7f`; evaluated with `harness journeys --evidence`
on a scratch clone with the proposal adopted (as of 2026-12-12, exit 1). Host: Linux aarch64, 32 Neoverse-V2 cores,
62 GiB, Python 3.14.9, shared with other workers (load average 7-18 during the run).

| journey | max (ms) | samples (ms, min-max) | verdict |
| --- | --- | --- | --- |
| `factonio.sidebar.cold.first-useful` | 1297.8 | 1054.2-1297.8 | met |
| `factonio.sidebar.cold.complete` | 1359.0 | 1150.1-1359.0 | met |
| `factonio.sidebar.cold.concurrent-batch` | 5134.7 | 4970.5-5134.7 | **target missed** |

Two earlier runs of the same workload on this host (probe `09b52068`, same timing code) measured maxima of
1083.9 / 1172.9 / 4925.7 ms and 1333.4 / 1196.1 / 5358.7 ms. The single-client journeys meet the bound with little
margin under load; the whole concurrent batch misses it by about 2.5x, so adopting the proposal now would fail the
hook until the sidebar reads get faster or the owner adds a dated ceiling. CI runners are typically slower than this
host.
