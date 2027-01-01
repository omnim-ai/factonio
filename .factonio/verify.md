# Verification Harness: omnim-ai/factonio

Black-box playbook for Factonio `[verify:behavior]` cards and humans. Run every stage in order
(Launch -> Doctor -> Drive -> Evidence -> Cleanup) against a fresh checkout of the change under test.
This file describes how to run and observe the software; it is not implementation source.

- Schema: `.factonio/harness.json` (schema_version 4)
- Detected stack: hermes-plugin, github-actions, python, node
- Generated at: 2026-11-28T21:30:15Z from `working tree`

## Launch

Install, build, and start the artifact or CLI in a clean checkout.

```bash
export FACTONIO_VERIFY_HOME="$(mktemp -d)"
mkdir -p "$FACTONIO_VERIFY_HOME/plugins" && ln -s "$PWD" "$FACTONIO_VERIFY_HOME/plugins/factonio"
printf 'plugins:\n  enabled: [factonio]\n' > "$FACTONIO_VERIFY_HOME/config.yaml"
HERMES_HOME="$FACTONIO_VERIFY_HOME" HERMES_KANBAN_DB="$FACTONIO_VERIFY_HOME/kanban.db" hermes factonio --help
```

## Doctor

Prove the environment is ready before driving it (each command must exit 0).

```bash
git --version
python3 --version
python3 -c "import hermes_cli"
node --version
uv --version
uvx --version
bun --version
```

## Drive

