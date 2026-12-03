# Verification Harness: omnim-ai/factonio

Black-box playbook for Factonio `[verify:blackbox]` cards and humans. Run every stage in order
(Launch -> Doctor -> Drive -> Evidence -> Cleanup) against a fresh checkout of the change under test.
This file describes how to run and observe the software; it is not implementation source.

- Schema: `.factonio/harness.json` (schema_version 2)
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
sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest discover -s tests -v'
python3 -W error -m compileall -q .
uvx ruff check .
uvx mypy
node --check desktop/plugin.js
bun run build:desktop -- --check
bun run desktop:typecheck
bun run desktop:lint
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

- HTTP routes: `GET /cards`, `GET /doctor`, `GET /metrics`, `GET /metrics/history`, `GET /models`, `GET /repos`, `GET /repos/{slug}`, `GET /repos/{slug}/harness/approval`, `GET /status`, `GET /trail`, `GET /trail/audit`, `GET /trail/{decision_id}`, `GET /workstreams/{workstream}/report`, `PATCH /repos/{slug}`, `POST /arenas/evaluate`, `POST /merge-pr`, `POST /panels/evaluate`, `POST /publish-pr`, `POST /repos/{slug}/harness/approve`, `POST /repos/{slug}/harness/audit`, `POST /trail/decisions`, `POST /workstreams/{workstream}/archive`
- CLI commands: `add`, `archive`, `arena`, `close-pr`, `doctor`, `eval`, `harness`, `init`, `issues`, `list`, `merge-pr`, `metrics`, `models`, `panel`, `pr-gate`, `publish-pr`, `remove`, `restack`, `start`, `status`, `trail`, `update`, `verify`, `worktrees`

## Feature Map

