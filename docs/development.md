# Developing Factonio

This guide covers Repository layout, local development against Hermes Agent, running every test suite and static check, how CI works, and regenerating README media.

## Repository layout

```text
__init__.py                  Plugin entrypoint: registers aux models, skills, tools, CLI, watchdog, blueprint
plugin.yaml                  Hermes plugin manifest (v2) and config_schema
agent_tools.py               17 agent-callable tools (`factonio_*`) as a declarative `ToolSpec` registry (`TOOL_SPECS`), including `factonio_log_decision`, `factonio_bootstrap_verify`, `factonio_restack_pr`, `factonio_evaluate_panel` and `factonio_spawn_arena` / `factonio_evaluate_arena`
commands.py                  CLI subcommands as a declarative `CommandSpec` registry (`COMMAND_SPECS`: `hermes factonio init|add|update|remove|list|models|start|status|panel|pr-gate|restack|publish-pr|merge-pr|worktrees|trail|metrics|harness|issues|eval|doctor|arena`)
vocabulary.py                Foundation canonical vocabularies (canonical + legacy phase aliases) + Holdout barrier / Gate Loosening text helpers (stdlib only)
validators.py                Foundation validators: single `FULL_SHA_RE`, Repository/tenant/branch/PR checks, `normalize_repo`, `make_tenant`
git_cli.py                   Foundation `git` / `gh` subprocess seam (`run_git`, `run_git_ro`, `run_gh`, injectable runner)
store_kanban.py              Foundation read-only `kanban.db` access: path resolution, `mode=ro` opener, chunked `IN (...)` queries, card/run loaders
verification.py              Pure Core (zero I/O imports): phase classification, panel/arena/mode stamps, card targets, panel consensus, local-branch verification
config.py                    Config & Storage settings (atomic, locked `save_settings`), durable repos.json store (atomic writes + flock), phase model & design resolution
orchestrator/                Workstream lifecycle, Kanban DAG creation, holdout/ isolation, session notify+wake subscriptions; `__init__.py` is the facade and seam home
  common.py                  `facade()` call-time seam resolver, mode / delivery / gap contracts, Unit stamp helpers
  contracts.py               Build Card verification-contract and bug-repro discovery, validation and rendering
  guards.py                  Read-only Workstream closure projection and Unit Retry budget guards
  start.py                   Phase 1 Workstream start: Define / Investigate / direct Build Cards, recall, start summaries
  design.py                  Phase 1b Design Card spawning
  build.py                   Phase 2 Build Card spawning (including stacked Units)
  verify_cards.py            Verify target validation, Code Check / Behavior Check card bodies, verification mode sections
  mechanical_verify.py       Mechanical Verification (local Mechanical Checks + CI pre-gate, receipts)
  verify.py                  AI Verification Verify orchestration: standard Verify pairs and high-rigor panels
  panel.py                   High-rigor panel consensus evaluation and Workstream status
arena.py                     Opt-in Arena: cross-vendor Define/Design candidate fan-out, dependent judge, read-only progress
profile_setup.py             Dedicated headless `factonio` profile initializer and `doctor` diagnostics
harness/                     Repository-local `.factonio/` Harness (facade `__init__.py` re-exports the public API and owns every patch seam)
  schema.py                  Pure core: constants, glob matching, hook / probe / manifest validation
  markdown.py                Pure core: `verify.md` rendering and Markdown section / hook parsing
  runtime.py                 Read-only git, walks, discovery, hook execution, tree snapshots, `facade()` seam lookup
  detect.py                  Stack / route / CLI detection, feature map and generated phases
  read_only_probes.py        `read_only` feature-command read-only probes
  loosening.py               Stale `formal_spec`, frozen-baseline and gate-loosening detection
  check.py                   `harness check`
  mechanical_checks.py       Mechanical Checks runner (Repository checks; hidden scenarios only listed)
  prove.py                   `init` / `--prove`, `prove-red`, probe sensitivity, `verify-trace`
  approval.py                Owner approval: canonical SHA-256 command digest, locked `harness_approvals.json`, fail-closed guards
  audit.py                   Read-only drift audit and drift classification
repos/                       GitHub Repository operations; `__init__.py` is the public facade and patch-seam owner
  registry.py                Repository registration, validation, `gh` inspection, registry CRUD, `max_retries` / `max_fix_rounds` alias reconciliation
  git_ops.py                 Pure git helpers: patch-id continuity, trunk drift, default-branch sync, stacked-branch seeding
  pr_gate.py                 Exact-HEAD GraphQL Merge Gate (`pr_gate`) and stack gate (pagination, retry, tiers, trail rows)
  publish_merge.py           Exact-HEAD `merge_pr` and exact-SHA `publish_pr`
  restack.py                 True-base patch-ids and clean-worktree restacks
  worktrees.py               Worktree audit and safety-gated pruning
trail/                       Append-only SQLite `trail.db` package; `__init__.py` is the facade and seam home
  store.py                   WAL setup, init lock + `flock`, schema_meta v1 -> v2 migration, bounded retry budget, row shape
  decisions.py               Append-only Decision Trail `decisions`: log/query/summary, `/trail` payload, Workstream Modes
  audit.py                   Read-only `trail --audit` evidence findings
  snapshots.py               Append-only `metric_snapshots` KPI time series
  recall.py                  Read-only cross-workstream `trail --recall`
  render.py                  CLI text and Markdown renderers
metrics/                     Read-only SQLite metrics over `kanban.db`; `__init__.py` is the facade and seam home
  kpi.py                     Phase timings, pass rates, rework, escapes, mechanical-only tallies + best-effort snapshot capture
  cards.py                   Thread Cards (runs, parents, verdict counts) + workstream / arena enrichment
  card_summaries.py          Read-only opt-in `summaries.db` names / attention summaries on Thread Cards
watchdog.py                  In-process `on_kanban_dispatch_tick` PID/side-effect liveness, phase-aware stall detection, bounded triage
summary_hooks.py             Opt-in `factonio_summary` Kanban / Arena observers (blocked / reject verdict / worker exit / Arena needs_attention) and drainer kick
dashboard/
  manifest.json              Hermes Dashboard API discovery manifest
  plugin_api.py              FastAPI router mounted at `/api/plugins/factonio/*`
desktop/
  plugin.js                  GENERATED zero-build ESM Desktop plugin (`/factonio`, right-sidebar tab, Settings page, status pill, `::your-turn`); never hand-edit, run `bun run build:desktop`
desktop-src/                 Strictly typed Desktop sources (layered: index.tsx -> views/ -> components/ -> api/ -> pure/ | styles/ | types/)
  pure/                      I/O-, React-, DOM- and SDK-free core + seeded fast-check `*.test.ts` suites (never bundled)
  test/                      Bun render harness (`harness.ts`) + rendered `*.test.tsx` suites (verification-only, never bundled)
scripts/
  build-desktop.ts           Deterministic Bun.build of desktop-src/index.tsx -> desktop/plugin.js; `--check` is read-only
  desktop-gate.ts            Read-only, out-of-tree-capable runner for the `desktop:*` gates
  desktop-sdk-imports.ts     `desktop:arch` AST check: `@hermes/plugin-sdk` runtime imports only in api/, none in pure/
package.json, bun.lock       Dev-only TypeScript toolchain (`"private": true`, devDependencies only)
tsconfig.json                Strict TypeScript config (`strict`, `noUncheckedIndexedAccess`, `jsx: react-jsx`)
.oxlintrc.json               oxlint rules (complexity <= 10, React hooks rules, no explicit any)
.dependency-cruiser.cjs      Desktop import DAG, pure-core isolation and layering rules
stryker.config.mjs           Stryker mutation config for desktop-src/pure/ (`break: 80`)
skills/
  orchestrator/SKILL.md      Interactive coordinator workflow
  define/SKILL.md            Phase 1 Define: Repository exploration, Specification (spec.md) + Unit DAG, Acceptance Contract, hidden holdout/ Holdouts
  design/SKILL.md            Phase 1b Design: flow-first, Repository-grounded design (binding `DESIGN.md`, rendered desktop + narrow self-audit) via Claude Design `/design` PTY or pure-Hermes HTML/CSS previews
  build/SKILL.md             Phase 2 Build: scoped Worktree coding, tests, PR creation, Retries
  verify-code/SKILL.md       AI Verification Code Check: diff & Specification review, no re-run of Mechanical Verification checks (blind to holdout/)
  verify-behavior/SKILL.md   AI Verification Behavior Check: Exploratory Checks on the artifact & Holdouts (blind to git diff)
  verify-formal/SKILL.md     Formal Check: Quint/TLA+ models, real-trace replay & drift upkeep (blind to holdout/)
  <skill>/references/*.md    Progressive-disclosure detail (templates, long-form walkthroughs, full JSON examples) loaded via `skill_view(name="factonio:<skill>", file_path="references/<file>.md")`; not counted as skills, so every `SKILL.md` stays under the 3,000-token soft budget (`status: "ok"`)
tests/                       29 `test_*.py` modules (992 tests), all inside `isolated_hermes_home()`
  _env.py                    Clean-room `isolated_hermes_home()` context manager
  _harness_fixtures.py       Shared real-git harness fixtures (`_git`, `_make_repo`, `_copy_tracked_checkout`, `_FakeCtx`, `harness_cli`, read-only `setUpClass` `TemplateRepo`); re-exported by `test_verify_harness.py`
  _repo_fixtures.py          Shared git / GitHub fixtures for Repository, PR gate and publish suites (`FakeGh`, `Gh`, `PublishGh`, `Repo`, `PublishFixture`, `_git`, `_git_env`, `_pr_node`, `_register`, Kanban / trail readers, in-process `_cli` / `_tools`)
  _mechanical_verify.py      Legacy Mechanical Verification gate stub plus shared receipt / CI pre-gate / registry builders
  test_architecture_invariants.py  AST-checked 5-layer acyclic import DAG, no cross-module private imports, single kanban.db opener / SHA regex / git seam, `pyproject.toml` quality floor, stdlib-only `-S` eval closure
  test_foundation_layer.py   vocabulary / validators / git_cli / store_kanban / verification units, batched watchdog queries
  test_glossary_read_compat.py  Canonical + legacy glossary read-compat, Unit / Retry / Workstream closure, `max_retries` alias and GLOSSARY.md copy on every surface
  test_declarative_adapters.py  `CommandSpec` (20 CLI subcommands) and `ToolSpec` (17 agent tools) registries, `--json` parity, patch seams
  test_repos_facade.py       `repos/` facade re-exports and patch seams
  test_orchestrator_facade.py  `orchestrator/` facade re-exports, legacy aliases, line bounds, call-time seams, alternate package roots
  test_trail_package.py      `trail/` facade re-exports, seams, standalone `-S` import
  test_unified_trail_recording.py  Domain-owned `pr_gate` / `merge_pr` / `harness_audit` rows: CLI / tool / API parity, zero duplicates
  test_dashboard_identity_and_settings.py  Canonical Dashboard package identity, `_kanban_db()`, atomic `save_settings`
  test_plugin_registration.py  Manifest, prompts, canonical skills, GLOSSARY.md doc sweep, AGENTS.md Rule-to-Enforcer Ledger
  test_profile_and_models.py
  test_orchestrator_and_repos.py
  test_cli_and_tools.py
  test_workstream_modes.py   feature / bug / quick / refactor / perf / investigate workstreams
  test_arena.py              Arena spawn / evaluate / judge, rollback, summaries
  test_issue_intake.py       GitHub Issues triage, 2x reproduction, verify-existing-fix
  test_eval_skills.py        Sanitizer, blinding, allowlist-first barrier audit, bloat, rubric, A/B eval, standalone CLI
  test_publish_pr.py         Exact-SHA `publish_pr` gate, `publish_policy` settings, `publish_policy: ask` local-only delivery and local-branch verification
  test_pr_gate_and_git.py    Exact-HEAD PR gate (pagination, retries, tiers, approval gates, stack gate), merge readback, git patch helpers, tiered trunk drift
  test_recall_and_principles.py  Cross-workstream recall, crash pickup, core principles
  test_watchdog_metrics_api.py  Watchdog tick, metrics, Dashboard API (incl. strict session scoping), Units / unified Retries / Workstream closure; shared fast fixtures (cached `plugin_api` `TestClient`, template-backed `kanban.db` seeding, class-scoped read-only homes)
  test_watchdog_liveness.py   PID/side-effect liveness, phase thresholds, bounded triage, Unit Retry caps
  test_summary_triggers.py   Opt-in summary enqueue triggers, Kanban summary hooks + hook parity, Watchdog alert rewriting
  test_worktree_audit.py     Real-git worktree safety buckets, --prune-safe, `worktrees` CLI
  test_verify_harness.py     Real-git `.factonio/` harness detection, init/check/hooks, read-only drift audit, CLI/tool/blueprint, Behavior Check Harness + Build Card contract injection, `harness/` facade parity and call-time seams, fast read-only dogfood check of the committed Harness (hooks run in CI)
  test_harness_approval.py   Owner approval of `.factonio/` commands: command digest, approvals store, `--ref` / revoke, fail-closed enforcement at every execution entrypoint
  test_harness_gates_and_baselines.py  Gate loosening, schema v1 -> v2 migration, `formal_spec` drift and commit checks, read-only probes, `prove-red` / `mutation_proof` / `prove`, `visual_diff` byte-identical + `max_diff` contract, frozen baselines and symlink safety
  test_mechanical_verify_gate.py  Mechanical Verification: CI pre-gate matrix, receipt build/validate, earned fast path, fail-closed Mechanical Checks, `gate_verify_on_ci`, Decision Trail receipts/audit, end-to-end gate on real git worktrees (spawn gating, stacked bases, Unit-scoped Holdouts, CLI/tool)
  test_stacked_prs.py        Real-git stacked spawn/seeding, true-base gate & merge, `--onto` restack continuity, `restack` CLI/tool
  test_verify_panel.py       Rigor / `verify_panel` config + vendor diversity, per-Repository default_rigor (tool/CLI/API/doctor), high-Rigor Verification Panel fan-out, fail-closed consensus, panel CLI/tool, additive metrics
  test_mechanical_checks.py  Mechanical Checks (`harness run-mechanical-checks`, Repository checks only; hidden scenarios never executed), single-card fast path, local status / metrics consumers, Quint scaffold command, squash-merge provenance, hyphenated-checkout `uvx mypy`
  test_trail.py              Decision Trail trail.db store, transition hooks, CLI/API/tool, retro, cross-vendor warning
  test_metrics_history.py    trail.db v1 -> v2 migration (incl. concurrent cold start), append-only metric_snapshots, capture hooks, `/metrics/history`, `metrics` CLI, read-only `trail.db` GET paths, `metrics/` facade seams
  test_desktop_plugin.py     Desktop bundle contract (node --check, Desktop SDK surface lint, imports/theme tokens, manifest id) + README capture harness
tools/
  check_repo_integrity.py    Manifest, skill frontmatter (runtime + contributor), and Markdown link verifier
  capture_readme_media.py    Offline Chromium harness & ffmpeg GIF encoder for docs/images/
.agents/
  skills/
    update-readme-media/     Project-local contributor skill for auto-regenerating & QA'ing README visuals
pyproject.toml               Ruff (`E9,F,B,C901`, `max-complexity = 10`) and mypy configuration (every production module + every script under `tools/`)
.github/workflows/
  ci.yml                     Lint & manifest (compileall, ruff, mypy, node --check, Desktop bundle + `desktop:*` gates, integrity), media freshness, pinned test suite, parallel harness, coverage-backed code health
.factonio/
  verify.md, harness.json    Dogfooded Behavior Check Harness: Launch/Doctor/Drive/Evidence/Cleanup, feature map, required hooks
docs/
  architecture.md            Deep dive on Phases, Information Barrier, storage, and APIs
  development.md             This file
  images/                    Brand logos/banners, 2:1 marketplace/social cover, screenshots, architecture SVG, and GIFs
```

## Local setup

### Prerequisites

- **Hermes Agent** (with Python 3.14 runtime via `uv`, matching `.github/workflows/ci.yml`)
- **Node.js 22.15+** (required by `tests/test_desktop_plugin.py`, whose README capture shim probe uses `node:module`'s `registerHooks`)
- **Bun 1.4+** (Desktop contributors only: `bun install --frozen-lockfile` installs the dev-only TypeScript toolchain; end users installing the plugin never need it)
- **`git`** and **`gh`** (authenticated via `gh auth login` for live GitHub workflows; unit tests do not make network calls)
- Optional: **`uv`** / **`uvx`** (for `ruff`, `mypy` and syncing a local `hermes-agent` checkout) and **`ffmpeg`** + Chromium (only if regenerating README screenshots/GIFs)

### Link your local checkout into Hermes

```bash
git clone git@github.com:omnim-ai/factonio.git
cd factonio

ln -sfn "$PWD" "${HERMES_HOME:-$HOME/.hermes}/plugins/factonio"
hermes plugins enable factonio
hermes factonio init --apply-config
hermes factonio doctor
```

Restart Hermes Desktop or reload plugins after rebuilding `desktop/plugin.js` (`bun run build:desktop`) or editing `dashboard/plugin_api.py`.

## Desktop TypeScript source (`desktop-src/`)

`desktop/plugin.js` is a committed, unminified, deterministic build of `desktop-src/index.tsx` and is marked `linguist-generated=true` in `.gitattributes`. **Never hand-edit or hand-resolve it.** Edit `desktop-src/**`, then regenerate:

```bash
bun install --frozen-lockfile        # once; dev-only toolchain into git-ignored node_modules/
bun run build:desktop                # validates allowed imports + admission rules, then writes desktop/plugin.js
bun run build:desktop -- --check     # read-only freshness check (CI / desktop-bundle-freshness hook)
```

On a merge or rebase conflict in `desktop/plugin.js`, take either side of the bundle, resolve the conflicting `desktop-src/**` files, and run `bun run build:desktop` again.

**Layers.** `index.tsx -> views/ -> components/ -> api/ -> pure/ | styles/ | types/`, strictly downward and acyclic. `pure/` holds every decision (formatters, barrier redaction, Repository drafts, trail folding, Markdown parsing, publish eligibility, panels, Workstream units) and imports only `pure/` and `types/`: no React, DOM, `@hermes/plugin-sdk`, Node builtins or I/O. `api/` is the only layer that touches React hooks and SDK runtime values; `components/` and `views/` render TSX and delegate decisions to `pure/`.

**Gates.** Each `bun run desktop:<gate>` goes through `scripts/desktop-gate.ts`, which never writes to the checkout: with a local `node_modules/` the read-only tools run in place, otherwise it installs `bun.lock` once into an out-of-tree cache under the system temp dir (keyed by the lockfile hash) and runs the gate in a temp staging copy. jscpd and Stryker always run in a staging copy, so `.stryker-tmp/` and reports never reach the checkout.

| Gate | Command | Enforces |
|---|---|---|
| `desktop-bundle-freshness` | `bun run build:desktop -- --check` | `desktop/plugin.js` is byte-identical to a fresh build |
| `desktop-typecheck` | `bun run desktop:typecheck` | `tsrs --noEmit` with the strict `tsconfig.json` |
| `desktop-lint` | `bun run desktop:lint` | `oxlint --deny-warnings` with `.oxlintrc.json`: `eslint/complexity <= 10`, `react/rules-of-hooks`, `react/exhaustive-deps`, `typescript/no-explicit-any` |
| `desktop-arch` | `bun run desktop:arch` | `dependency-cruiser` with `.dependency-cruiser.cjs`: no cycles, isolated `pure/`, downward layering; then `scripts/desktop-sdk-imports.ts` parses every `desktop-src/` `.ts` / `.tsx` file with the TypeScript compiler API: `pure/` production files reference `@hermes/plugin-sdk` in no form (type-only included), and outside `api/` only type-only SDK imports / re-exports are allowed (no value, mixed, namespace, default or side-effect import, `export *`, dynamic `import()` or `require()`) |
| `desktop-property-tests` | `bun run desktop:test` | `bun test desktop-src/pure desktop-src/test scripts`: seeded, deterministic `fast-check` properties and boundary tests, the rendered `desktop-src/test/*.test.tsx` suites, plus the gate scripts' own tests |
| `desktop-code-health` | `bun run desktop:health` | `jscpd@4.0.5`: under 5% duplicated production code (tests excluded) |
| `desktop-mutation` | `bun run desktop:mutation` (`-- --all`, `-- --base <ref>`) | Stryker (`stryker.config.mjs`): `>= 80%` of mutants killed in the `desktop-src/pure/*.ts` changes since `merge-base(<ref>, HEAD)` (`--base`, else `$FACTONIO_BASE_REF`, else `HEAD`: uncommitted changes), working tree included: only the changed line ranges (`path:start-end`; delete-only hunks anchor on the surviving neighbour lines) of modified files, and whole files that are added, renamed or untracked. Exits 0 with a `skipped` JSON summary when no such lines changed; changed lines holding 0 mutants pass only when Stryker's baseline test run passed and it exited 0. The JSON summary lists the `mutated` specs. `--all` mutates the whole pure core and fails on 0 mutants |

**Tests.** Put pure-core tests next to the module as `desktop-src/pure/<module>.test.ts`, importing only `bun:test`, `fast-check`, `pure/` and `types/`. Pass a fixed `{ seed, numRuns }` to every `fc.assert`, never read the wall clock or `Math.random`, and keep each file fast: Stryker reruns the whole suite once per mutant. Test files are type-checked and linted but never bundled. Rendered component tests live in `desktop-src/test/*.test.tsx` and use the shared Bun render harness `desktop-src/test/harness.ts`, which `mock.module`s `react`, `react/jsx-runtime` and `@hermes/plugin-sdk` in memory (no extra npm packages) before importing `desktop-src/index.tsx`; `mountPane()` registers the plugin and renders the sidebar pane (`mountPage(tab)` the `/factonio` page routed to `tab`, `mountArea(id)` any other registered area such as `settings` or `status-pill`; `patchHost()` overrides host members for one test) with path-keyed hook state, so a handler's `setState` shows on the next `render()`. `desktop-src/test/` may import any `desktop-src/` module and `bun:test`, no production module may import it (`bun run desktop:arch`), and `desktop:health` ignores it. Stryker still runs only `bun test desktop-src/pure`. When `desktop:mutation` reports survivors, add assertions that pin the exact output rather than loosening `break: 80`.

## Test suites and checks

| Check | Command | Needs |
|---|---|---|
| Full test suite (992 tests) | `PYTHONPATH=/path/to/hermes-agent /path/to/hermes-agent/.venv/bin/python -m unittest discover -s tests -v` | Hermes Agent checkout + Node 22.15+ |
| Single test module | `PYTHONPATH=/path/to/hermes-agent /path/to/hermes-agent/.venv/bin/python -m unittest tests/test_desktop_plugin.py -v` | Hermes Agent checkout + Node 22.15+ |
| Python syntax check | `python3 -W error -m compileall -q .` | Python 3.11+ |
| Static lint (syntax, pyflakes, bugbear, complexity <= 15) | `uvx ruff check .` | `uv` or `ruff` |
| Type check (every production module + every script under `tools/`) | `uvx mypy` | `uv` or `mypy` |
| Skill bloat budget | `python3 tools/eval_skills.py bloat skills --fail-on-over-budget` | Python 3.12+ |
| Standalone eval (no site-packages) | `python3 -S tools/eval_skills.py bloat skills/build --json` | Python 3.12+ |
| Harness self-check and read-only audit | `hermes factonio harness check "$PWD" --run-doctor --run-hooks --json` (add `--parallel-hooks`, or set `FACTONIO_PARALLEL_HOOKS=1`, to run hooks concurrently in a bounded pool; results keep manifest order; every hook runs with `PYTHONDONTWRITEBYTECODE=1` and throwaway `PYTHONPYCACHEPREFIX` / `MYPY_CACHE_DIR` / `RUFF_CACHE_DIR` directories, so no bytecode or mypy / Ruff cache lands in the checkout) and `hermes factonio harness audit "$PWD" --json` (in a throwaway `HERMES_HOME`, see `.factonio/verify.md`) | Hermes Agent |
| Desktop JS syntax check | `node --check desktop/plugin.js` | Node 22+ |
| Desktop bundle freshness and TypeScript gates | `bun run build:desktop -- --check`, `bun run desktop:typecheck`, `desktop:lint`, `desktop:arch`, `desktop:test`, `desktop:health`, `desktop:mutation` (see [Desktop TypeScript source](#desktop-typescript-source-desktop-src)) | Bun 1.4+ |
| Manifest, skills & doc links | `uv run --with pyyaml python tools/check_repo_integrity.py` | `uv` (or Python + `pyyaml`) |
| Mutation gate (all 9 Pure Core modules) | `python3 tools/mutation_check.py --all --json` (or `--files <module>` / `--base origin/main`) | Python 3.12+ |
| Formal models (Quint, `--backend typescript`) | `python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --self-trace-panel --json` and `python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --self-trace-fast-path --json` | Node 22+ (`npx`) |

### Mechanical Verification

Verify runs in two stages (see [docs/architecture.md](architecture.md)): the zero-LLM **Mechanical Verification** (Harness + Formal Check on the exact `head_sha`, plus the remote CI pre-gate chosen by `gate_verify_on_ci`: `auto` | `always` | `never`, default `auto`) records a `mechanical_verify` receipt in `trail.db`, and only then **AI Verification** spawns Code Check and Behavior Check Cards that never repeat its checks. The same local checks are what you run before opening a PR (`harness check . --run-doctor --run-hooks --run-read-only-probes` and `harness audit .`, plus the table above), so a green local pre-flight means Mechanical Verification should pass. When editing the Verify skills (`skills/verify-code/`, `skills/verify-behavior/`, `skills/verify-formal/`), keep their Mechanical Verification contracts intact: `python3 -m unittest tests.test_eval_skills.TestSkillContractRubric` checks every bundled `SKILL.md` against `eval_skills.score_skill_contract` and the 3,000-token soft budget.

### Mutation and formal gates

- **Mutation (`mutation-core`):** `.factonio/mutation_manifest.json` targets every `PURE_CORE_RATCHET` module. `validators.py`, `vocabulary.py` and `verification.py` map to `tests.test_mutation_hardening`; `formal_verification.py`, `harness_profiles.py`, `trail/render.py`, `harness/schema.py`, `harness/markdown.py` and `summaries/core.py` map to the zero-I/O `tests.test_mutation_hardening_core` (`harness_profiles.py` and `harness/schema.py` also to the zero-I/O `tests.test_mutation_hardening_profiles`, which holds the polyglot-stack tests because `test_mutation_hardening_core.py` is LOC-ratcheted). Keep that module pure (stdlib `unittest` + `factonio` pure modules; no SQLite, `isolated_hermes_home()`, filesystem or subprocess) because every mutant reruns it, and add tests there when `--files <module>` drops below 80%.
- **Formal specs:** `panel-consensus-formal` models `verification.aggregate_panel_verdicts` and `fast-path-formal` models `formal_verification.evaluate_verification_fast_path` (`.factonio/formal/fast_path.qnt`). `--self-trace-fast-path` reads only `$FACTONIO_FAST_PATH_TRACE_JSONL` (never the panel-scoped `$FACTONIO_FORMAL_TRACE_JSONL` CI exports); `--emit-fast-path-trace PATH` writes its 5 real traces. Negative controls must exit `1`: `--spec .factonio/formal/fast_path_broken.qnt --module fast_path_broken` and `--skip-model-check --trace .factonio/formal/fast_path_invalid_trace.jsonl`. Editing `formal_verification.py` makes `fast-path-formal` stale until its `sync_commit` is advanced after a drift pass; a bump also updates the `PANEL_SYNC_COMMIT` / `FAST_PATH_SYNC_COMMIT` pin in `tests/test_formal_verification.py`.
- **Live hooks run in CI, not in unit tests:** the CI `harness` job runs the live `mutation-core`, `panel-consensus-formal` and `fast-path-formal` hooks on every PR. The unit suites (`tests/test_mutation_and_sensitivity.py`, `tests/test_formal_verification.py`, and the read-only `TestRepoDogfoodHarness` check/audit in `tests/test_verify_harness.py`) pin the manifest wiring and `sync_commit`, and they cover the tools with synthetic fixtures and negative controls, so they never mutate or model-check the whole checkout.

### Quality floor (`pyproject.toml`)

`pyproject.toml` is the only lint and type-check configuration; CI, the `.factonio/` hooks and local runs all invoke the tools without extra arguments:

- **Ruff:** `select = ["E9", "F", "B", "C901"]` with `[tool.ruff.lint.mccabe] max-complexity = 10`. The only per-file ignore is `B008` in `dashboard/plugin_api.py` (FastAPI `Query(...)` / `Depends(...)` defaults). Split a function that exceeds the threshold into private helpers instead of adding `# noqa`.
- **mypy:** `[tool.mypy] files` covers 100% of the production plugin (all 17 top-level modules, including `__init__.py`, `agent_tools.py`, `arena.py`, `eval_skills.py` and `issues.py`, and the `dashboard/`, `harness/`, `metrics/`, `orchestrator/`, `repos/`, `summaries/` and `trail/` subpackages) plus every script under `tools/` (the `"tools"` directory entry, including `tools/capture_readme_media.py`): 25 entries, 73 source files, with `check_untyped_defs`, `warn_unused_ignores`, `warn_redundant_casts` and `explicit_package_bases`. `follow_imports = "silent"` applies only to the remaining unlisted files (`tests/`, `templates/`). `TestQualityFloor` fails when a new production module or subpackage is not listed or `"tools"` is dropped; fix type errors with narrowing or annotations, never with `# type: ignore`.
- **Enforcement:** the `Lint & manifest` CI job, the required `ruff-static` and `mypy-core` hooks in `.factonio/harness.json`, and `tests/test_architecture_invariants.py` (`TestQualityFloor`), which fails if the selected rules, the complexity threshold, the per-file ignores or the CI/hook commands are loosened.

### Running tests against the pinned Hermes Agent commit

If you do not already have a local `hermes-agent` checkout, fetch the exact commit pinned in `.github/workflows/ci.yml`:

```bash
HERMES_REF=$(grep 'HERMES_REF:' .github/workflows/ci.yml | awk '{print $2}')
git init ../hermes-agent
git -C ../hermes-agent fetch --depth 1 https://github.com/NousResearch/hermes-agent "$HERMES_REF"
git -C ../hermes-agent checkout FETCH_HEAD
(cd ../hermes-agent && uv sync --locked --python 3.14 --group dev)

PYTHONPATH="$PWD/../hermes-agent" ../hermes-agent/.venv/bin/python -m unittest discover -s tests -v
```

### Clean-room test isolation

Every Python test runs inside `tests._env.isolated_hermes_home()`, which creates a temporary `HOME` and `HERMES_HOME` (`kanban.db`, `workspaces/`, `config.yaml`, `plugin-data/`) and clears Hermes's cached SQLite initialization paths. Running the test suite never reads or modifies your real `~/.hermes`.

### How Desktop UI tests exercise the generated bundle

Rendered Desktop behavior is tested from source by the Bun suites in `desktop-src/test/*.test.tsx` (`bun run desktop:test`, see [Desktop TypeScript source](#desktop-typescript-source-desktop-src)): Settings page registration and older hosts, the `/factonio` Overview / Decisions / Repositories tabs (ARIA keyboard navigation, deep links, governance alerts, KPI and trend strips, Decision History, the Registered Repositories editor), the docked right-sidebar tab (session scoping, triage tiles, Workstream spine, drawers, Reply in chat, panels and Arenas) and the control-plane flows (Publish PR, reports, design approval, harness audit).

`tests/test_desktop_plugin.py` keeps the checks that need the committed `desktop/plugin.js`: `node --check`, Hermes's official Desktop SDK surface and review lint (`hermes_cli.plugin_validate_desktop`), the zero-build import allowlist and colour-literal-free `STYLES`, the manifest `name` == bundle `id` with `config_schema` intact, and the README capture harness (`tools/capture_readme_media.py`) static targets and React shim parity. It needs no `bun install`.

## CI workflows

Factonio runs two GitHub Actions workflows:

1. **`.github/workflows/ci.yml`** (runs on pushes to `main`, non-draft pull requests, and `workflow_dispatch`):
   - **Lint & manifest:** Runs `compileall`, `uvx ruff check .` and `uvx mypy` (both configured only by `pyproject.toml`), `node --check desktop/plugin.js`, `bun run build:desktop -- --check`, the fast `bun run desktop:*` gates (`typecheck`, `lint`, `arch`, `test`, `health`), and `tools/check_repo_integrity.py`.
   - **README media freshness:** Ensures PRs modifying `desktop/plugin.js`, `desktop-src/` or `tools/capture_readme_media.py` also refresh `docs/images/`, unless the PR carries the `no-visual-change` label.
   - **Test suite on Hermes (shard 1..4/4):** Checks out `NousResearch/hermes-agent` at `HERMES_REF`, syncs with `uv`, and runs all unit and Desktop UI tests across 4 parallel matrix shards (`tools/run_tests.py --shard I/4`), uploading each shard's coverage artifact.
   - **Verify `.factonio/` harness:** Runs in parallel with the test shards (no `needs:`): formal negative controls, the live panel trace, and `hermes factonio harness check --base "$BASE" --run-doctor --run-hooks --parallel-hooks --run-read-only-probes` (every required hook once, concurrently, including differential `desktop-mutation`; `code-health` here uses its static CC floor because no coverage exists yet).
   - **Coverage-backed code health:** After `tests` (`needs: [tests]`), downloads and combines the 4 coverage shards into `coverage.json` (`coverage==7.8.0`), fails closed unless it resolves production files in the checkout, and runs `tools/code_health_check.py --json` with `FACTONIO_COVERAGE_JSON`, `FACTONIO_BASE_REF="$BASE"` and the `max_crap` / `max_clone_percent` / `changed_only` thresholds read from the `code-health` hook in `.factonio/harness.json`.
   - **CI passed:** Single aggregator check required by branch protection on `main`; it needs `lint`, `media`, `tests`, `harness` and `code-health`.
2. **`.github/workflows/hermes-upstream.yml`** (runs daily and on `workflow_dispatch`):
   - Runs the full test suite against `NousResearch/hermes-agent` `main` (or a custom `hermes_ref`) to catch upstream API changes early.

## Regenerating README screenshots and animations

The screenshots and animated GIFs in `docs/images/` are rendered directly from the unmodified `desktop/plugin.js` inside headless Chromium via `tools/capture_readme_media.py`.

Contributors using AI coding agents (Hermes Agent, Codex, Claude Code, etc.) can let their agent handle this automatically via the project-local skill at [`.agents/skills/update-readme-media/SKILL.md`](../.agents/skills/update-readme-media/SKILL.md) (in Hermes, run `hermes skills trust` once inside this Repository to auto-load `.agents/skills/`).

```bash
# Check local Chrome/Chromium and ffmpeg availability (override with CHROME_BIN=/path/to/chrome)
python3 tools/capture_readme_media.py --check-deps

# Preview every harness scene interactively in your browser
python3 tools/capture_readme_media.py --serve-only --port 18432

# Regenerate only affected surfaces and export GIF keyframe PNGs for visual QA
python3 tools/capture_readme_media.py --capture --only sidebar,workflow --qa-dir /tmp/factonio-media-qa

# Or regenerate every PNG screenshot and animated GIF
python3 tools/capture_readme_media.py --capture --only all --qa-dir /tmp/factonio-media-qa
```

Valid `--only` targets: `all`, `dashboard`, `sidebar`, `settings`, `workflow`, `repo-editor`, `architecture`. Always visually inspect the regenerated PNGs and `--qa-dir` keyframes before committing (and delete the temporary `--qa-dir` folder afterward). For non-visual refactors to `desktop-src/` (and the regenerated `desktop/plugin.js`), skip media churn and add the `no-visual-change` label to the PR.
