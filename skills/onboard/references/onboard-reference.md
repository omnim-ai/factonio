# Onboard Reference

Lookup tables for `factonio:onboard`. The Ground Rules in `SKILL.md` win over anything here.

## 1. Source -> Hook Mapping

| Repository source | Typical command to wrap verbatim | Hook kind | Default |
| --- | --- | --- | --- |
| `Makefile` / `justfile` / `Taskfile.yml` `test` target | `make test`, `just test`, `task test` | `custom` | required |
| `lint` / `fmt-check` target, CI lint step | `make lint`, `npm run lint`, `ruff check .` | `static_check` | required |
| Type check step | `npm run typecheck`, `mypy`, `cargo check` | `static_check` | required |
| Architecture / dependency rules | `npx depcruise src`, `go vet ./...`, import-linter | `architecture` | required |
| Property tests | `pytest -m property`, `cargo test --features proptest` | `property_test` | required |
| Coverage / complexity gate already in CI | the CI step's command | `code_health` | optional unless CI gates on it |
| Mutation testing already configured | `npx stryker run`, `mutmut run` | `mutation` | optional |
| Screenshot or snapshot suite with committed baselines | the suite's command | `visual_diff` | optional |

- Prefer the task runner target over the raw tool command when both exist: the Repository owns the flags.
- CI steps that only install, cache, upload artifacts, deploy or publish are never hooks; install steps become `setup_steps`.
- A CI matrix collapses to the single host-compatible cell; record the others as gaps.

## 2. v4 Field Shapes

```json
{
  "schema_version": 4,
  "runtime": {"runner": "host"},
  "setup_steps": [{"cwd": ".", "argv": ["npm", "ci"]}],
  "watched_files": [".github/workflows/*.yml", "eslint.config.js", "pyproject.toml"],
  "cache_env": {"NPM_CONFIG_CACHE": "{cache_dir}/npm", "UV_CACHE_DIR": "{cache_dir}/uv"},
  "regenerable_dirs": ["dist", "node_modules", "target"],
  "gap_waivers": [{"gap": "mutation", "reason": "No mutation tool fits the build yet", "stack": "python"}]
}
```

- `runtime`: one registered runner (shapes below); `host` is the default, any other runner, unknown key or invalid option fails closed.
- `setup_steps`: replaces v2 `setup_command`; `cwd` is a normalized relative directory inside the checkout (or `"."`), `argv` a non-empty list of strings. No shell strings, pipes or `&&`.
- `watched_files`: normalized relative globs; edits are a non-blocking review warning, and removing a committed pattern counts as gate loosening.
- `cache_env`: uppercase tool cache variables mapped to `{cache_dir}` or `{cache_dir}/<relpath>`; `PATH`, `HOME`, `LD_*`, `PYTHONPATH`, `*_TOKEN`, `*_OPTS`, `*_FLAGS` and similar are rejected. `"KEY": null` opts out of a Stack Pack default (the variable stays unset).
- `regenerable_dirs`: normalized relative build/output directories; `.git` and `.factonio` are rejected. Tracked files under them are still checked.
- `gap_waivers` (v4 only): see §6.

### `runtime` Runners

Opt in to `mise` or `devcontainer` only when the Repository already uses that environment manager; otherwise keep `host`.

| Runner | Shape | Notes |
| --- | --- | --- |
| `host` | `{"runner": "host"}` | Default; no other keys. |
| `mise` | `{"runner": "mise", "config_file": "mise.toml", "tools": ["node@20"]}` | `config_file?`: normalized Repository-relative path outside `.git` / `.factonio`, a regular non-symlink file; `tools?`: 1-16 unique `name@version` specs. Commands run as explicit argv `mise exec [tools...] -- <argv>`; needs `mise` on `PATH`. |
| `devcontainer` | `{"runner": "devcontainer", "config_path": ".devcontainer/devcontainer.json", "workspace_folder": "/workspaces/app"}` | `config_path?`: Repository-relative `.json` outside `.git` / `.factonio` (default `.devcontainer/devcontainer.json`); `workspace_folder?`: normalized absolute container path. Needs the `devcontainer` CLI and `docker` or `podman`. A config declaring `initializeCommand` (a host-side lifecycle hook) is blocked before anything spawns; the session container is always removed. |