| Feature | Surface | Paths | Verify with |
|---|---|---|---|
| `plugin` | Hermes plugin manifest & registration | `plugin.yaml`, `__init__.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_plugin_registration -v'`; Plugin loads in an isolated HERMES_HOME and `hermes factonio --help` lists every subcommand.; `plugin.yaml` declares every `factonio_*` tool, hook, and bundled skill with matching config_schema defaults.; `ORCHESTRATOR_PROMPT_SECTION` stays under 2,900 characters. |
| `setup` | Settings, repo registry & worker profile | `config.py`, `profile_setup.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_profile_and_models tests.test_dashboard_identity_and_settings tests.test_define_executable_tests -v'`; `init` is idempotent, links `plugins/factonio`, and refuses ephemeral link targets unless `--force-link`.; `save_settings` updates `config.yaml` atomically under `settings_lock()` (`flock` + fsynced temp replace).; Policy and retry/model resolvers fail closed on explicit invalid values or corrupt config while inheriting omitted keys. |
| `foundation` | Foundation layer & verification projections | `vocabulary.py`, `validators.py`, `git_cli.py`, `store_kanban.py`, `verification.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_foundation_layer tests.test_architecture_invariants tests.test_glossary_read_compat -v'`; `python3 -S tools/eval_skills.py bloat skills/build --json`; Foundation modules (`vocabulary`, `validators`, `git_cli`, `store_kanban`) and the Pure Core `verification` projections stay acyclic with zero cross-module `_private` imports.; `python3 -S tools/eval_skills.py` runs with stdlib only. |
| `cli` | CLI | `commands.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_cli_and_tools tests.test_declarative_adapters tests.test_metrics_history tests.test_workstream_modes tests.test_recall_and_principles tests.test_unified_trail_recording tests.test_mechanical_verify_gate -v'`; Every CLI subcommand exits 0 on `--help` and emits valid JSON under `--json`.; Domain trail recording happens once per action across CLI, tool, and HTTP surfaces. |
| `agent-tools` | Agent tools | `agent_tools.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_cli_and_tools tests.test_declarative_adapters tests.test_plugin_registration tests.test_workstream_modes tests.test_unified_trail_recording tests.test_define_executable_tests tests.test_mechanical_verify_gate -v'`; Every `factonio_*` tool in `plugin.yaml` `provides_tools` is registered with a matching JSON schema and delegates cleanly to domain functions.; Invalid or unsafe inputs fail closed with `{ok: false}` and zero side effects. |
| `orchestrator` | Workflow card spawning & verification panels | `orchestrator/**` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_orchestrator_and_repos tests.test_verify_panel tests.test_workstream_modes tests.test_recall_and_principles tests.test_publish_pr tests.test_verify_harness tests.test_define_executable_tests tests.test_mechanical_verify_gate -v'`; Information barrier holds across all phases: `define` handoffs (`spec.md` / `acceptance.md`), `design`, `build`, and `verify-code` never leak `holdout/`; `verify-behavior` receives `acceptance.md` (when valid), `holdout/`, and `.factonio/` without source code.; `rigor="high"` panels require >= 2 distinct known vendors and fail closed unless every expected lane passes.; Workstream modes (`feature`, `bug`, `quick`, `refactor`, `perf`, `investigate`) and `publish_policy: ask` preserve their contracts. |
| `arena` | Opt-in arena (competing define/design candidates + judge) | `arena.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_arena -v'`; `arena spawn` fails closed unless candidates span >= 2 distinct known vendor families; `design` arenas stay holdout-blind.; Candidate cards, judge card, and `manifest.json` commit atomically and `evaluate_arena` reads `kanban.db` strictly read-only. |
| `repos` | PR gate, merge, stacked PRs & worktrees | `repos/**` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_pr_gate_and_git tests.test_stacked_prs tests.test_worktree_audit tests.test_publish_pr tests.test_unified_trail_recording tests.test_repos_facade tests.test_close_archive tests.test_overlap_rebase_policy -v'`; `pr-gate` queries live GitHub state and classifies blockers in priority tiers (conflicts/drift -> unresolved threads -> CI -> merge gates), respecting `overlap_rebase_policy`.; `merge_pr`, `publish_pr`, `restack_pr`, `close_pr`, and `archive_workstream` verify exact `head_sha` / preconditions and fail closed with trail entries. |
| `harness` | Repo-local verification harness | `harness/**`, `harness_profiles.py`, `templates/**` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_verify_harness tests.test_harness_gates_and_baselines tests.test_code_health_and_profiles tests.test_mutation_and_sensitivity tests.test_unified_trail_recording -v'`; `harness check --run-doctor --run-hooks --run-read-only-probes --json` exits 0 with `valid: true` and catches gate loosening, dead globs, and malformed manifests.; `harness audit --json` is strictly read-only (no `.git/index` mutation), reports structural drift fail-closed, and treats `stale_features` as advisory.; `harness run-mechanical-checks` runs only the deterministic Repository checks and never executes any file under the hidden scenario directory. |
| `formal-verification` | Formal model checking, JSONL boundary traces & earned fast paths | `formal_verification.py`, `tools/formal_trace_check.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_formal_verification tests.test_mechanical_verify_gate -v'`; `python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --self-trace-panel --json`; `python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --self-trace-fast-path --json`; Quint formal specs under `.factonio/formal/` (`panel_consensus.qnt`, `panel_consensus_broken.qnt`, `panel_consensus_trace.json`, `panel_consensus_invalid_trace.jsonl`, `fast_path.qnt`, `fast_path_broken.qnt`, `fast_path_trace.json`, `fast_path_invalid_trace.jsonl`) pass model checks, broken-variant negative controls, and live JSONL trace replay. |
| `cli-readonly` | Read-only CLI queries (read-only) | `commands.py`, `harness/**`, `trail/**` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; mkdir -p "$d/plugins" "$d/tmp" && ln -s "$PWD" "$d/plugins/factonio" && printf "plugins:\n  enabled: [factonio]\n" > "$d/config.yaml" && TMPDIR="$d/tmp" HERMES_HOME="$d" HERMES_KANBAN_DB="$d/kanban.db" hermes factonio status --json'`; `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; mkdir -p "$d/plugins" "$d/tmp" && ln -s "$PWD" "$d/plugins/factonio" && printf "plugins:\n  enabled: [factonio]\n" > "$d/config.yaml" && TMPDIR="$d/tmp" HERMES_HOME="$d" HERMES_KANBAN_DB="$d/kanban.db" hermes factonio harness audit . --base HEAD --json'`; `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; mkdir -p "$d/plugins" "$d/tmp" && ln -s "$PWD" "$d/plugins/factonio" && printf "plugins:\n  enabled: [factonio]\n" > "$d/config.yaml" && TMPDIR="$d/tmp" HERMES_HOME="$d" HERMES_KANBAN_DB="$d/kanban.db" hermes factonio trail --recall --repo omnim-ai/factonio --json'`; `status --json`, `harness audit . --base HEAD --json`, and `trail --recall --repo omnim-ai/factonio --json` are pure read-only queries that never mutate the repo, git index, or tracked files. |
| `issue-intake` | GitHub Issues intake & verify-existing-fix | `issues.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_issue_intake -v'`; `issues <repo> --json` triages open issues read-only, prioritizes stop-the-line labels, enforces allow/deny/dedup rules, and fails closed on unreadable `kanban.db`. |
| `eval` | Blind skill & model eval harness | `eval_skills.py`, `tools/eval_skills.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_eval_skills -v'`; `python3 -S tools/eval_skills.py bloat skills/build --json`; `eval ab` blinds candidate identities, models, vendors, card IDs, and home paths deterministically by seed.; `audit_barrier_leaks` fails closed on `holdout/` leaks in build/design/verify-code and source/diff reads in verify-behavior. |
| `observability` | Decision trail, metrics & watchdog | `trail/**`, `metrics/**`, `watchdog.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_trail tests.test_watchdog_liveness tests.test_watchdog_metrics_api tests.test_metrics_history tests.test_recall_and_principles tests.test_mechanical_verify_gate -v'`; `trail.db` records append-only decisions and metric snapshots; `trail --audit` flags unclosed escalations and gate loosening.; Watchdog ticks flag silent/blocked cards and deterministic verify receipts bind strictly to `(repo_slug, target, head_sha)`. |
| `summaries` | Opt-in summary names & attention summaries | `summaries/**`, `summary_hooks.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_summaries tests.test_summary_triggers tests.test_mutation_hardening_core tests.test_architecture_invariants -v'`; With `factonio_summary` unset (`source: "off"`) nothing is enqueued, no LLM call is made and `summaries.db` is never created; readers open `summaries.db` `?mode=ro` and fail closed to `{}` on a missing, directory or corrupt file. |
| `dashboard-api` | HTTP API | `dashboard/**` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_watchdog_metrics_api tests.test_orchestrator_and_repos tests.test_metrics_history tests.test_dashboard_identity_and_settings tests.test_unified_trail_recording -v'`; All `/api/plugins/factonio/*` read routes stay read-only and barrier-scrubbed; write routes (`PATCH /repos/{slug}`, `POST /publish-pr`, `POST /merge-pr`, `POST /workstreams/{workstream}/archive`, `POST /trail/decisions`) validate inputs fail-closed. |
| `desktop-ui` | Desktop UI | `desktop/**`, `desktop-src/**`, `scripts/**`, `.oxlintrc.json`, `.dependency-cruiser.cjs`, `stryker.config.mjs` | `node --check desktop/plugin.js`; `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_desktop_plugin -v'`; `bun run desktop:lint`; `bun run desktop:arch`; `bun run desktop:test` |
| `skills` | Bundled & contributor skills | `skills/**`, `.agents/skills/**` | `uv run --with pyyaml python tools/check_repo_integrity.py`; Every bundled `SKILL.md` has valid frontmatter, stays within the skill bloat budget, and enforces the `holdout/` information barrier and verification contracts. |
| `repo-tooling` | Repo tooling, docs & CI | `tools/**`, `docs/**`, `.github/**`, `*.md`, `pyproject.toml` | `uv run --with pyyaml python tools/check_repo_integrity.py`; `uvx ruff check .`; `uvx mypy`; `tools/check_repo_integrity.py`, `ruff`, and `mypy` pass across the repository, including local Markdown links under `docs/`. |
| `tests` | Tests | `tests/**` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest discover -s tests -v'`; Full unittest suite passes in isolated `HERMES_HOME` from any checkout or worktree path. |

