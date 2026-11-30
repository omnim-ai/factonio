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
uv run --with hypothesis==6.131.9 python3 -m unittest tests/property_tests.py -v
python3 tools/code_health_check.py --json
python3 tools/mutation_check.py --all --json
python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --self-trace-panel --json
python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --self-trace-fast-path --json
HERMES_HOME="$FACTONIO_VERIFY_HOME" HERMES_KANBAN_DB="$FACTONIO_VERIFY_HOME/kanban.db" hermes factonio harness check "$PWD" --run-doctor --run-hooks --run-cqs --json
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

- HTTP routes: `GET /cards`, `GET /doctor`, `GET /metrics`, `GET /metrics/history`, `GET /models`, `GET /repos`, `GET /status`, `GET /trail`, `GET /trail/audit`, `GET /trail/{decision_id}`, `GET /workstreams/{tenant}/report`, `PATCH /repos/{slug}`, `POST /arenas/evaluate`, `POST /panels/evaluate`, `POST /publish-pr`, `POST /repos/{slug}/harness/audit`, `POST /trail/decisions`, `POST /workstreams/{tenant}/archive`
- CLI commands: `add`, `archive`, `arena`, `close-pr`, `doctor`, `eval`, `harness`, `init`, `issues`, `list`, `metrics`, `models`, `panel`, `pr-gate`, `publish-pr`, `remove`, `restack`, `start`, `status`, `trail`, `update`, `worktrees`

## Feature Map

