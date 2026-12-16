# Factonio sidebar journey contracts (active, merge-blocking)

Two required, exclusive hooks gate the dashboard API reads the Desktop sidebar mounts with:
`journeys-cold-sidebar` (three journeys on a light fixed workload, strictly under 2 s) and `journeys-sidebar-history`
(nine journeys on representative synthetic history, strictly under 3 s, see
[Representative history journeys](#representative-history-journeys-journeys-sidebar-history)).

## Cold sidebar journeys (`journeys-cold-sidebar`)

[`factonio-cold-sidebar.json`](factonio-cold-sidebar.json) is the documented copy of the required
`journeys-cold-sidebar` hook in the live `.factonio/harness.json`. The live hook is this object verbatim plus two
scheduling keys: `exclusive: true` (it runs alone before the other hooks, so they do not distort its timings) and
`timeout: 600`. `tests/test_journey_dogfood.py` pins live == example field for field. The contract is **active and
merge-blocking** (owner decisions `d_27e321e9ff39` and `d_0947798e1a78`).

It is a **synthetic proxy of the dashboard API reads** the Desktop sidebar mounts with, on a fixed synthetic workload:
a regression tripwire. It is **neither a real-history guarantee** (the workload is about 4x lighter than the live
board, see [Real-history gap](#real-history-gap-owner-accepted)) **nor an Electron render guarantee** (Desktop
rendering is excluded).

### The bound

Every journey uses `statistic: max`, `target: 2000`, `target_comparison: lt`: every measured sample, including every
whole 8-client batch, must finish strictly under 2.000 s; never an average, a percentile or a first-result-only figure.
10 samples are measured after 1 warmup, no failure is allowed and each sample has a 30 s timeout. There is no
`ceiling` and no retry. This is the Factonio sidebar owner's choice (`d_27e321e9ff39`), not a factory-wide default:
Factonio has no global latency target.

### Journeys

All three are `scope: proxy` of the Desktop sidebar cold open. `cache: cold` means a fresh interpreter and a fresh copy
of the seeded home per sample (empty projection memo); the router import is untimed and the OS page cache is not dropped.

| id | phase | concurrency | end boundary (`signal`) |
| --- | --- | --- | --- |
| `factonio.sidebar.cold.first-useful` | `first_useful_result` | 1 | `GET /status` and the first `GET /v2/workstreams` page both 200 with at least one row (`sidebar.workstreams`) |
| `factonio.sidebar.cold.complete` | `completion` | 1 | `/status`, every `/v2/workstreams` page listing every seeded workstream and `GET /v2/inbox` holding every seeded needs-you item (`sidebar.inbox`) |
| `factonio.sidebar.cold.concurrent-batch` | `completion` | 8 | 8 clients released together, each running the complete read set; one sample is the whole batch, first request start to last parsed response, failing if any client fails (`sidebar.batch`) |

Workload (`workload.scale`): 177 workstreams, 6 Kanban cards each (a done Define, 4 done Builds carrying a Change, one
Build blocked `needs_input`) and 2,000 Decision Trail rows, seeded with a fixed RNG seed through the public Hermes
Kanban (`create_task`, `complete_task`, `block_task`) and Factonio trail (`log_decision`) APIs into a temporary home.
Card ids and timestamps come from Hermes and differ between runs; counts, titles, statuses and metadata do not.

### Real-history gap (owner-accepted)

Same probe read sets, 10 measured after 1 warmup, all samples successful, max ms (measured 2026-12-13 at `38e25e35`;
the 4-core rows at `f79da828`):

| Home | Interpreter / CPUs | first-useful | complete | 8-client batch |
| --- | --- | --- | --- | --- |
| Contract workload: 177 x 6 cards (1,062), 2,000 trail rows | py3.11, 32 cores | 586.7 | 430.4 | 918.7 |
| Same | py3.14, pinned to 4 cores | 449.2 | 472.8 | 857.0 |
| Synthetic at live counts: 203 x 22 (4,466 cards), 12,420 rows | py3.11, 32 cores | 1448.0 | 1493.4 | 2299.9 |
| Real frozen snapshot 2026-12-11: 177 workstreams, 4,310 cards, 11,715 rows | py3.11, 32 cores | 1919.2 | 1996.0 | 3078.2 |
| Same | py3.14, pinned to 4 cores | 2148.1 | 2196.5 | 2689.1 |

- The contract workload has 6 cards per workstream against a live average of 22, and the live board grows by 125 to
  590 cards a day. The real sidebar is over 2 s on the batch today; this gate says nothing about it.
- Representative-scale journeys are the separate
  [`journeys-sidebar-history`](#representative-history-journeys-journeys-sidebar-history) hook; the three here stay
  untouched.

Fresh exact-head measurement at adoption (2026-12-13; probe and dashboard API code identical to `main` @ `18db1d7e`;
contract workload, py3.11, Linux aarch64, 32 cores shared with other workers): `harness journeys --evidence` exit 0,
every journey `met` with 10/10 successes, max 410.8 ms first-useful, 436.6 ms complete, 876.0 ms 8-client batch. The
adoption PR records the exact head SHAs and the CI pilot maxima on `ubuntu-24.04` (job `Verify .factonio/ harness`)
with each run id.

### Reproduce

From a checkout, with a Python that imports Hermes and FastAPI:

```sh
python3 tools/journeys/cold_sidebar_probe.py --scale proposal --out "$TMPDIR/cold-sidebar.json"
hermes factonio harness journeys . --evidence "$TMPDIR/cold-sidebar.json" --json
```

Exit 0 means every journey is `verdict: met` with 10 successes, 0 failures and `value_ms < 2000`. Evidence from another
commit fails `stale_evidence`. `--scale smoke` (3 workstreams, 1 sample per journey) only proves the probe runs; its
evidence fails `evidence_mismatch` and `insufficient_samples`. The probe writes nothing outside `--out` and its
temporary directory. `hermes factonio harness journeys . --json` lists the live contracts.

## Representative history journeys (`journeys-sidebar-history`)

[`factonio-sidebar-history.json`](factonio-sidebar-history.json) is the required `journeys-sidebar-history` hook in the
live `.factonio/harness.json`, verbatim including its scheduling keys `exclusive: true` and `timeout: 1600` (twice the
slowest contract-scale CI pilot run, 799 s); `tests/test_journey_dogfood.py` pins live == example field for field.
`tools/journeys/sidebar_history_probe.py` measures it on a home seeded by `tools/journeys/history_workload.py`. Every
journey pins that probe plus both `fixtures` (`history_workload.py` and the shared `cold_sidebar_probe.py` helpers), so
editing any of them is journey loosening.

### The bound

Every journey: `statistic: max`, `target: 3000`, `target_comparison: lt` (owner decision `d_50759eaae332`, which
supersedes the earlier 2000 ms and 2500 ms proposals). Every one of 10 samples after 1 warmup must finish strictly
under 3.000 s; no failure, a 30 s timeout per sample, no `ceiling`, retry, dropped sample or averaged statistic. A
sample at exactly 3000.0 ms fails `target_missed`. The three cold journeys above keep their 2000 ms target; moving
them is a separate owner decision in its own loosening Change.

### Cases and journeys

Nine journeys, `factonio.sidebar.history.<case>.<read set>`, all `scope: proxy`. Read sets as in the cold journeys:
`first-useful` (`first_useful_result`, concurrency 1, `sidebar.workstreams`), `complete` (`completion`, 1,
`sidebar.inbox`) and `concurrent-batch` (`completion`, 8 clients released together, one sample is the whole batch,
`sidebar.batch`).

| case | `cache` | what one sample is |
| --- | --- | --- |
| `restart-1x` | `warm` | a fresh interpreter on a 1x home an earlier untimed process has read completely; it must reuse the saved projections (0 workstreams projected), else the sample fails `sidebar.precondition` |
| `restart-2x` | `warm` | the same at 2x |
| `rebuild-1x` | `cold` | a fresh interpreter on a fresh copy of a never-read 1x home with an empty projection store; it must use 0 stored entries and project every listed workstream |

Pinned workloads (`workload.scale`; deterministic generator, synthetic content only, seeded through the public Hermes
Kanban and Factonio trail APIs):

| scale | workstreams (listed + archived-only) | cards | Decision Trail rows |
| --- | --- | --- | --- |
| 1x (live counts on 2026-12-13) | 203 (189 + 14) | 4,546 | 12,420 |
| 2x | 406 (378 + 28) | 9,092 | 24,840 |
| calibration (frozen snapshot 2026-12-11) | 190 (177 + 13) | 4,310 | 11,715 |

### Calibration

At calibration scale the generated home is never lighter than the real frozen snapshot: never-read case, 10 samples
after 1 warmup, interleaved, same build (`d660ee2e`, before the store and the rebuild optimizations). Medians in ms,
generated / frozen (ratio; required between 1 and 1.25):

| interpreter | first-useful | complete | 8-client batch |
| --- | --- | --- | --- |
| py3.11, 32 cores | 1949.4 / 1874.0 (1.04) | 2007.7 / 1959.2 (1.02) | 2822.8 / 2516.3 (1.12) |
| py3.14, pinned to 4 cores | 1905.9 / 1874.8 (1.02) | 1950.7 / 1917.4 (1.02) | 2632.6 / 2462.0 (1.07) |

### Measured at adoption

Fresh measurement on the adoption branch (2026-12-15, commit `e4e22bca`: generator and dashboard API code identical to
`main` @ `de50b99f`, the probe lacking only the later `sys.path` line that lets the bare hook command import
`factonio`; py3.11, Linux aarch64, 32 cores shared with other workers, load 3.6 to 8.3, probe wall 386 s):
`harness journeys --evidence` on the combined evidence exit 0, all twelve journeys `met` with 10/10 successes. Max ms;
restarts reported 0 projected workstreams, rebuilds 189 projected and 0 stored entries used:

| case | first-useful | complete | 8-client batch |
| --- | --- | --- | --- |
| `restart-1x` | 256.7 | 272.2 | 597.1 |
| `restart-2x` | 355.9 | 502.1 | 1090.7 |
| `rebuild-1x` | 1844.4 | 1821.1 | 2160.4 |

The adoption PR records every raw sample, the exact-head evidence and the three CI pilot runs on `ubuntu-24.04` (job
`Verify .factonio/ harness`) with each run id, journey maximum and hook wall time.

### rebuild-2x (reported, never contracted)

`measure --scale contract` also measures `factonio.sidebar.history.rebuild-2x.*` (a never-read rebuild at 2x). These
ids have no contract: `harness journeys --evidence` lists them under `uncontracted` and they never gate. They show how
far the never-read rebuild is from the bound as history grows. Max ms at adoption:

| case | first-useful | complete | 8-client batch |
| --- | --- | --- | --- |
| `rebuild-2x` (same run as above) | 3593.4 | 3713.1 | 4407.7 |

### Growth limit

The pins age. The live board grew 5 % in two days and adds 125 to 590 cards a day, so it reaches the 2x pin in about 7
to 34 days. The rebuild bound says nothing above 1x and the restart bound nothing above 2x; re-pinning is an owner
Harness upgrade. `memo.MAX_ENTRIES` (512) caps the in-process memo near 500 listed workstreams.

### Reproduce

The hook's evidence alone leaves the three cold journeys `missing_evidence`, so judge it combined with a fresh cold
probe run at the same head:

```sh
P=tools/journeys/sidebar_history_probe.py; export XDG_CACHE_HOME="$TMPDIR/xdg"
python3 $P measure --scale contract --out "$TMPDIR/history.json"
python3 tools/journeys/cold_sidebar_probe.py --scale proposal --out "$TMPDIR/cold.json"
python3 -c "import json,sys; a,b=(json.load(open(f)) for f in sys.argv[1:3]); a['journeys']+=b['journeys']; json.dump(a,open(sys.argv[3],'w'))" "$TMPDIR/history.json" "$TMPDIR/cold.json" "$TMPDIR/all.json"
hermes factonio harness journeys . --evidence "$TMPDIR/all.json" --json
python3 $P measure --scale contract --only rebuild-2x --out "$TMPDIR/rebuild-2x.json"   # report only
```

Exit 0 means all twelve journeys are `met` with 10 successes and 0 failures. `measure --scale smoke` only proves the
probe runs (its evidence fails `evidence_mismatch` and `insufficient_samples`); evidence of another commit fails
`stale_evidence`.

## Enforcement

- **CI** (`.github/workflows/ci.yml`, job `Verify .factonio/ harness`, `ubuntu-24.04`, `timeout-minutes: 45` to fit
  the history hook): `harness check --run-hooks --parallel-hooks` executes both required hooks at the checked-out
  head, each alone; their evidence must carry that head's SHA and must not pre-exist. `harness check --base <PR base
  sha>` fails any journey loosening against the committed base: raising a `target`, editing a journey's `probe` or
  `fixtures` (`tools/journeys/cold_sidebar_probe.py`, `sidebar_history_probe.py`, `history_workload.py`) or removing a
  hook each exit 1 with a `gate_loosening.loosened_journeys` entry. The job approves in a throwaway `HERMES_HOME`,
  which proves nothing; the trust anchors are branch protection (required check `CI passed`), the base comparison and
  the hooks themselves.
- **Mechanical Verification** runs hooks only when the live command digest equals the owner's approved digest, reports
  journey loosening against the base, and binds a journey receipt to the UTC day and the base commit.
- Known limit: a Change that edits `.github/workflows/ci.yml` is not blocked by the Harness; Code Check and the owner's
  merge review cover it.

## Owner approval

Adding a hook changes the Harness command digest. The owner, never an agent (workers get `owner-only`), approves the
adoption PR's exact head outside any worker profile or Kanban run, after reviewing the printed command list:

```sh
hermes factonio harness approve omnim-ai/factonio --ref <full 40-hex head sha of the adoption PR>
```

A new journey is not loosening, so `--accept-journey-loosening` is not used. The store holds one active digest per
Repository: approve and merge back to back, then restack other open Changes on `main`.