## Hooks

Repo-defined checks (`static_check`, `architecture`, `code_health`, `property_test`, `mutation`, `formal_spec`, `visual_diff`, `custom`). Required hook failures reject; optional ones are disclosed limits; a stale required `formal_spec` fails closed.

- **compileall** (`static_check`, required): `python3 -W error -m compileall -q .`
- **ruff-static** (`static_check`, required): `uvx ruff check .`
- **mypy-core** (`static_check`, required): `uvx mypy`
- **architecture-invariants** (`architecture`, required): `python3 -m unittest tests/test_architecture_invariants.py -v`
- **property-tests** (`property_test`, required): `uv run --with hypothesis==6.131.9 --with ruamel.yaml==0.18.16 python3 -m unittest tests/property_tests.py -v`
- **code-health** (`code_health`, required): `python3 tools/code_health_check.py` [max_crap: `10`; max_clone_percent: `5`; changed_only: `true`]
- **mutation-core** (`mutation`, required): `python3 tools/mutation_check.py` [changed_only: `true`; manifest_path: `.factonio/mutation_manifest.json`; min_kill_rate: `80`; max_mutants: `60`]
- **panel-consensus-formal** (`formal_spec`, required): `python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --self-trace-panel --json` [covers: `verification.py`; sync_commit: `7f62fd82e86f267a81b09a2b1b0784ce5655a29b`; bounds: `<= 4 lanes over vendors openai/anthropic/google/unknown; lanes are complete (done + pass/reject/inconclusive) or pending (running, no verdict) and may resolve; quint run --backend typescript --max-samples 500 --max-steps 8 --seed 42`; mutation_proof: `python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --spec .factonio/formal/panel_consensus_broken.qnt --module panel_consensus_broken --json`; trace_config: `.factonio/formal/panel_consensus_trace.json`]
- **fast-path-formal** (`formal_spec`, required): `python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --self-trace-fast-path --json` [covers: `formal_verification.py`; sync_commit: `c99022fff97958e2cbb5fd5e51fd870a9931e7ef`; bounds: `<= 4 hooks (architecture/property_test/mutation/formal_spec/static_check; pass/fail/missing/duplicate); rigor standard/high/bogus; files none/pure_core/uncovered/high_risk; Mechanical Checks not_run/not_clean/subflag_bad/passed; holdouts unclassified/has_holdouts/none; quint run --backend typescript --max-samples 500 --max-steps 12 --seed 42`; mutation_proof: `python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --spec .factonio/formal/fast_path_broken.qnt --module fast_path_broken --json`; trace_config: `.factonio/formal/fast_path_trace.json`]
- **desktop-syntax** (`static_check`, required): `node --check desktop/plugin.js`
- **desktop-bundle-freshness** (`static_check`, required): `bun run build:desktop -- --check`
- **desktop-typecheck** (`static_check`, required): `bun run desktop:typecheck`
- **repo-integrity** (`static_check`, required): `uv run --with pyyaml python tools/check_repo_integrity.py`
- **skill-bloat** (`static_check`, required): `python3 tools/eval_skills.py bloat skills --fail-on-over-budget`
- **desktop-lint** (`static_check`, required): `bun run desktop:lint`
- **desktop-arch** (`architecture`, required): `bun run desktop:arch`
- **desktop-property-tests** (`property_test`, required): `bun run desktop:test`
- **desktop-code-health** (`code_health`, required): `bun run desktop:health` [max_clone_percent: `5`]
- **desktop-mutation** (`mutation`, required): `bun run desktop:mutation` [changed_only: `true`; min_kill_rate: `80`]