| Feature | Surface | Paths | Verify with |
|---|---|---|---|
| `plugin` | Hermes plugin manifest & registration | `plugin.yaml`, `__init__.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_plugin_registration -v'`; Plugin loads in an isolated HERMES_HOME and `hermes factonio --help` lists every subcommand; plugin.yaml declares every factonio_* tool and bundled skill; harness-audit blueprint pairs `harness audit` with a live `harness check --run-doctor --run-hooks` and the doc_drift / harness_gap / product_regression rubric |
| `setup` | Settings, repo registry & worker profile | `config.py`, `profile_setup.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_profile_and_models tests.test_dashboard_identity_and_settings tests.test_define_executable_tests -v'`; `init` is idempotent and links plugins/factonio to the checkout; `init` refuses an ephemeral (.worktrees/, kanban/workspaces/, cache/scratch/) link target on a persistent profile unless --force-link; `doctor` warns when a persistent worker plugin link points into an ephemeral path |
| `foundation` | Layer 0 foundation & verification projections | `vocabulary.py`, `validators.py`, `git_cli.py`, `store_kanban.py`, `verification.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_foundation_layer tests.test_architecture_invariants tests.test_glossary_read_compat -v'`; `python3 -S tools/eval_skills.py bloat skills/implement --json`; `vocabulary`, `validators`, `git_cli` and `store_kanban` import only the stdlib and each other (`vocabulary` <- `validators` / `store_kanban`), so `python3 -S tools/eval_skills.py` still runs without site-packages or Hermes; The combined (top-level + lazy) internal import graph has zero cycles and no module imports another module's `_private` names (tests.test_architecture_invariants) |
| `cli` | CLI | `commands.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_cli_and_tools tests.test_declarative_adapters tests.test_metrics_history tests.test_workstream_modes tests.test_recall_and_principles tests.test_unified_trail_recording -v'`; `add` subcommand runs and exits 0 with --help; `arena` subcommand runs and exits 0 with --help; `doctor` subcommand runs and exits 0 with --help |
| `agent-tools` | Agent tools | `agent_tools.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_cli_and_tools tests.test_declarative_adapters tests.test_plugin_registration tests.test_workstream_modes tests.test_unified_trail_recording tests.test_define_executable_tests -v'`; Every factonio_* tool in plugin.yaml provides_tools is registered with a JSON schema; factonio_bootstrap_verify accepts prove (init) and base_ref (check/audit); Refused merge/gate trail rows never carry override hints (allow_stacked_merge) in why; only real overrides read as gate_loosening in trail --audit (tests.test_pr_gate_hardening.TestMergeTrailAudit) |
| `orchestrator` | Workflow card spawning & verification panels | `orchestrator.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_orchestrator_and_repos tests.test_verify_panel tests.test_workstream_modes tests.test_recall_and_principles tests.test_local_publish_gate tests.test_verify_harness tests.test_define_executable_tests -v'`; Black-box cards receive holdout/ and the `## Repo Verification Harness` playbook; Implementation cards (spawn_implementation_card and direct skip_define / quick cards) receive only the holdout-free `## Repo Verification Contract` (verify.md / harness.json paths, declared hooks, formal_spec covers + .factonio/formal/ model and trace_config, `harness check . --run-doctor --run-hooks --run-cqs --json` and `harness audit . --json`) when `.factonio/` is present, dropping malformed or holdout-referencing values fail closed; Diff cards receive neither; Spec-writing Definition cards name `acceptance.md` (additive acceptance_path) and every `[verify:blackbox]` card (standard, rigor=high panels, PR and local-branch targets) reads it instead of `spec.md` when it is a regular non-symlink file with non-blank UTF-8 text, falling back to the byte-identical `spec.md` card and unchanged result keys when it is absent, empty, symlinked or unreadable; implement and diff cards keep `spec.md`; rigor=high panels fail closed unless every expected lane passes |
| `arena` | Opt-in arena (competing define/design candidates + judge) | `arena.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_arena -v'`; `arena spawn` fails closed (exit 1, zero Kanban cards) unless candidates span >= 2 distinct known vendor families; `--strict-cross-vendor` rejects an overlapping or unknown judge before any card exists; Each candidate writes only to runs/<tenant>/arena/<arena_id>/candidates/<slot>/; design candidates and the design judge never receive a holdout/ path; The judge card depends on every candidate (parents) and is told to hand-graft the canonical artifact citing each candidate's strengths and risks and log arena_synthesis |
| `repos` | PR gate, merge, stacked PRs & worktrees | `repos/**` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_pr_gate_and_git tests.test_pr_gate_hardening tests.test_stacked_prs tests.test_worktree_audit tests.test_publish_pr tests.test_unified_trail_recording tests.test_repos_facade tests.test_close_archive tests.test_overlap_rebase_policy -v'`; `pr-gate` reports live head_sha and ready_to_merge; `pr-gate` reports owner-approval checks as Tier 4 approval_gates (never Tier 3 CI failures) and pending review automation; `pr-gate --stack 12,13,14` gates a stack root-to-tip in tier-major order with contiguous_ready_run, ceiling and lowest_pending_frontier objects (with pr_number), and next_action |
| `harness` | Repo-local verification harness | `harness/**`, `harness_profiles.py`, `templates/**` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_verify_harness tests.test_unified_trail_recording -v'`; `harness check "$PWD" --run-doctor --run-hooks --json` exits 0 with valid: true; `harness audit "$PWD" --json` reports severity clean without mutating .git/index; Route/CLI discovery ignores tests/, test/, spec/, __tests__/ fixtures |
| `formal-verification` | Formal model checking, JSONL boundary traces & earned fast paths | `formal_verification.py`, `tools/formal_trace_check.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_verification_stack_phase4 tests.test_phase_3a_core -v'`; `python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --self-trace-panel --json`; `python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --self-trace-fast-path --json`; The committed Quint artifacts under `.factonio/formal/` (`panel_consensus.qnt`, the deliberately broken `panel_consensus_broken.qnt`, the `panel_consensus_trace.json` trace config and the forged `panel_consensus_invalid_trace.jsonl`) are exercised by the required `panel-consensus-formal` hook, its `mutation_proof` and the `panel-consensus-trace-sensitivity` probe (harness globs never inventory `.factonio/` itself) |
| `cli-readonly` | Read-only CLI queries (read-only) | `commands.py`, `harness/**`, `trail/**` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; mkdir -p "$d/plugins" "$d/tmp" && ln -s "$PWD" "$d/plugins/factonio" && printf "plugins:\n  enabled: [factonio]\n" > "$d/config.yaml" && TMPDIR="$d/tmp" HERMES_HOME="$d" HERMES_KANBAN_DB="$d/kanban.db" hermes factonio status --json'`; `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; mkdir -p "$d/plugins" "$d/tmp" && ln -s "$PWD" "$d/plugins/factonio" && printf "plugins:\n  enabled: [factonio]\n" > "$d/config.yaml" && TMPDIR="$d/tmp" HERMES_HOME="$d" HERMES_KANBAN_DB="$d/kanban.db" hermes factonio harness audit . --base HEAD --json'`; `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; mkdir -p "$d/plugins" "$d/tmp" && ln -s "$PWD" "$d/plugins/factonio" && printf "plugins:\n  enabled: [factonio]\n" > "$d/config.yaml" && TMPDIR="$d/tmp" HERMES_HOME="$d" HERMES_KANBAN_DB="$d/kanban.db" hermes factonio trail --recall --repo omnim-ai/factonio --json'`; `status --json`, `harness audit . --base HEAD --json` and `trail --recall --repo omnim-ai/factonio --json` are pure queries in an isolated HERMES_HOME and TMPDIR: `harness check --run-cqs` runs each twice and fails on any repo, git-index or tracked-file mutation, a nonzero exit or diverging output |
| `issue-intake` | GitHub Issues intake & verify-existing-fix | `issues.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_issue_intake -v'`; `issues <repo> --json` triages open issues read-only (paginated gh REST issue reads + cursor-paginated `gh api graphql` open-PR reads only) and sorts stop-the-line labels (security, cve, p0, sev0, sev1, outage, data-loss, critical) first; Deny labels, a missing `--require-label` opt-in, or a non-allowlisted author/association make an issue skip_denied / skip_not_allowed; stop-the-line issues still escalate (even with a deny label) but never automate over a denied, claimed, duplicate or PR-linked issue; closed issues are skip_closed; Active `<slug>-i<N>` cards, open PRs that Fixes/Closes/Resolves #N (same-repo closingIssuesReferences only), and `duplicate of #M` / older look-alike titles yield in_progress, verify_existing_fix and duplicate; a corrupt, directory or dangling-symlink kanban.db fails closed as blocked_dedup_error; REST issue reads paginate past pull requests |
| `eval` | Blind skill & model eval harness | `eval_skills.py`, `tools/eval_skills.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_eval_skills -v'`; `python3 -S tools/eval_skills.py bloat skills/implement --json`; `eval ab A B --phase P --seed S --json` blinds candidates into Candidate X / Candidate Y with no labels (including single-character `Candidate A` and metadata `candidate` / `variant` / `run_name` identities), model/vendor names, card ids or home paths in the packet, and the same seed gives the same key; A candidate that reads holdout/ (implement/design/verify-diff) or runs git diff / reads source (verify-blackbox) is disqualified, including `cat -v`, `execute_code` `read_file` / `open` / `Path.read_text`, `python3 -c` / `node -e` one-liners, `tool_call` wrappers and `.factonio/../src` traversal; quoted prohibitions and quoted JSON in user/system/tool messages are ignored |
| `observability` | Decision trail, metrics & watchdog | `trail/**`, `metrics/**`, `watchdog.py` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_trail tests.test_watchdog_liveness tests.test_watchdog_metrics_api tests.test_metrics_history tests.test_recall_and_principles tests.test_phase_3a_core tests.test_phase_3a_dashboard -v'`; `trail --json` lists append-only decisions; a passing deterministic receipt counts as Behavior Check covered by Harness only when the newest `spawn_verify` is pinned to it by receipt id or the same full head SHA (unpinned spawns fail closed); receipts and fast-path spawns stay separate per canonical repository (`repo_slug`), so same-number PRs from distinct repositories never share Automated Checks; Watchdog ticks flag silent and blocked cards; `metrics --history --json` returns chronological append-only snapshots from trail.db v2 with summary.snapshot_count |
| `dashboard-api` | HTTP API | `dashboard/**` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_watchdog_metrics_api tests.test_orchestrator_and_repos tests.test_metrics_history tests.test_dashboard_identity_and_settings tests.test_unified_trail_recording tests.test_phase_3a_dashboard -v'`; `GET /cards` under /api/plugins/factonio responds as documented, with read-only barrier-scrubbed `workstreams[*].deterministic_gates`; `GET /repos` / `PATCH /repos/{slug}` expose and edit `gate_verify_on_ci` (`422` without touching `repos.json`); `GET /doctor` under /api/plugins/factonio responds as documented; `GET /metrics` under /api/plugins/factonio responds as documented |
| `desktop-ui` | Desktop UI | `desktop/**`, `desktop-src/**`, `scripts/**`, `.oxlintrc.json`, `.dependency-cruiser.cjs`, `stryker.config.mjs` | `node --check desktop/plugin.js`; `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest tests.test_desktop_plugin tests.test_desktop_sidebar_ia_v2 tests.test_desktop_sidebar_archive tests.test_phase_3a_dashboard -v'`; `bun run desktop:lint`; `bun run desktop:arch`; `bun run desktop:test`; `bun run desktop:health`; `bun run desktop:mutation`; Each open delivery unit renders the vertical `.fc-vf` pipeline (Build → Automated Checks with Harness / Formal Check / CI → Code Check | Behavior Check → Merge Gate / Publish / Merged, Retry rail) with GLOSSARY copy only; without a Harness only the Harness pillar reads skipped, while a failing or pending receipt or GitHub CI keeps Automated Checks blocking; a repo-scoped delivery unit only takes a receipt naming its own repository (`owner/repo` == `owner-repo`); Zero-build ESM importing only @hermes/plugin-sdk, react and react/jsx-runtime; desktop-src/ is a strictly typed, acyclic layered architecture (index.tsx -> views/ -> components/ -> api/ -> pure/ | styles/ | types/): pure/ imports only pure/ and types/ (no React, DOM, SDK or I/O), React hooks and SDK runtime values enter only through api/runtime.ts, all UI is standard .tsx JSX with no `any` escapes, and every function has cyclomatic complexity <= 10; `/factonio` is an ARIA tablist (Overview / Decisions / Repositories; ArrowLeft / ArrowRight / Home / End wrap, roving tabIndex, only the active tabpanel mounted); resolvePageTab maps `?tab=` (trimmed, case-insensitive) first, then `?tenant=` to Decisions, failing closed to Overview |
| `skills` | Bundled & contributor skills | `skills/**`, `.agents/skills/**` | `uv run --with pyyaml python tools/check_repo_integrity.py`; Every SKILL.md has valid frontmatter and keeps the holdout/ information barrier; verify-blackbox drives from the user's point of view and reports verified-unreachable scenarios as inconclusive, never pass; verify-diff keeps the Gate-Integrity Audit, MUST KILL rule, certainty ladder and `dropped` list; orchestrator section 4 tiers rigor=high fix-round re-verification and runs a pre-handoff `trail --audit` Attention check |
| `repo-tooling` | Repo tooling, docs & CI | `tools/**`, `docs/**`, `.github/**`, `*.md`, `pyproject.toml` | `uv run --with pyyaml python tools/check_repo_integrity.py`; `uvx ruff check .`; `uvx mypy`; Manifest, skill frontmatter and local doc links stay valid |
| `tests` | Tests | `tests/**` | `sh -c 'd=$(mktemp -d); trap "rm -rf \"$d\"" EXIT; ln -s "$PWD" "$d/factonio"; env -u HERMES_DELEGATED_CHILD_CONTEXT PYTHONPATH="$d${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest discover -s tests -v'`; Full suite passes from any checkout or worktree directory name; tests.test_desktop_plugin.TestCaptureHarnessReactShim imports desktop/plugin.js against the real capture shims and fails if a React import is missing from the capture react.js shim; Sidebar missing-lane regressions (shrunk or extended live lane sets) fail closed in tests.test_desktop_plugin; The Desktop VDOM harness in tests.test_desktop_plugin reads React element keys from the compiled jsx(type, props, key) argument, and bundle source-text pins slice per-module `// desktop-src/...` banners |

