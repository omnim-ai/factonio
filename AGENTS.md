# Repository Work Guide (AGENTS.md)

Read [CONTRIBUTING.md](CONTRIBUTING.md) before changing this repository. It defines the core invariants, documentation expectations, verification commands, and changelog requirements for every PR.

## Where to look first

- **Domain glossary:** [GLOSSARY.md](GLOSSARY.md) defines Factonio's ubiquitous domain language (`Session`, `Workstream`, `Unit`, `Build`, `Code Check`, `Behavior Check`, `Retry`, and related concepts) and rejected aliases.
- **Architecture & invariants:** [docs/architecture.md](docs/architecture.md) covers the 4-phase workflow, the `holdout/` information barrier, phase model precedence, durable `repos.json` locking, watchdog ticks, and Dashboard API routes.
- **Development & test suites:** [docs/development.md](docs/development.md) documents repo layout, running tests with a `hermes-agent` checkout, Node 22+ Desktop smoke tests, and CI workflows.
- **Desktop UI (`desktop/plugin.js`):** Must remain zero-build ESM using only `@hermes/plugin-sdk`, `react`, and `react/jsx-runtime`, styled exclusively with host CSS theme tokens. Verify with `tests/test_desktop_plugin.py` (which also runs Hermes's Desktop SDK surface lint).
- **Keeping README screenshots & GIFs in sync (`.agents/skills/update-readme-media/SKILL.md`):** Whenever you make a visual change to `desktop/plugin.js`, `docs/images/architecture.svg`, or `tools/capture_readme_media.py`, **load and follow [`.agents/skills/update-readme-media/SKILL.md`](.agents/skills/update-readme-media/SKILL.md)** to regenerate and visually inspect the affected assets under `docs/images/` before opening the PR. CI enforces this on every PR via the **README media freshness** check (for strictly non-visual edits to `desktop/plugin.js`, explain why in the PR description and request/apply the `no-visual-change` label instead of churning images). Hermes Agent contributors can run `hermes skills trust` once inside this repo to auto-load `.agents/skills/`.
- **Bundled skills (`skills/*/SKILL.md`):** Never leak `holdout/` into `define` handoffs for implementers, `design`, `implement`, or `verify-diff`; never let `verify-blackbox` inspect source files or `git diff`.

## Completing a change

1. Keep changes scoped to the requested task and preserve unrelated local work.
2. Prefer small, fail-closed contracts over custom mini-parsers, regex dialects, or graph engines when the spec does not require complex edge-case parsing. If a guard loops across fix rounds on adversarial corner cases, simplify and narrow the contract instead of layering exceptions.
3. Never touch the user's real `~/.hermes` in tests — always wrap tests in `tests._env.isolated_hermes_home()`.
4. Update affected docs and add a bullet under `## Unreleased` in [CHANGELOG.md](CHANGELOG.md) (unless the PR is internal/test-only and labeled `no-changelog`).
5. Run all verification commands before reporting done:
   - `python3 -m unittest discover -s tests -v`
   - `python3 -W error -m compileall -q .`
   - `uvx ruff check .` (Ruff `E9,F,B,C901` with `max-complexity = 10`, configured in `pyproject.toml`)
   - `uvx mypy` (incremental type check over `pyproject.toml` `[tool.mypy] files`)
   - `node --check desktop/plugin.js`
   - `python3 tools/check_repo_integrity.py`
6. Report exact commands run, outcomes, and any remaining limitations. Do not weaken assertions to make a failing test pass.

## Rule-to-Enforcer Ledger

Each rule sits on the strongest rung of the `/correct` enforcement ladder (`Architecture -> Types -> Lint/CI -> Harness -> Test -> Prose`) that enforces it; retros bump `Occurrences` on repeats and promote repeat offenders up a rung.

| Rule | Enforcer | Rung | Occurrences | Last seen |
| --- | --- | --- | --- | --- |
| Zero-build ESM & host CSS theme tokens in `desktop/plugin.js` | `node --check desktop/plugin.js`, `.factonio/harness.json` `desktop-syntax` hook, `tests/test_desktop_plugin.py` (Desktop SDK lint & token tests) | Harness + Test | 0 | - |
| README media freshness on UI/capture changes | `.github/workflows/ci.yml` `README media freshness` job | Lint/CI | 0 | - |
| `plugin.yaml` / CLI / prompt / manifest parity & local doc links | `tools/check_repo_integrity.py`, `.factonio/harness.json` `repo-integrity` hook, `tests/test_plugin_registration.py`, `tests/test_cli_and_tools.py` | Lint/CI + Test | 0 | - |
| `holdout/` information barrier & public-surface scrubbing | `eval_skills.py` `audit_barrier_leaks`, `trail` `contains_holdout_reference`, `dashboard/plugin_api.py` / `arena.py` redaction, barrier unit suites | Architecture + Test | 0 | - |
| Isolated `HERMES_HOME` in tests (never touch real `~/.hermes`) | `tests/_env.py` `isolated_hermes_home()`, `.factonio/harness.json` Drive wrapper | Test | 0 | - |
| Bundled skill bloat budget (`<= 4,500` tokens per `skills/*/SKILL.md`) | `.factonio/harness.json` required `skill-bloat` `static_check` hook (`python3 tools/eval_skills.py bloat skills --fail-on-over-budget`) | Harness | 1 | 2026-11-27 |
| Wave 5 simplicity rule: small, fail-closed contracts over custom mini-parsers/regex dialects (decisions `d_9dc6423042b1` / `d_1b69f416199c`) | `AGENTS.md` §Completing a change #2 (watch item; promote if repeated) | Prose | 1 | 2026-11-26 |
| Lint & complexity floor: Ruff `E9,F,B,C901` with `max-complexity = 10` (only FastAPI `B008` ignored in `dashboard/plugin_api.py`) | `pyproject.toml` `[tool.ruff]`, `.github/workflows/ci.yml` `Lint & manifest` (`uvx ruff check .`), `.factonio/harness.json` required `ruff-static` hook, `tests/test_architecture_invariants.py` `TestQualityFloor` | Lint/CI + Harness | 0 | - |
| Incremental `mypy` over the typed core (`pyproject.toml` `[tool.mypy] files`) | `.github/workflows/ci.yml` `Mypy incremental type check` (`uvx mypy`), `.factonio/harness.json` required `mypy-core` hook, `tests/test_architecture_invariants.py` `TestQualityFloor` | Types | 0 | - |
| Acyclic 5-layer import DAG: zero top-level / lazy cycles, zero cross-module `_private` imports, one `kanban.db` opener, one `FULL_SHA_RE`, one `git` / `gh` seam, stdlib-only `python3 -S tools/eval_skills.py` closure | `tests/test_architecture_invariants.py` (AST scan, `TestLayeredDag`), `.factonio/harness.json` required `architecture-invariants` `architecture` hook | Architecture + Test | 0 | - |
| Unified domain trail recording (`pr_gate` / `merge_pr` / `harness_audit` rows written once by the domain function on every surface) | `tests/test_unified_trail_recording.py`, `tests/test_trail.py` | Architecture + Test | 0 | - |
| Atomic, locked `config.save_settings` (`settings_lock()` + `flock`, fsynced temp file + `os.replace`) and one canonical Dashboard package identity | `tests/test_dashboard_identity_and_settings.py` | Test | 0 | - |
| Simplified `visual_diff` gate: byte-identical `command` + declarative `max_diff` tightening (decision `d_708be9862999`) | `harness/loosening.py` `detect_harness_gate_loosening`, `tests/test_verify_harness.py` | Harness + Test | 0 | - |
| Allowlist-first, fail-closed `eval_skills.py` barrier audit + minimal `execute_code` AST whitelist (decisions `d_708be9862999` / `d_7bb5a9480480` / `d_620b2f058fc4`) | `eval_skills.py` `audit_barrier_leaks`, `tests/test_eval_skills.py` | Architecture + Test | 0 | - |
| Pure Core (zero I/O imports in every `PURE_CORE_RATCHET` module: `vocabulary` / `validators` / `trail.render` / `harness_profiles` / `verification` / `formal_verification` / `harness.schema` / `harness.markdown`) and Stable Dependencies (0 component and 0 per-module violations; `SDP_RATCHET` empty) | `tests/test_architecture_invariants.py` `TestPureCore` / `TestStableDependencies` (stale ratchet entries fail too), `.factonio/harness.json` required `architecture-invariants` hook | Architecture + Test | 0 | - |
| Deterministic pure-core property suite (Hypothesis, `database=None`, no `.hypothesis/` in the tree) | `tests/property_tests.py`, `.factonio/harness.json` required `property-tests` `property_test` hook, CI `harness check --run-hooks` | Harness | 0 | - |
| Changed-function CRAP `<= 10` and DRY clones `<= 5%` on production Python | `tools/code_health_check.py`, `.factonio/harness.json` required `code-health` `code_health` hook (`max_crap` / `max_clone_percent` gate-loosening guarded by `loosened_code_health_hooks`), CI coverage JSON via `FACTONIO_COVERAGE_JSON` | Harness | 0 | - |
| Differential mutation kill rate `>= 80%` on changed pure-core functions in all 8 Pure Core targets (`validators.py`, `vocabulary.py`, `verification.py`, `formal_verification.py`, `harness_profiles.py`, `trail/render.py`, `harness/schema.py`, `harness/markdown.py`), killed by the dedicated `tests/test_mutation_hardening.py` and `tests/test_mutation_hardening_core.py` | `tools/mutation_check.py`, `.factonio/harness.json` required `mutation-core` `mutation` hook (`.factonio/mutation_manifest.json`; `min_kill_rate` / `max_mutants` / `manifest_path` / `changed_only` gate-loosening guarded by `loosened_mutation_hooks`), `tests/test_verification_stack_phase3.py` | Harness | 0 | - |
| Non-vacuous verification probes: a faulted negative control must fail for real (`vacuous` / `unrunnable` probes fail closed) | `harness/prove.py` `prove_probe_sensitivity` + `harness init --prove` `sensitivity_probes` receipts (`removed_sensitivity_probes` gate loosening), `.factonio/harness.json` `eval-skills-bloat-sensitivity`, `tests/test_verification_stack_phase3.py` | Harness + Test | 0 | - |
| Hidden verification scripts run only in `verify-blackbox` via `python3` / `uv run ... python3` / `node` on normalized `holdout/` paths | `eval_skills.py` `_bb_holdout_script` / `_bb_script_run`, `tests/test_verification_stack_phase2.py` `TestBlackboxScriptAllowlist` | Architecture + Test | 0 | - |
| Formal model + real-trace conformance: Quint `--backend typescript` model check, broken-variant `mutation_proof`, schema-v1 JSONL traces from real code replayed fail-closed, `sync_commit` advanced only after the 4-way drift loop passes | `tools/formal_trace_check.py`, `formal_verification.py`, `.factonio/harness.json` required `panel-consensus-formal` and `fast-path-formal` `formal_spec` hooks + `panel-consensus-trace-sensitivity` and `fast-path-trace-sensitivity` probes, `.github/workflows/ci.yml` live trace replay + negative controls, `tests/test_verification_stack_phase4.py` | Harness + Test | 0 | - |