- Host-only boundaries: Git probes, gate-loosening detection, owner approval, hidden scenario isolation and LLM worker sessions always stay on the host; only `setup_steps`, Doctor, hooks, read-only probes and `prove-red` commands run inside the runner.
- Any edit to `runtime` (runner or option) invalidates approval, and changing or removing a committed non-`host` runtime counts as gate loosening.

### Hook `report` (opt-in)

A schema-v3 hook may declare `report` when its command already writes a machine-readable report; the hook then passes only when the command exits `0` **and** the parsed report meets every effective threshold. Without `report`, the exit code alone is the gate.

```json
{"name": "lint", "kind": "static_check", "command": "npm run lint:sarif", "optional": false,
 "report": {"parser": "sarif", "path": "reports/lint.sarif", "thresholds": {"max_warning_count": 10}}}
```

| `parser` | Hook kinds | Suffix | Default thresholds |
| --- | --- | --- | --- |
| `sarif` (SARIF `2.1.0`) | `static_check`, `architecture`, `code_health`, `custom`, `property_test` | `.sarif` / `.sarif.json` | `max_error_count: 0` |
| `mutation_v2` (Stryker schema `2`) | `mutation` | `.json` | `min_mutation_score: 80`, `max_pending_count: 0` |
| `code_health` (`code_health_check.py --json`) | `code_health` | `.json` | `max_violation_count: 0`, `max_error_count: 0` (`max_dry_failed` unbounded; `dry` optional) |
| `junit` (JUnit XML; no DOCTYPE / entities) | `property_test`, `custom` | `.xml` | `max_failures: 0`, `max_errors: 0`, `min_tests: 1` |
| `lcov` (LCOV tracefile) | `code_health`, `property_test`, `custom` | `.info` / `.lcov` | `min_line_coverage`, `min_changed_line_coverage` unbounded |
| `coverage_py` (`coverage json`, format 2 / 3) | `code_health`, `property_test`, `custom` | `.json` | `min_line_coverage`, `min_changed_line_coverage` unbounded |
| `flag_audit` (feature-flag audit JSON, `schema_version: 1`) | `flag_audit` (schema v4 only) | `.json` | `max_undeclared: 0`, `max_stale: 0`, `max_missing_owner: 0`, `max_missing_default: 0` (`max_untested_branches` unbounded) |
| `otel_traces` (OTLP/JSON or JSONL traces; optional `required_attributes`) | `o11y_check` (schema v4 only) | `.json` / `.jsonl` | `min_spans: 1`, `max_error_spans: 0`, `max_orphan_spans: 0` |

- `thresholds` keys are the parser's `max_<metric>` / `min_<metric>`; an explicit `null` unbounds one, and a bounded metric that is `null` fails closed. Unknown keys, negative / non-finite / boolean values, a score above 100 and a parser on the wrong hook kind are schema errors.
- `path` is a Repository-relative file (no absolute path, `..`, globs, whitespace or Information Barrier directories; never under `.git/` or `.factonio/`) unique across hooks, with the parser's suffix.
- Parsing runs on the host only, never inside a `mise` / `devcontainer` session: a report already present before the hook starts fails it as `stale` without running the command; the file is read without following symlinks, capped at 16 MiB, then removed. Parse / execution failures are `ok: false` with `error_code` `missing`, `stale`, `unreadable`, `too_large`, `invalid`, `not_run` or `diff_unavailable` (bounded `min_changed_line_coverage` could not diff against the base); a valid report that breaches a threshold is `ok: false` with `error_code: null` and lists each breach in `violations`.
- Adding, changing or removing any `report` changes the approval digest: the owner re-runs `hermes factonio harness approve <repo>` before Doctor or hooks run again.
- Against the committed Harness, a removed `report`, a changed `parser` or `path`, or any weakened effective threshold (a `max_*` raised or unbounded, a `min_*` lowered or unbounded) is gate loosening; adding a report or tightening a threshold is not.