## Hooks

Repo-defined checks (`static_check`, `architecture`, `code_health`, `property_test`, `mutation`, `formal_spec`, `visual_diff`, `custom`). Required hook failures reject; optional ones are disclosed limits; a stale required `formal_spec` fails closed.

- **compileall** (`static_check`, required): `python3 -W error -m compileall -q .`
- **ruff-static** (`static_check`, required): `uvx ruff check .`
- **mypy-core** (`static_check`, required): `uvx mypy`
- **architecture-invariants** (`architecture`, required): `python3 -m unittest tests/test_architecture_invariants.py -v`
- **property-tests** (`property_test`, required): `uv run --with hypothesis==6.131.9 python3 -m unittest tests/property_tests.py -v`
- **code-health** (`code_health`, required): `python3 tools/code_health_check.py` [max_crap: `10`; max_clone_percent: `5`; changed_only: `true`]
- **mutation-core** (`mutation`, required): `python3 tools/mutation_check.py` [changed_only: `true`; manifest_path: `.factonio/mutation_manifest.json`; min_kill_rate: `80`; max_mutants: `60`]
- **panel-consensus-formal** (`formal_spec`, required): `python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --self-trace-panel --json` [covers: `verification.py`; sync_commit: `161e3bfb6fc16ddff6723ad8c6b4c912451975e4`; bounds: `<= 4 lanes over vendors openai/anthropic/google/unknown; lanes are complete (done + pass/reject/inconclusive) or pending (running, no verdict) and may resolve; quint run --backend typescript --max-samples 500 --max-steps 8 --seed 42`; mutation_proof: `python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --spec .factonio/formal/panel_consensus_broken.qnt --module panel_consensus_broken --json`; trace_config: `.factonio/formal/panel_consensus_trace.json`]
- **fast-path-formal** (`formal_spec`, required): `python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --self-trace-fast-path --json` [covers: `formal_verification.py`; sync_commit: `f37f1d352086722a1e33bfdcee6d9910ea29e5d5`; bounds: `<= 4 hooks (architecture/property_test/mutation/formal_spec/static_check; pass/fail/missing/duplicate); rigor standard/high/bogus; files none/pure_core/uncovered/high_risk; Layer A not_run/not_clean/subflag_bad/passed; holdouts unclassified/has_prose/all_executable; quint run --backend typescript --max-samples 500 --max-steps 12 --seed 42`; mutation_proof: `python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --spec .factonio/formal/fast_path_broken.qnt --module fast_path_broken --json`; trace_config: `.factonio/formal/fast_path_trace.json`]
- **desktop-syntax** (`static_check`, required): `node --check desktop/plugin.js`
- **desktop-bundle-freshness** (`static_check`, required): `bun run build:desktop -- --check`
- **desktop-typecheck** (`static_check`, required): `bun run desktop:typecheck`
- **repo-integrity** (`static_check`, required): `uv run --with pyyaml python tools/check_repo_integrity.py`
- **skill-bloat** (`static_check`, required): `python3 tools/eval_skills.py bloat skills --fail-on-over-budget`
- **desktop-lint** (`static_check`, required): `bun run desktop:lint`
- **desktop-arch** (`architecture`, required): `bun run desktop:arch`
- **desktop-property-tests** (`property_test`, required): `bun run desktop:test`
- **desktop-code-health** (`code_health`, required): `bun run desktop:health` [max_clone_percent: `5`]
- **desktop-mutation** (`mutation`, required): `bun run desktop:mutation` [min_kill_rate: `80`; changed_only: `true`]