Exercise the black-box surfaces: commands, HTTP probes, CLI or UI interactions.

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -W error -m compileall -q .
uvx ruff check .
uvx mypy
node --check desktop/plugin.js
bun run build:desktop -- --check
bun run desktop:typecheck
bun run desktop:lint
bun run desktop:structure
bun run desktop:arch
bun run desktop:test
bun run desktop:health
bun run desktop:mutation -- --all
uv run --with pyyaml python tools/check_repo_integrity.py
uv run --with hypothesis==6.131.9 --with ruamel.yaml==0.18.16 python3 -m unittest tests/property_tests.py -v
python3 tools/code_health_check.py --json
python3 tools/mutation_check.py --all --json
python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --self-trace-panel --json
python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --self-trace-fast-path --json
python3 tools/formal_trace_check.py --spec publish-merge --json
mkdir -p build/factonio && python3 .factonio/structure_check.py --no-base --sarif build/factonio/structure.sarif --json
mkdir -p build/factonio/o11y && python3 tools/emit_self_traces.py --out build/factonio/o11y/spans.json --json
HERMES_HOME="$FACTONIO_VERIFY_HOME" HERMES_KANBAN_DB="$FACTONIO_VERIFY_HOME/kanban.db" hermes factonio harness check "$PWD" --run-doctor --run-hooks --run-read-only-probes --json
HERMES_HOME="$FACTONIO_VERIFY_HOME" HERMES_KANBAN_DB="$FACTONIO_VERIFY_HOME/kanban.db" hermes factonio harness audit "$PWD" --json
HERMES_HOME="$FACTONIO_VERIFY_HOME" HERMES_KANBAN_DB="$FACTONIO_VERIFY_HOME/kanban.db" hermes factonio --json models
HERMES_HOME="$FACTONIO_VERIFY_HOME" HERMES_KANBAN_DB="$FACTONIO_VERIFY_HOME/kanban.db" hermes factonio --json list
```

## Evidence

Capture what proves each behavior.

- Record every command with its exit code and the last lines of stdout/stderr.
- Keep the unittest summary line (`Ran N tests` / `OK`) and any FAIL/ERROR tracebacks.
- Keep the `harness check` JSON (`valid`, `errors`, `hook_results`) and the `harness audit` JSON (`severity`, `drifted`).
- For Desktop UI changes, capture screenshots via tools/capture_readme_media.py --qa-dir into a temp dir.

## Cleanup

Tear down everything Launch and Drive started.

- rm -rf "$FACTONIO_VERIFY_HOME" && unset FACTONIO_VERIFY_HOME
- Remove any temporary checkouts, QA media directories, and scratch kanban databases created during Drive.
- Never point a real ~/.hermes profile's plugins/factonio link at the checkout under test.

### Discovered surfaces

- HTTP routes: `GET /cards`, `GET /doctor`, `GET /metrics`, `GET /metrics/history`, `GET /models`, `GET /repos`, `GET /repos/{slug}`, `GET /repos/{slug}/harness/approval`, `GET /status`, `GET /trail`, `GET /trail/audit`, `GET /trail/{decision_id}`, `GET /v2/decision-host/probes/{probe_id}`, `GET /v2/events`, `GET /v2/inbox`, `GET /v2/inbox/{item_id}`, `GET /v2/insights`, `GET /v2/insights/detail`, `GET /v2/meta/taxonomy`, `GET /v2/policy`, `GET /v2/questions/{question_id}`, `GET /v2/repos`, `GET /v2/repos/{slug}`, `GET /v2/repos/{slug}/harness`, `GET /v2/resources`, `GET /v2/trail`, `GET /v2/work/active`, `GET /v2/work/all`, `GET /v2/work/done-review`, `GET /v2/workstreams`, `GET /v2/workstreams/{workstream}`, `GET /workstreams`, `GET /workstreams/{workstream}/report`, `PATCH /repos/{slug}`, `POST /arenas/evaluate`, `POST /changes/{slug}/{change_id}/refresh-gate`, `POST /land-change`, `POST /panels/evaluate`, `POST /publish-change`, `POST /repos/{slug}/harness/approve`, `POST /repos/{slug}/harness/audit`, `POST /specialists/rerun`, `POST /trail/decisions`, `POST /v2/decide`, `POST /v2/decision-host/probes/{probe_id}/choices`, `POST /v2/decision-host/probes/{probe_id}/reservations`, `POST /v2/inbox/{item_id}/recheck`, `POST /v2/plan/change`, `POST /v2/refresh`, `POST /v2/trail/decisions`, `POST /v2/trail/evidence-draft`, `POST /v2/work/done`, `POST /workstreams/{workstream}/archive`, `POST /workstreams/{workstream}/done`, `POST /workstreams/{workstream}/pause`, `POST /workstreams/{workstream}/resume`, `PUT /v2/resources`
- CLI commands: `add`, `archive`, `arena`, `cache`, `change-gate`, `close-change`, `decide`, `decision-host`, `doctor`, `done`, `eval`, `harness`, `init`, `issues`, `land-change`, `ledger`, `list`, `metrics`, `models`, `panel`, `pause`, `plan`, `publish-change`, `questions`, `remove`, `resources`, `restack-change`, `resume`, `specialists`, `start`, `status`, `telemetry`, `trail`, `update`, `verify`, `worktrees`

## Feature Map

| Feature | Surface | Paths | Verify with |
|---|---|---|---|
| `plugin` | Hermes plugin manifest & registration | `plugin.yaml`, `__init__.py`, `src/factonio/__init__.py` | `PYTHONPATH=src python3 -m unittest tests.test_plugin_registration -v`; Plugin loads in an isolated HERMES_HOME and `hermes factonio --help` lists every subcommand.; `plugin.yaml` declares every `factonio_*` tool, hook, and bundled skill with matching config_schema defaults.; `ORCHESTRATOR_PROMPT_SECTION` stays under 2,900 characters. |
| `setup` | Settings, repo registry & worker profile | `src/factonio/config/**`, `src/factonio/setup/**` | `PYTHONPATH=src python3 -m unittest tests.test_profile_and_models tests.test_dashboard_identity_and_settings tests.test_define_executable_tests -v`; `init` is idempotent, links `plugins/factonio`, and refuses ephemeral link targets unless `--force-link`.; `save_settings` updates `config.yaml` atomically under `settings_lock()` (`flock` + fsynced temp replace).; Policy and retry/model resolvers fail closed on explicit invalid values or corrupt config while inheriting omitted keys. |
| `foundation` | Foundation layer & verification projections | `src/factonio/foundation/**`, `src/factonio/ledger/**`, `src/factonio/verification/__init__.py`, `src/factonio/verification/panel.py`, `src/factonio/verification/panel_parts/**`, `src/factonio/verification/decision_host.py`, `src/factonio/verification/deferred_criteria.py`, `src/factonio/verification/define_outputs.py`, `src/factonio/verification/findings_ledger.py`, `src/factonio/verification/pause.py`, `src/factonio/verification/merge_only.py`, `src/factonio/verification/plan_review.py`, `src/factonio/verification/promise_wait.py`, `src/factonio/verification/review_record.py`, `src/factonio/verification/rounds.py`, `src/factonio/verification/retry_assessment.py`, `src/factonio/verification/retry_charges.py`, `src/factonio/verification/specialist_rerun.py`, `src/factonio/verification/rerun_proof.py`, `src/factonio/verification/review_correction.py`, `src/factonio/verification/use_cases.py`, `src/factonio/verification/definition/**` | `PYTHONPATH=src python3 -m unittest tests.test_foundation_layer tests.test_architecture_invariants tests.test_glossary_read_compat tests.test_ledger tests.test_ledger_storage tests.test_ledger_backups tests.test_review_history -v`; `python3 -S tools/eval_skills.py bloat skills/build --json`; Foundation modules (`vocabulary`, `validators`, `git_cli`, `store_kanban`) and the Pure Core `verification` projections stay acyclic with zero cross-module `_private` imports.; `python3 -S tools/eval_skills.py` runs with stdlib only. |
| `cli` | CLI | `src/factonio/entrypoints/__init__.py`, `src/factonio/entrypoints/commands.py`, `src/factonio/entrypoints/commands_*.py` | `PYTHONPATH=src python3 -m unittest tests.test_cli_and_tools tests.test_declarative_adapters tests.test_metrics_history tests.test_workstream_modes tests.test_recall_and_principles tests.test_unified_trail_recording tests.test_mechanical_verify_gate -v`; Every CLI subcommand exits 0 on `--help` and emits valid JSON under `--json`.; Domain trail recording happens once per action across CLI, tool, and HTTP surfaces. |
| `agent-tools` | Agent tools | `src/factonio/entrypoints/agent_tools.py`, `src/factonio/entrypoints/agent_tools_*.py` | `PYTHONPATH=src python3 -m unittest tests.test_cli_and_tools tests.test_declarative_adapters tests.test_plugin_registration tests.test_workstream_modes tests.test_unified_trail_recording tests.test_define_executable_tests tests.test_mechanical_verify_gate tests.test_orchestrator_unit_guards -v`; Every `factonio_*` tool in `plugin.yaml` `provides_tools` is registered with a matching JSON schema and delegates cleanly to domain functions.; Invalid or unsafe inputs fail closed with `{ok: false}` and zero side effects. |
| `orchestrator` | Workflow card spawning & verification panels | `src/factonio/orchestrator/**` | `PYTHONPATH=src python3 -m unittest tests.test_orchestrator_and_repos tests.test_verify_panel tests.test_workstream_modes tests.test_recall_and_principles tests.test_publish_pr tests.test_verify_harness tests.test_define_executable_tests tests.test_mechanical_verify_gate tests.test_orchestrator_unit_guards tests.test_owner_questions tests.test_promises tests.test_limit_choice tests.test_repair_questions tests.test_repair_start tests.test_plan_choice tests.test_commands_choice tests.test_worker_choice tests.test_owner_commands tests.test_accept_choice tests.test_land_choice tests.test_specialist_choice tests.test_leave_review tests.test_plan_record tests.test_plan_newer tests.test_plan_change tests.test_plan_typed tests.test_define_publication tests.test_build_record tests.test_landed_record tests.test_review_record tests.test_checks_record tests.test_specialist_record tests.test_any_finished_card tests.test_worker_results tests.test_pause_and_done_record tests.test_restack_record tests.test_start_repairs tests.test_private_terms tests.test_each_on_its_own -v`; Information barrier holds across all phases: `define` handoffs (`spec.md` / `acceptance.md`), `design`, `build`, and `verify-code` never leak `holdout/`; `verify-behavior` receives `acceptance.md` (when valid), `holdout/`, and `.factonio/` without source code.; `rigor="high"` panels require >= 2 distinct known vendors and fail closed unless every expected lane passes.; Workstream modes (`feature`, `bug`, `quick`, `refactor`, `perf`, `investigate`) and `publish_policy: ask` preserve their contracts. |
| `arena` | Opt-in arena (competing define/design candidates + judge) | `src/factonio/arena/**` | `PYTHONPATH=src python3 -m unittest tests.test_arena -v`; `arena spawn` fails closed unless candidates span >= 2 distinct known vendor families; `design` arenas stay holdout-blind.; Candidate cards, judge card, and `manifest.json` commit atomically and `evaluate_arena` reads `kanban.db` strictly read-only. |
| `repos` | PR gate, merge, stacked PRs & worktrees | `src/factonio/repos/**`, `src/factonio/adapters/**` | `PYTHONPATH=src python3 -m unittest tests.test_pr_gate_and_git tests.test_stacked_prs tests.test_worktree_audit tests.test_publish_pr tests.test_unified_trail_recording tests.test_repos_facade tests.test_close_archive tests.test_overlap_rebase_policy tests.test_watchdog_metrics_api tests.test_forge_contracts tests.test_publish_once tests.test_publish_asked tests.test_landing_repairs -v`; `pr-gate` queries live GitHub state and classifies blockers in priority tiers (conflicts/drift -> unresolved threads -> CI -> merge gates), respecting `overlap_rebase_policy`.; `merge_pr`, `publish_pr`, `restack_pr`, `close_pr`, and `archive_workstream` verify exact `head_sha` / preconditions and fail closed with trail entries.; `add_repo` inherits an existing `max_retries`, else `max_fix_rounds`, else the strict global Retry default (persisted as `max_fix_rounds`); an invalid `max_retries` / default or unreadable `config.yaml` raises before any write (tests.test_watchdog_metrics_api) |
| `harness` | Repo-local verification harness | `src/factonio/harness/**` | `PYTHONPATH=src python3 -m unittest tests.test_verify_harness tests.test_harness_gates_and_baselines tests.test_code_health_and_profiles tests.test_mutation_and_sensitivity tests.test_unified_trail_recording -v`; `harness check --run-doctor --run-hooks --run-read-only-probes --json` exits 0 with `valid: true` and catches gate loosening, dead globs, and malformed manifests.; `harness audit --json` is strictly read-only (no `.git/index` mutation), reports structural drift fail-closed, and treats `stale_features` as advisory.; `harness run-mechanical-checks` runs only the deterministic Repository checks and never executes any file under the hidden scenario directory. |
| `formal-verification` | Formal model checking, JSONL boundary traces & earned fast paths | `src/factonio/verification/formal.py`, `src/factonio/verification/formal_parts/**`, `src/factonio/verification/land_gate.py`, `src/factonio/verification/delivery_target.py`, `tools/formal_trace_check.py` | `PYTHONPATH=src python3 -m unittest tests.test_formal_verification tests.test_mechanical_verify_gate -v`; `python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --self-trace-panel --json`; `python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --self-trace-fast-path --json`; `python3 tools/formal_trace_check.py --spec publish-merge --json` |
| `cli-readonly` | Read-only CLI queries (read-only) | `src/factonio/entrypoints/commands.py`, `src/factonio/entrypoints/commands_*.py`, `src/factonio/harness/**`, `src/factonio/trail/**` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; mkdir -p "$d/plugins" "$d/tmp" && ln -s "$PWD" "$d/plugins/factonio" && printf "plugins:\n  enabled: [factonio]\n" > "$d/config.yaml" && TMPDIR="$d/tmp" HERMES_HOME="$d" HERMES_KANBAN_DB="$d/kanban.db" hermes factonio status --json'`; `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; mkdir -p "$d/plugins" "$d/tmp" && ln -s "$PWD" "$d/plugins/factonio" && printf "plugins:\n  enabled: [factonio]\n" > "$d/config.yaml" && TMPDIR="$d/tmp" HERMES_HOME="$d" HERMES_KANBAN_DB="$d/kanban.db" hermes factonio harness audit . --base HEAD --json'`; `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; mkdir -p "$d/plugins" "$d/tmp" && ln -s "$PWD" "$d/plugins/factonio" && printf "plugins:\n  enabled: [factonio]\n" > "$d/config.yaml" && TMPDIR="$d/tmp" HERMES_HOME="$d" HERMES_KANBAN_DB="$d/kanban.db" hermes factonio trail --recall --repo omnim-ai/factonio --json'`; `status --json`, `harness audit . --base HEAD --json`, and `trail --recall --repo omnim-ai/factonio --json` are pure read-only queries that never mutate the repo, git index, or tracked files. |
| `issue-intake` | GitHub Issues intake & verify-existing-fix | `src/factonio/repos/issues.py` | `PYTHONPATH=src python3 -m unittest tests.test_issue_intake -v`; `issues <repo> --json` triages open issues read-only, prioritizes stop-the-line labels, enforces allow/deny/dedup rules, and fails closed on unreadable `kanban.db`. |
| `eval` | Blind skill & model eval harness | `src/factonio/evals/**`, `tools/eval_skills.py` | `PYTHONPATH=src python3 -m unittest tests.test_eval_skills -v`; `python3 -S tools/eval_skills.py bloat skills/build --json`; `eval ab` blinds candidate identities, models, vendors, card IDs, and home paths deterministically by seed.; `audit_barrier_leaks` fails closed on `holdout/` leaks in build/design/verify-code and source/diff reads in verify-behavior. |
| `observability` | Decision trail, metrics & watchdog | `src/factonio/trail/**`, `src/factonio/metrics/**`, `src/factonio/runtime/__init__.py`, `src/factonio/runtime/otlp_sinks.py`, `src/factonio/runtime/watchdog.py` | `PYTHONPATH=src python3 -m unittest tests.test_trail tests.test_watchdog_liveness tests.test_watchdog_metrics_api tests.test_metrics_history tests.test_recall_and_principles tests.test_mechanical_verify_gate -v`; `trail.db` records append-only decisions and metric snapshots; `trail --audit` flags unclosed escalations and gate loosening.; Watchdog ticks flag silent/blocked cards and deterministic verify receipts bind strictly to `(repo_slug, target, head_sha)`.; `thread_cards` adds per-card `unit` / `retries` and per-workstream `max_retries`, read-only `closed` / `closed_reason` and stamped-Unit `units` retry summaries (archived cards included; unreadable `kanban.db` -> `closed: false`, `units: {}`); `compute_metrics` `rework` counts repeat Build cards on one `(tenant, unit)` as Retries with additive `units_total` / `units_with_retries` / `total_retries` / `avg_retries_per_unit` / `avg_executions_per_unit`; the watchdog flags a blocked Unit-stamped Build card `fix_cap_reached` on its Unit's unified retries (tests.test_watchdog_metrics_api, tests.test_watchdog_liveness) |
| `summaries` | Opt-in summary names & attention summaries | `src/factonio/summaries/**`, `src/factonio/runtime/summary_hooks.py` | `PYTHONPATH=src python3 -m unittest tests.test_summaries tests.test_summary_triggers tests.test_mutation_hardening_core tests.test_architecture_invariants -v`; With `factonio_summary` unset (`source: "off"`) nothing is enqueued, no LLM call is made and `summaries.db` is never created; readers open `summaries.db` `?mode=ro` and fail closed to `{}` on a missing, directory or corrupt file.; Model output is accepted only as strict JSON within the 55 / 80 / 320 character limits, single-line, holdout-free and prefix-free, re-checked again at read time; failed rows retry twice with backoff, then stay `failed` (tests.test_summaries).; Lifecycle triggers, the `kanban_task_blocked` / `kanban_task_completed` / `on_kanban_worker_exited` / dispatch-tick hooks and Watchdog alert rewriting enqueue or call only while the slot is configured, never raise, and keep `raw_reason` beside the plain-English alert (tests.test_summary_triggers). |
| `dashboard-api` | HTTP API | `dashboard/**`, `src/factonio/projections/**`, `src/factonio/runtime/decision_host.py` | `PYTHONPATH=src python3 -m unittest tests.test_watchdog_metrics_api tests.test_orchestrator_and_repos tests.test_metrics_history tests.test_dashboard_identity_and_settings tests.test_unified_trail_recording tests.test_question_card -v`; All `/api/plugins/factonio/*` read routes stay read-only and barrier-scrubbed; write routes (`PATCH /repos/{slug}`, `POST /publish-pr`, `POST /merge-pr`, `POST /workstreams/{workstream}/archive`, `POST /trail/decisions`) validate inputs fail-closed.; `GET /repos` resolves `max_fix_rounds` via `max_retries` > `max_fix_rounds` > `default_max_retries` > `default_max_fix_rounds` > 3 (`null` when invalid or `config.yaml` is corrupt); `POST /trail/decisions` accepts the exact phase `build`, stored as `implement` (tests.test_watchdog_metrics_api) |
| `desktop-ui` | Desktop UI | `desktop/**`, `src/desktop/**`, `tools/desktop/**`, `.oxlintrc.json`, `.dependency-cruiser.cjs`, `stryker.config.mjs` | `node --check desktop/plugin.js`; `PYTHONPATH=src python3 -m unittest tests.test_desktop_plugin -v`; `bun run desktop:lint`; `bun run desktop:structure` |
| `skills` | Bundled skills | `skills/**` | `uv run --with pyyaml python tools/check_repo_integrity.py`; Every bundled `SKILL.md` has valid frontmatter, stays within the skill bloat budget, and enforces the `holdout/` information barrier and verification contracts.; verify-code carries `### Mechanical Verification Receipt: No Duplicate Deterministic Work` (no full suite / `ruff` / `mypy` / `compileall` / `code_health` / `mutation` / `property_test` / `formal_spec` re-runs on a receipt pinned to the exact `head_sha`; targeted repros only) and a `.factonio/formal/` audit inside Gate-Integrity item 10; verify-behavior carries `## Exploratory Checks Only When Mechanical Verification Receipt Present`; orchestrator section 4 runs Mechanical Verification (zero-LLM Harness + Formal Check + `gate_verify_on_ci` CI pre-gate, `mechanical_verify` receipt, fail-fast) before AI Verification; every SKILL.md stays <= 3,300 tokens (tests.test_eval_skills, tests.test_plugin_registration) |
| `repo-tooling` | Repo tooling, docs & CI | `tools/**`, `docs/**`, `.github/**`, `*.md`, `pyproject.toml` | `uv run --with pyyaml python tools/check_repo_integrity.py`; `uvx ruff check .`; `uvx mypy`; `mkdir -p build/factonio && python3 .factonio/structure_check.py --no-base --sarif build/factonio/structure.sarif --json` |
| `tests` | Tests | `tests/**` | `PYTHONPATH=src python3 -m unittest discover -s tests -v`; Full unittest suite passes in isolated `HERMES_HOME` from any checkout or worktree path.; tests.test_eval_skills.TestSkillContractRubric and tests.test_plugin_registration pin the Mechanical Verification no-rerun, Exploratory-Checks-only and `.factonio/formal/` gate-integrity skill contracts, the orchestrator two-stage flow and `gate_verify_on_ci` matrix in references, the prompt's Mechanical Verification mention under 2,900 chars, and the 3,300-token soft budget for every bundled SKILL.md |

## Hooks

Repo-defined checks (`static_check`, `architecture`, `code_health`, `property_test`, `mutation`, `formal_spec`, `visual_diff`, `o11y_check`, `flag_audit`, `custom`). Required hook failures reject; optional ones are disclosed limits; a stale required `formal_spec` fails closed.

- **compileall** (`static_check`, required): `python3 -W error -m compileall -q .`
- **ruff-static** (`static_check`, required): `uvx ruff check .`
- **mypy-core** (`static_check`, required): `uvx mypy`
- **python-file-structure** (`static_check`, required): `mkdir -p build/factonio && python3 .factonio/structure_check.py --no-base --sarif build/factonio/structure.sarif` [report: `{"parser":"sarif","path":"build/factonio/structure.sarif"}`]
- **architecture-invariants** (`architecture`, required): `python3 -m unittest tests/test_architecture_invariants.py -v`
- **property-tests** (`property_test`, required): `uv run --with hypothesis==6.131.9 --with ruamel.yaml==0.18.16 python3 -m unittest tests/property_tests.py -v`
- **code-health** (`code_health`, required): `python3 tools/code_health_check.py` [max_crap: `10`; max_clone_percent: `5`; changed_only: `true`]
- **mutation-core** (`mutation`, required): `python3 tools/mutation_check.py` [changed_only: `true`; manifest_path: `.factonio/mutation_manifest.json`; min_kill_rate: `80`; max_mutants: `64`]
- **panel-consensus-formal** (`formal_spec`, required): `python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --self-trace-panel --json` [covers: `src/factonio/verification/panel.py`, `src/factonio/verification/panel_parts/**`; sync_commit: `ed993143bc875febbd8ac3f799151852dd2164ac`; bounds: `<= 4 lanes over vendors openai/anthropic/google/unknown; lanes are complete (done + pass/reject/inconclusive) or pending (running, no verdict) and may resolve; quint run --backend typescript --max-samples 500 --max-steps 8 --seed 42`; mutation_proof: `python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --spec .factonio/formal/panel_consensus_broken.qnt --module panel_consensus_broken --json`; trace_config: `.factonio/formal/panel_consensus_trace.json`; covered_sha256: `19506ea26321f269dc09b62ea420cd1c1127aa4f6e4d403732010a8185aaedb4`]
- **fast-path-formal** (`formal_spec`, required): `python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --self-trace-fast-path --json` [covers: `src/factonio/verification/formal.py`, `src/factonio/verification/formal_parts/**`; sync_commit: `0c057c5c4d27b45247d094b6910715192972ba04`; bounds: `<= 4 hooks (architecture/property_test/mutation/formal_spec/static_check; pass/fail/missing/duplicate); rigor standard/high/bogus; files none/pure_core/uncovered/high_risk; Mechanical Checks not_run/not_clean/subflag_bad/passed; holdouts unclassified/has_holdouts/none; quint run --backend typescript --max-samples 500 --max-steps 12 --seed 42`; mutation_proof: `python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --spec .factonio/formal/fast_path_broken.qnt --module fast_path_broken --json`; trace_config: `.factonio/formal/fast_path_trace.json`; covered_sha256: `05bf28a16064b72453b989bff8a0b0c6d2dcf1037f4ddff4f79028e8a0e3f56c`]
- **publish-merge-formal** (`formal_spec`, required): `python3 tools/formal_trace_check.py --spec publish-merge --json` [covers: `src/factonio/verification/land_gate.py`; sync_commit: `001f4c5e5c5fbefe4296836ba3f50a42dcdb1d00`; bounds: `Merge Gate CI green/pending/failing/error x conflict; head exact/stale; Verify verdict pass/countersigned/untracked/missing/pending/reject/inconclusive/stale_head; rigor standard/high/bogus x Panel consensus pass/reject/inconclusive/pending/none; merge and publish policy auto/ask/bogus; land and publish approval none/exact_head/stale_head; local verification true/false; quint run --backend typescript --max-samples 500 --max-steps 12 --seed 42`; mutation_proof: `python3 tools/formal_trace_check.py --config .factonio/formal/publish_merge_trace.json --spec .factonio/formal/publish_merge_broken.qnt --module publish_merge_broken --json`; trace_config: `.factonio/formal/publish_merge_trace.json`; covered_sha256: `d6419e83856423b8d3e178e128dc215fbcaca61e970331556212b31f93c353d2`]
- **desktop-syntax** (`static_check`, required): `node --check desktop/plugin.js`
- **desktop-bundle-freshness** (`static_check`, required): `bun run build:desktop -- --check`
- **desktop-typecheck** (`static_check`, required): `bun run desktop:typecheck`
- **repo-integrity** (`static_check`, required): `uv run --with pyyaml python tools/check_repo_integrity.py`
- **skill-bloat** (`static_check`, required): `python3 tools/eval_skills.py bloat skills --fail-on-over-budget`
- **desktop-lint** (`static_check`, required): `bun run desktop:lint`
- **desktop-structure** (`static_check`, required): `bun run desktop:structure` [report: `{"parser":"sarif","path":"build/factonio/structure-js.sarif"}`]
- **desktop-arch** (`architecture`, required): `bun run desktop:arch`
- **desktop-property-tests** (`property_test`, required): `bun run desktop:test`
- **desktop-code-health** (`code_health`, required): `bun run desktop:health` [max_clone_percent: `5`]
- **desktop-mutation** (`mutation`, required): `bun run desktop:mutation` [changed_only: `true`; min_kill_rate: `80`]
- **o11y-traces** (`o11y_check`, required): `mkdir -p build/factonio/o11y && python3 tools/emit_self_traces.py --out build/factonio/o11y/spans.json` [report: `{"parser":"otel_traces","path":"build/factonio/o11y/spans.json","required_attributes":["service.name","factonio.phase"]}`]
- **tests-python** (`custom`, required): `python3 tools/run_tests.py tests.test_foundation_layer tests.test_report_parser_contracts tests.test_harness_schema_v4_core tests.test_starter_helpers`