### Scale budgets

For API- or store-backed Repositories, gate latency at realistic scale with the existing `otel_traces` parser (no new report parser): an `o11y_check` hook runs a seeded-scale probe (a multi-parent growing history seeded through public entrypoints) that emits OTLP spans to its report `path`, and sets `max_p95_duration_ms` / `max_duration_ms` thresholds:

```json
{"name": "scale-budget", "kind": "o11y_check", "command": "make scale-probe", "optional": false,
 "report": {"parser": "otel_traces", "path": "reports/scale.otlp.json", "thresholds": {"max_p95_duration_ms": 500, "max_duration_ms": 2000}}}
```

Raising or unbounding either budget is gate loosening like any `max_*`; tighten it as the probe gets faster.

### Hook `exclusive` (opt-in)

Set `"exclusive": true` on a schema-v3 hook that must not share the machine (heavy builds, daemon-spawning tools): under parallel hooks it runs alone, before the pooled hooks, in manifest order. It must be a boolean, is v3-only, and is a scheduling hint outside the approval digest and gate-loosening checks.

## 3. `clarify` Templates

Batch independent questions into one call; put the recommended choice first.

- "Which install steps should run before every check?" choices: the CI install step argv, the task runner bootstrap target, none.
- "Which checks must pass before a Change can land?" multi-select over the candidate hooks (CI-gating first).
- "Which files define your gates and should flag reviewers when edited?" multi-select over CI workflows and lint/type/coverage configs.
- "Where should deterministic checks run?" choices: `host` (recommended unless CI runs inside the environment manager), `mise` (uses the detected `mise.toml` / `.tool-versions`), `devcontainer` (uses the detected `.devcontainer/devcontainer.json`; refused if it declares `initializeCommand`).
- "Which caches and build outputs should stay out of the checkout?" multi-select over detected tool caches and output directories.

## 4. Failing Hook Triage After `harness check`

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Hook runs the wrong command | misread task runner or CI step | re-read the source `file:line` and copy it verbatim |
| Command not found / wrong tool version | environment gap | add a `setup_steps` entry or pin via the Repository's environment manager |
| Writes outside the checkout or a dirty worktree | tool cache or build output | add `cache_env` or `regenerable_dirs` |
| Same failure on the default branch in CI | real Repository failure | ask the owner via `clarify`; optional with a recorded reason, or fix upstream first |
| Needs a service, network or secret | not a hermetic check | drop it and report it as a gap |
| Passes locally, fails only here | hidden CI env or matrix flag | copy the exact CI env/flags into the hook command |
| Diff-scoped hook (reads `FACTONIO_BASE_REF`, e.g. `--base "${FACTONIO_BASE_REF:-HEAD}"`) passes but ran 0 tests | `HEAD..HEAD` is an empty range, hiding host-environment quirks until the first real Change | re-probe against a non-empty range: `hermes factonio harness check <repo> --base HEAD~1 --run-hooks --json` |
| Linter/formatter hook (Detekt, Spotless, Checkstyle, ESLint, Ruff, ...) is many times slower or reports findings in files from other Worktrees | the tool scans Factonio's `.worktrees/**` because the Repository only ignores `.claude/worktrees**` | add `.worktrees/**` to the tool's exclude globs; when the hook passes explicit file lists, also enable `force-exclude` (Ruff) or filter `.worktrees/**` out of the list first |
| Stack Pack cache default conflicts with the Repository's own build config | a `cache_env` default overrides a cache path the Repository already sets | opt out in `cache_env` with `"KEY": null` |

While inspecting lint/format configs, check that their excludes cover `.worktrees/**` (not only `.claude/worktrees**`): Factonio's Build Worktrees live there, and scanning them multiplies hook time and leaks cross-Worktree findings. Explicit file arguments bypass most exclude globs: enable `force-exclude` (Ruff) or filter `.worktrees/**` before passing file lists to a linter.

Probe diff-scoped hooks (those reading `FACTONIO_BASE_REF`) with `hermes factonio harness check <repo> --base HEAD~1 --run-hooks --json`: the default `HEAD..HEAD` range runs zero tests and hides host-environment quirks until the first real Change.

After every fix to an executable field, the owner re-runs `hermes factonio harness approve <repo>` before the next `check`.

## 5. Storage Advisories and `dep_cache`

`factonio_bootstrap_verify(action="init", dry_run=true)` returns `storage_advisories`; `hermes factonio harness check <repo> --json` adds the machine-level ones under `storage.advisories`. They are advice, never errors. Ask the owner about each via `clarify`:

| Code | Ask |
| --- | --- |
| `large_npm_repo_consider_pnpm_or_bun` | switch to pnpm/bun (only if the maintainers want it), or opt in to `dep_cache` for the `npm ci` tree |
| `playwright_browsers_cache_opt_in` | declare `"PLAYWRIGHT_BROWSERS_PATH": "{cache_dir}/ms-playwright"` only when a setup step runs `playwright install`; otherwise hooks rely on the ambient browser install |
| `cross_fs_checkout_cache`, `work_root_fallback` | move the checkout or `HERMES_HOME` onto one filesystem, or fix `plugin-data/factonio/work/` ownership (`0700`, not a symlink) |
| `cow_unavailable` | no CoW between `work/` and the cache (ext4, tmpfs, overlayfs, or another filesystem); `dep_cache` is bypassed wherever a checkout shares that limit (`harness setup` probes each Worktree), so leave it off unless both sit on btrfs, XFS `reflink=1` or APFS |

`dep_cache` is opt-in and part of the owner approval: `{"trees"?: [...], "max_entries"?: 1-64, "max_bytes"?: bytes}`; omit `trees` for the Stack Pack defaults (`npm ci`, frozen yarn/bun -> `node_modules`; `composer install` -> `vendor`; never pnpm or `.venv`).

## 6. Gap Upgrade

`hermes factonio harness audit <repo> --json` (read-only, needs no approval) returns an advisory, non-blocking `gap_report`: per category a `status` (`gap` and `optional_only` are actionable) and ordered `actions`, plus `toolkit` opportunities per stack. Batch every actionable category and toolkit opportunity into one `clarify` call; each question's choices follow its `actions` order, first choice recommended. Edit nothing before the answer.

| Action | `clarify` choice | Then |
| --- | --- | --- |
| `adopt` | Wrap the existing Repository tool | add a hook running the Repository's own command verbatim (or promote its optional hook) |
| `scaffold` | Scaffold the Factonio default starter | add the Stack Pack starter hook, labeled as inferred; `formal_spec`: `hermes factonio harness formal-starter <repo> --stack python|js_ts|go|rust`; `o11y_check`: `hermes factonio harness o11y-starter <repo> --stack python|js_ts|go|rust`; `flag_audit`: `hermes factonio harness flag-starter <repo>` (all never overwrite files) |
| `migrate` | Migrate to the recommended Top-4 toolkit | the owner switches tooling in a normal Change first; then adopt it |
| `waive` | Waive with a rationale | add a `gap_waivers` entry with the owner's own words as `reason` (`tests` cannot be waived) |

A Repository with no CI and no task runner starts from `scaffold` answers only.

`gap_waivers` (schema v4) is a list of `{"gap": "mutation", "reason": "...", "stack": "python"}` objects: `gap` is a gap category, `reason` 1-500 printable characters without surrounding whitespace, `stack?` an effective Stack Pack id (omitted = all stacks), `paths?` up to 32 Repository-relative globs. Each (`gap`, `stack`) appears once, and an all-stacks waiver excludes stack-scoped waivers of the same gap.

Tamper rules: a waiver added or widened (all stacks instead of one, or `paths` beyond the committed globs) versus the committed Harness is `gate_loosening` and is not honored; the audit lists it under `unhonored_waivers` by label only, never echoing its `reason`. Waivers land through owner review like any gate change.

- Schema v2/v3 Harness: `hermes factonio harness migrate <repo> --dry-run`, then `hermes factonio harness migrate <repo>` (v2/v3 -> v4; keeps every key, rewrites only `schema_version` and v2 `setup_command`).
- After the answers are written, the owner runs `hermes factonio harness approve <repo>` and `hermes factonio harness check <repo> --run-doctor --run-hooks --json`; re-run the audit to confirm each gap is gated or waived.

## 7. Opt-in Checks

`factonio_bootstrap_verify(action="init", repo=<repo>, dry_run=true)` (or `hermes factonio harness init <repo> --dry-run --json`) returns `opt_in_opportunities`: always `o11y_check` (O11y Tracing) then `flag_audit` (Feature Flags), each with `setting` (`off` / `on`), `detected`, `signals` (configured tracing SDKs; flag SDK vendors, then registries as `<path> (<format>)`) and the owner `command` (`null` when `on` or unregistered). Both settings are owner-only, per Repository and default `off`.

Add one question per entry still `off` to the step 3b `clarify` batch; recommended choice first: `on` when `detected`, else `off`.

- "O11y Tracing (`o11y_check`) is off; detected: <signals or none>. Advise gaps for trace checks?" choices: `on` (owner runs `hermes factonio update <repo> --o11y-check on` or sets it in the `Dashboard Repo Policy Settings`), `off` (keep the audit quiet).
- "Feature Flags (`flag_audit`) is off; detected: <signals or none>. Advise gaps for flag hygiene?" choices: `on` (`hermes factonio update <repo> --flag-audit on` or the `Dashboard Repo Policy Settings`), `off`.

Respect `off`: an agent never runs those commands (owner-only; worker CLIs refuse them), never re-asks after an `off` answer in the same session, and never scaffolds an `o11y_check` / `flag_audit` starter or waiver for a category left `off`. An unregistered Repository is registered first (step 1). A setting changes only `gap_report` advice: committed `o11y_check` / `flag_audit` hooks always run.

## 8. Journey Contracts

A journey contract is the owner's latency expectation for one user journey, declared on a required schema-v4 `custom` hook as `report: {"parser": "journey_perf", "path": "<repo-rel>.json", "journeys": [...]}` (fields: `docs/configuration.md` `### Journey contracts`). Factonio computes the statistic from raw samples; the probe only measures.

1. **Discover:** list the journeys users feel (open, search, submit, first token, page load) and every existing expectation: README or SLO docs, issue budgets, CI timing gates and benchmark suites (pytest-benchmark, k6, hyperfine, Lighthouse CI, criterion, `go test -bench`). Record each source `file:line`.
2. **Ask:** in the step 3b `clarify` batch, one question per journey: which ones matter, the consequence of a slow one, the trigger and end boundary, cold vs warm, the statistic and the owner's target; one per gap (a journey with no probe or no stated target). Recommend adopting an existing probe first.
3. **Never invent numbers:** a `target`, `samples.min`, workload scale or ceiling comes only from the owner's answer or an existing Repository budget; with no answer, record the journey as an open gap in the report, never a placeholder contract.
4. **Label honestly:** `scope: proxy` with `proxy_of` whenever the probe measures less than the real journey (simulated provider, API without render); `production_slo` is reference text only.
5. **Propose as an upgrade:** write the confirmed contract and its probe as a Harness change the owner reviews and approves (`hermes factonio harness approve <repo>`); list it with `hermes factonio harness journeys <repo> --json`. Never add, raise or extend a ceiling on your own.
