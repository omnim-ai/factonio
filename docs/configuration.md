# Configuration

Scope: phase models, Repository registration and per-Repository settings, the `.factonio/` Harness (schema v4, Stack Packs, Env Runners, Report Parsers), the worker profile and local storage.

**[← README](../README.md)** · [Pipeline](pipeline.md) · [CLI, tools and API](cli-and-tools.md) · [Compatibility](compatibility.md)

## Prerequisites and forges

- Supported OS: Linux or macOS; Windows only via WSL2, with Hermes home and Repositories on the Linux filesystem (e.g. under `~/`), not `/mnt/c/`. Native Windows is unsupported: Factonio loads only a `hermes factonio` CLI that prints this message and exits 1
- `git`, plus the CLI of each forge you register: GitHub CLI (`gh`, authenticated via `gh auth login`) for GitHub or GitHub Enterprise, GitLab CLI (`glab`, authenticated via `glab auth login`) for GitLab; registering a local Repository needs only `git`, but on a fresh install with no registered Repository `hermes factonio doctor` (step 2) still checks `gh` and reports a failing `gh` row until a local Repository is registered or `gh` is installed
- Optional: the `claude` CLI on `PATH`, only if you explicitly opt in to interactive Claude Design (`/design`) for Design with `design_provider: claude-design`; the default `design_provider: hermes` needs nothing beyond Hermes

## Phase models

Factonio registers six native Hermes Auxiliary Model slots:

| Slot | Phase | Recommendation |
|---|---|---|
| `factonio_define` | Define | Strong reasoning/planning model |
| `factonio_design` | Design (optional) | UI/frontend-capable model |
| `factonio_build` | Build (a historical `factonio_implement` route is still read) | Fast, accurate coding model |
| `factonio_verify` | Verify (Code Check + Behavior Check) | **Different vendor family from Build** for cross-model independence (e.g. Claude vs GPT or Gemini) |
| `factonio_watchdog` | Ambiguous stall triage (optional) | Low-cost fast model |
| `factonio_summary` | Human-readable names and plain-English attention summaries (opt-in: `Off (not configured)` until set; never falls back to the profile default) | Low-cost fast model |

> **Single-provider multi-vendor routers work out of the box:** If you use **Nous Portal (`nous`)**, **OpenRouter (`openrouter`)**, **Vertex (`vertex`)**, **Bedrock (`bedrock`)**, or another multi-vendor router, you do **not** need a second chat provider for cross-vendor Verify or `rigor="high"` Verification Panels — simply pick models from different vendor families on that same provider (for example `nous` with `anthropic/claude-...` for `factonio_build` and `nous` with `openai/gpt-...` or `google/gemini-...` for `factonio_verify`).

Set them in `hermes model` → **Auxiliary Models** or Hermes Desktop **Settings → Model → Auxiliary**, then verify the resolved matrix (add `--phase build`, `verify-code` or `verify-behavior` to show one Phase or Verify pass; historical `implement` / `verify-diff` / `verify-blackbox` spellings are still read):

```bash
hermes factonio models
hermes factonio models --phase build
```

## Worker profile, root config and subprocesses

`hermes factonio init` creates the dedicated headless `factonio` profile (`approvals.mode: off`), links the Factonio plugin into it so workers resolve every `factonio:*` skill, and applies the recommended root Kanban settings (`kanban.dispatch_in_gateway: true`, `kanban.auto_decompose: false`).

- **Subprocesses:** Factonio runs `git`, the GitHub CLI `gh` (GitHub Repositories) and the GitLab CLI `glab` (GitLab Repositories, always pinned to the registered host through `GITLAB_HOST`), your Repositories' own build/test/verification commands (from `.factonio/harness.json` and the Kanban Cards; on the host by default, or as explicit argv through `mise exec` or a `devcontainer` session container only when the Harness `runtime` opts in, which also requires the `mise` or `devcontainer` CLI with `docker` / `podman`), and the `claude` CLI only when you explicitly set `design_provider: claude-design`. It never reads vendor credential stores such as `~/.claude/`.
- **Dedicated worker profile:** `hermes factonio init` (run explicitly, never on install) creates a separate headless `factonio` profile with `approvals.mode: off` so Kanban workers can run non-interactively. It never changes your active profile's approval settings.
- **Root config:** `hermes factonio init` only *recommends* root `config.yaml` Kanban settings (`kanban.dispatch_in_gateway`, `kanban.auto_decompose`, `kanban.max_in_progress`); it writes them only when you pass `--apply-config`. Plugin settings you change live under `plugins.entries.factonio.settings`.

## Registering Repositories

```bash
hermes factonio add owner/repo                                      # GitHub (github.com)
hermes factonio add https://gitlab.com/group/subgroup/repo          # GitLab (gitlab.com, nested groups)
hermes factonio add group/repo --host gitlab.internal:8443 --forge gitlab   # self-managed GitLab
hermes factonio add owner/repo --host ghe.example.com --forge github        # GitHub Enterprise
hermes factonio add --local --path ~/src/app                        # local Git checkout, no remote
```

Every Repository persists one `forge` (`github`, `gitlab` or `local`) in `repos.json`. It is inferred from `github.com` / `gitlab.com` URLs, a bare `owner/repo` (GitHub) and `--local` / `local/<name>` (local); a self-hosted URL or `--host` without `--forge` fails closed with no write instead of guessing. A `--forge local` / `--local` Repository must be named `local/<name>` with at least one letter or digit in `<name>`; any other slug fails closed with `a local-only repository is named 'local/<name>' with a letter or digit in <name>; got '<slug>'`. Every `glab` call pins `GITLAB_HOST` to the Repository's host (gitlab.com by default), so an ambient `GITLAB_HOST` never redirects it. A Change is a PR on GitHub, an MR on GitLab, and a branch on a `local` Repository (`change_id` is the number or the branch name).

## Per-Repository settings

Adjust any registered Repository's settings without re-adding it (only passed flags change):

```bash
hermes factonio update owner/repo --merge-policy ask --max-retries 5
hermes factonio update owner/repo --publish-policy ask   # verify locally, publish PRs only on approval
hermes factonio update owner-repo --default-branch develop
hermes factonio update owner/repo --design-provider hermes --design-approval auto
hermes factonio update owner/repo --design-provider inherit   # revert to global default
hermes factonio update owner/repo --overlap-rebase-policy conflicts_only   # Merge Gate allows GitHub-MERGEABLE trunk overlap
hermes factonio update owner/repo --o11y-check on --flag-audit on   # owner-only opt-ins (default off)
hermes factonio edit owner/repo --merge-policy auto --json    # `edit` is an alias
```

You can also edit settings from chat via `factonio_update_repo`, or inline on `/factonio` (`PATCH /api/plugins/factonio/repos/<slug>`, which requires `"confirmed": true`). Every successful update appends an immutable `update_repo` row to `trail.db` naming the changed fields and the actor (`human` Dashboard, `cli`, `orchestrator` agent tool). The safety/policy fields `merge_policy`, `publish_policy`, `generated_rebuild_command`, `gate_verify_on_ci`, `overlap_rebase_policy`, `default_rigor`, `design_approval`, `o11y_check` and `flag_audit` are owner-only: agent tools (`factonio_add_repo` / `factonio_update_repo`) and CLI runs inside the `factonio` worker profile refuse them, while the owner CLI and `PATCH /repos/{slug}` keep every field editable. The Retry limit is set only with `--max-retries N` / `max_retries` (an integer `>= 1`) on `add`, `update` / `edit`, `factonio_add_repo`, `factonio_update_repo` and `PATCH /repos/{slug}`, and is persisted as `max_retries` in `repos.json`; the retired `--max-fix-rounds` / `max_fix_rounds` input and invalid values fail closed with no write (CLI exit `2` / `1`, tool `ok: false`, HTTP `422`).

- **Retry limits:** `max_retries` defaults to the global `default_max_retries` (3) Retries per Unit after a rejected Verdict, CI failure, crash or timeout before Factonio escalates to you.
- **`overlap_rebase_policy`** (`strict` / `conflicts_only` / `inherit`): the Repository override, else the global default, else `strict`. `conflicts_only` lets the Merge Gate report trunk overlap as `overlap_allowed` only when GitHub reports the Change `MERGEABLE`; actual conflicts, workflow rebases and unknown mergeability stay blockers, and invalid config fails closed to `strict`.
- **`generated_rebuild_command`:** the operator rebuild command for linguist-generated files (e.g. `bun run build:desktop`), run without a shell during restack; set it with `--generated-rebuild-command CMD` and remove it with `--clear-generated-rebuild-command`.
- **`gate_verify_on_ci`** (`auto` / `always` / `never`): the remote CI pre-gate before AI Verification (see [Pipeline](pipeline.md#the-four-phases)); `inherit` clears the override.
- **`o11y_check` / `flag_audit`** (`off` / `on`, default `off`): owner-only per-Repository opt-ins set with `--o11y-check` / `--flag-audit` on `add` and `update` / `edit`, or `PATCH /repos/{slug}`. There is no global (`config.yaml`) level: an absent or invalid stored value reads as `off`. They are not clearable (`null`, `inherit` and other values fail with HTTP `422` and no write); `/v2` reports them with `source` `repo`, `default` or `invalid`.

## Harness (schema v4)

Onboard the Repository's verification Harness by asking your Hermes chat session to onboard `owner/repo`: the bundled `factonio:onboard` skill (`skills/onboard/`) is Adopt-First. It inspects the Repository's own task runners (`Makefile`, `justfile`, `Taskfile.yml`), CI configs (`.github/workflows/`, `.gitlab-ci.yml`) and environment managers (`mise.toml`, `.devcontainer/`), confirms `setup_steps`, required and optional hooks, `watched_files`, `cache_env`, `regenerable_dirs` and the `runtime` runner with you via `clarify`, and writes a thin schema v3 `.factonio/harness.json` + `.factonio/verify.md` that wraps those existing commands verbatim. Stack Packs (`adapters/stacks/*.yaml`) supply fallback hooks only where the Repository has none. The `runtime` runner is `host` by default; opt in to `mise` (`config_file`, `tools`) or `devcontainer` (`config_path`, `workspace_folder`) only when the Repository already uses that environment, and Build and Behavior Check Cards then carry matching wrapper instructions. Nothing runs until you approve it.

```bash
hermes factonio harness approve owner/repo
hermes factonio harness check owner/repo --run-doctor --run-hooks --json
```

Then ask your Hermes chat session to build a feature or fix an issue on `owner/repo` — Factonio's Orchestrator coordinates Define, optional Design, parallel Build, isolated Verify, and the Merge Gate automatically.

A schema v4 `.factonio/harness.json` (`harness init` writes v4; a v3 manifest stays fully supported without `toolkit` / `gap_waivers` / the schema-v4-only kinds) declares:

- **`runtime`:** the Env Runner (`host` by default, or `mise` / `devcontainer`; see below).
- **`setup_steps`:** argv install steps with a `cwd` (e.g. `["npm", "ci"]`). Every setup step runs with `HUSKY=0` by default so a `prepare` script cannot rewrite the checkout's `core.hooksPath`; override it with an `env HUSKY=1 ...` argv prefix.
- **`cache_env`:** tool caches redirected to `{cache_dir}/<name>`. `{cache_dir}` is one persistent per-repository root, `<root HERMES_HOME>/plugin-data/factonio/caches/<sha256(approval key)[:16]>/` (mode `0700`), shared by setup, hooks, read-only probes and later runs. Each name a matched Stack Pack declares in `slotted_cache_env` (today only `js_ts`'s `NPM_CONFIG_CACHE`: npm/npx unpack without locking) resolves to a persistent `slot-<n>` subdirectory each setup run and each hook holds an exclusive `flock` on while it runs (the lowest free of 8, so sequential runs reuse `slot-0` while setup, concurrent hooks and overlapping runs never share one; a throwaway directory when all are busy). Every other name stays shared because its tool locks or writes atomically on its own. Under the `devcontainer` runtime the root maps to `/tmp/factonio-cache-<id>` inside the session container, which is removed afterwards, so those caches last one session only. A symlinked, non-directory, foreign-owned or unwritable root (or such an existing component below it on any declared `cache_env` path) falls back, with one warning, to a throwaway directory shared by the setup, hooks and read-only probes of one check (or standalone call) and removed afterwards. A component that turns into one mid-run fails that step closed; nothing is ever created through it. A manifest entry set to `null` (`"KEY": null`) opts out of that Stack Pack default, leaving the variable unset in setup, hooks and read-only probes.
- **`watched_files`:** gate-defining configs whose edits deserve review (CI workflows, lint / type / coverage configs).
- **`regenerable_dirs`:** build output to ignore (`dist`, `target`, `node_modules`).
- **`dep_cache`** (opt-in; absent or `null` is disabled): `{"trees"?, "max_entries"? (1-64, default 6), "max_bytes"? (1 GiB-1 TiB logical, default 20 GiB)}`. Each tree `{"installer", "dir", "lockfiles", "probes"?}` names the one setup step whose argv starts with `installer` and the dependency `dir` (relative to that step's `cwd`, pruned by `regenerable_dirs`, never `.venv`/`venv`/`__pypackages__`/`.tox`/`.nox`/`_build`/`deps`/`.bundle`/`vendor/bundle`) it builds from the listed lockfiles. Omitting `trees` uses the matched Stack Packs' defaults (`npm ci`, frozen/immutable `yarn install`, frozen `bun install` -> `node_modules`, keyed also by `package.json` and `node --version` / `bun --version`; `composer install` -> `vendor`, keyed also by `composer.json` and `php -r 'echo PHP_VERSION;'`; `go mod vendor` -> `vendor`, keyed by `go.sum` / `go.mod` and `go env GOVERSION`; setup refuses a git-tracked `vendor/` (`tracked_tree`) and seals only one that setup step generated, while gitignoring `vendor/` is a recommended repository prerequisite, not a runtime check, that keeps the untracked tree out of `git status`; never `pnpm` or a virtualenv), and the owner approval covers that selection, so editing `stack` alone needs re-approval (a Go repository that enabled `dep_cache` with `trees` omitted re-approves once for the `vendor` default). Because that Go key covers only `go.mod` / `go.sum` and the Go version, importing a new package from an already required module or editing a local `replace` target without touching either file can restore a stale `vendor/`: a repository relying on local `replace` directives should list explicit `trees` without the Go default or leave `dep_cache` off. A setup run keys each tree by the approval key, the steps up to it, the lockfile contents, each probe's first stdout line, the runner, the platform and the step environment (each `cache_env` entry by its template, not its resolved slot path); a hit copy-on-write clones the sealed snapshot (payload modes kept, plus owner write) from `{cache_dir}/deps/` into the checkout and skips that step, a clean miss runs it and seals the result. Only true copy-on-write clones are used (Linux `FICLONE`: e.g. btrfs, XFS with reflink; macOS APFS `clonefile`); anything unproven (no reflink, another filesystem, the `devcontainer` runtime, a throwaway cache root, a tracked or existing `dir`, a step that added, removed or changed any path outside `dir` (an empty directory included) or any git ref, index entry or git metadata, a snapshot embedding the checkout path) runs the step normally and records the fixed-key `dep_cache` setup receipt (`status`, `reason`, `trees`, `hydrated`, `sealed`). Enabling it, adding a tree, removing a lockfile or probe, or shortening an `installer` is gate loosening.
- **Hooks** (`static_check` / `architecture` / `code_health` / `property_test` / `mutation` / `formal_spec` / `visual_diff` / `o11y_check` / `flag_audit` / `custom`), each `required` or optional, with an optional `report` (see Report Parsers). `o11y_check` and `flag_audit` are delivered Phase 2 kinds: schema v4 only (a v3 manifest or a `verify.md`-only Harness fails with `hooks[<i>].kind '<kind>' requires a schema_version 4 harness.json`), run as ordinary command hooks and take no kind-specific keys.
- **`toolkit`** (optional, v4 only; non-gating metadata): `{<stack pack id>: {"adopted"?: [...], "recommended"?: [...]}}` keyed by the Stack Pack ids the `stack` tokens select (e.g. `python`). Each entry needs at least one non-empty, strictly ascending list of tool ids matching `^[a-z0-9][a-z0-9_.-]{0,63}$`, and no tool may be both adopted and recommended for one stack.
- **`gap_waivers`** (optional, v4 only): 1-64 `{"gap", "reason", "stack"?, "paths"?}` entries. `gap` is any hook kind but `custom`; `reason` is 1-500 printable characters without leading/trailing whitespace; `stack` is one of the manifest's Stack Pack ids; `paths` is 1-32 unique normalized Repository-relative globs outside `.git` and `.factonio`. No two entries share a (`gap`, `stack`) pair, and an all-stacks waiver (no `stack`) excludes stack-scoped waivers of the same `gap`. Nothing consumes waivers to skip a gate yet.

`harness init --force` keeps `toolkit` and `gap_waivers` verbatim, plus each prior `stack` token that selects a Stack Pack they reference but auto-detection no longer finds; it refuses (writing nothing, `--dry-run` included) when the regenerated manifest would not validate.

Live Harnesses are schema v3 or v4: a live schema v2 manifest fails closed (`schema_version 2 is retired`) in `harness check`, `audit`, `show` and Mechanical Verification before anything runs, so run `hermes factonio harness migrate <repo>`, which converts a schema v2 or v3 Harness to schema v4, keeping every key verbatim (`--dry-run --json` prints the full migrated manifest without writing, plus `from_schema_version`, `already_current` and an `approval_reminder` that is `null` when the approval digest is unchanged, as for v3 -> v4). `hermes factonio harness approve <repo>` pins the exact SHA-256 digest of the auto-executed commands; Doctor, hooks, read-only probes and Mechanical Verification refuse to run until the live digest matches, so re-approve after any Harness edit.

### Stack Packs

The 11 declarative Stack Packs in `adapters/stacks/*.yaml` (`cpp`, `dotnet`, `elixir`, `generic`, `go`, `js_ts`, `jvm`, `php`, `python`, `ruby`, `rust`) supply fallback hooks only where the Repository has none of its own, plus default `cache_env` entries and the `slotted_cache_env` subset of them that gets per-process slots:

- **`js_ts`:** `NPM_CONFIG_CACHE` (slotted), `YARN_CACHE_FOLDER`, `PNPM_STORE_DIR`, `BUN_INSTALL_CACHE_DIR`, `TURBO_CACHE_DIR`, `NX_CACHE_DIRECTORY` and `COREPACK_HOME`. `PLAYWRIGHT_BROWSERS_PATH` is not a default: redirecting it breaks hooks that rely on an ambient browser install, so declare it in the manifest only when a setup step runs `playwright install`.
- **`rust`:** `CARGO_TARGET_DIR` and `SCCACHE_DIR`, both shared: cargo locks its target directory itself, and slotting multi-GB targets 8x would waste disk. `SCCACHE_DIR` alone does not enable `sccache`: compiler-wrapper and toolchain-switch names (`RUSTC`, `RUSTDOC`, `CARGO_BUILD_RUSTC`, `CARGO_BUILD_RUSTDOC` and any `*_WRAPPER`, `*_LINKER` or `*_RUNNER` key, e.g. `RUSTC_WRAPPER`) are blocked in `cache_env`, so set the wrapper outside it, in a committed `.cargo/config.toml` (`build.rustc-wrapper`) or an `env RUSTC_WRAPPER=sccache` argv prefix.
- **`jvm`:** `GRADLE_USER_HOME` only. There is no Maven default: moving the Maven local repository needs `MAVEN_OPTS` or a `-Dmaven.repo.local` argument, which `cache_env` deliberately cannot express (`*_OPTS` names are blocked and values are `{cache_dir}` paths only), so the ambient `~/.m2` stays shared and warm.

Set a default to `null` in the manifest `cache_env` to opt out of it (a `null` slotted name is dropped from the slotted set too).

Each pack also declares its canonical `toolkit`: `{tool, kind, hook}` entries naming the capability that fills a hook kind and the starter hook that scaffolds it (`hook: null` is metadata only). `python`, `js_ts`, `go` and `rust` list their native tools; every other pack declares `toolkit: []`. A fresh `harness init` writes the manifest `toolkit` from it: per matched stack, `adopted` is every capability configured in the Repository (canonical or not, such as `tsc`; never a `tracing_sdks` library) and `recommended` is every canonical tool not adopted; a Repository with no matched Top-4 stack gets no `toolkit` key.

### Stack starter templates (Top-4)

Starter hooks are always scaffolded `optional`. Their configs and helpers are written only as flat files under `.factonio/`, copied byte-for-byte from `src/factonio/harness/templates/`, and never over an existing file without `--force`. When a stack scaffolds its own `code_health` hook, the generic jscpd `code-health` hook is dropped.

- **Python:** `lint-python` (ruff SARIF), `typecheck-python` (`uvx mypy .`, or `uvx mypy` when mypy is configured), `tests-python` (exclusive; pytest under coverage.py, writing `build/factonio/junit.xml` and the gated `coverage.json` report, copied to `build/factonio/coverage-python.json` because report gating deletes the report) and `code-health-python` (ruff `C901` complexity joined with that copy by `.factonio/crap_check.py`, failing when the copy is missing; `max_crap: 10` on changed functions). A repository with `tools/code_health_check.py` keeps it instead (`--no-dry --json`), and no `crap_check.py` is written.
- **JS/TS:** `lint-js` (oxlint SARIF with `--type-aware --type-check`), `typecheck-js` (`tsrs --noEmit`, also when the repository only has `tsc`), exclusive `tests-js` (vitest, or `bun test` when bun is the Node manager or `bun test` is configured; JUnit plus the gated `build/factonio/coverage/lcov.info` report, copied to `build/factonio/coverage-js.info`), `code-health-js` (oxlint complexity joined with that copy by `crap_check.py`, failing when the copy is missing) and `architecture-js` (dependency-cruiser ratcheted by `baseline_ratchet.py`). Always written: `crap_check.py` and `oxlint-complexity.json`; `oxlintrc.json` only without an adopted oxlint; `dependency-cruiser.cjs`, `dependency-cruiser-known-violations.json` (`[]`) and `baseline_ratchet.py` only without adopted dependency-cruiser rules (adopted rules get the ratchet over a root `.dependency-cruiser-known-violations.json` when it exists).
- **Go:** `lint-go` and `architecture-go` (depguard) run golangci-lint against `FACTONIO_BASE_REF` with SARIF to `build/factonio/`, using `.factonio/golangci.yml` (`gocyclo` at 15, depguard denying `io/ioutil`) unless the repository's own golangci config already enables that tool; `tests-go` (exclusive) runs gotestsum plus gcov2lcov for JUnit and `build/factonio/lcov.info` (its report, removed after gating), copied to `build/factonio/coverage-go.info`; `code-health-go` joins `.factonio/golangci-complexity.yml` gocyclo SARIF with that copy in `.factonio/crap_check.py` (`max_crap: 10`, changed functions only) and fails when the copy is missing.
- **Rust:** `lint-rust` (`cargo clippy --workspace --all-targets -D warnings` JSON piped through `clippy-sarif` to `build/factonio/clippy.sarif`), `tests-rust` (exclusive; `cargo llvm-cov --workspace --lcov` to the gated `build/factonio/lcov.info` report, copied to `build/factonio/coverage-rust.info` because report gating deletes the report), `deps-rust` (`cargo deny --config .factonio/deny.toml check bans licenses sources`, or `cargo deny check bans licenses sources` when `cargo-deny` is configured (`deny.toml`, `.deny.toml`, `.cargo/deny.toml` or `.config/deny.toml`): `--config` is a top-level cargo-deny option; advisories are not checked because they need the network) and `code-health-rust` (`cargo clippy --workspace --all-targets` `cognitive_complexity` SARIF joined with `build/factonio/coverage-rust.info` by `.factonio/crap_check.py`, failing when that copy is missing; `max_crap: 10`, `changed_only: true`). Starters: always `.factonio/clippy.toml` (`cognitive-complexity-threshold = 0`, read through `CLIPPY_CONF_DIR`) and `.factonio/crap_check.py`; `.factonio/deny.toml` (permissive license allow-list, `bans` with a commented `wrappers` crate-boundary example, unknown registries and git sources denied) only when no `deny.toml` is adopted.

### Env Runners

The `runtime` runner is `host` by default. `mise` (`config_file`, `tools`) and `devcontainer` (`config_path`, `workspace_folder`) are opt-in, for Repositories that already use that environment; they need the `mise` or `devcontainer` CLI with `docker` / `podman`, and run commands as explicit argv through `mise exec` or a `devcontainer` session container.

**Host-only boundaries:** a `mise` or `devcontainer` runtime only runs deterministic Harness commands (`setup_steps`, Doctor, hooks, read-only probes, `prove-red`). Git probes, gate-loosening detection, owner approval, hidden scenario isolation and every LLM worker session stay on the host. A `devcontainer.json` declaring the host-side `initializeCommand` is refused before anything spawns, session containers are removed afterwards, and any `runtime` edit invalidates owner approval.

### Gap waivers

A declared `gap_waivers` list is part of the owner approval digest: adding, editing (any field, `reason` included) or removing a waiver means `harness check --run-doctor --run-hooks` refuses to run until `hermes factonio harness approve <repo>` is re-run. A manifest without `gap_waivers` keeps its digest.

Relative to the base commit, `harness check` (`Error:`), `harness audit` (`Warning:`) and Mechanical Verification block gate loosening, listing the waiver labels (`<gap>` or `<gap>@<stack>`) in `gate_loosening.loosened_gap_waivers`. Each live waiver is compared with its covering committed waiver: the same (`gap`, `stack`), else the all-stacks waiver of that `gap`.

- **Loosening:** a waiver with no covering committed waiver (a new one, or a re-targeted `gap` / `stack`, including a dropped `stack`) is `adds gap waiver '<label>'`; removing `paths` or adding a glob not in the covering waiver's `paths` is `widens the paths of gap waiver '<label>'` (a committed waiver without `paths` covers every path); a changed waiver list that is invalid on either side (including a `stack` outside the manifest's effective Stack Packs, or a malformed `stack`) is `edits the committed gap_waivers`. Findings never echo `reason`, `paths` or an invalid `stack`.
- **Not loosening:** removing a waiver, removing a glob while keeping at least one, narrowing an all-stacks waiver to one stack without widening its paths, editing only `reason`, leaving an invalid `gap_waivers` list unchanged, and removing the live `gap_waivers` key (even when the committed list is invalid).

Adding or widening a waiver needs explicit spec authorization and a `factonio_log_decision` countersign; removing the waiver restores the gate. `harness audit` reports honored waivers (with `reason`) per category in its advisory `gap_report` and lists unhonored ones only by label in `gap_report.unhonored_waivers`, never echoing their `reason`.

### Stateful-core gaps

`harness audit --json` always carries an advisory `stateful_core` block (schema v1: `gap: "formal_spec"`, `severity: "advisory"`, `blocking: false`, `scanned_files`, `scan_truncated`, `gaps`, `covered`, `waived`, `unhonored_waivers`), whether the harness is present, missing, invalid, or the directory is not a git repository. It flags likely stateful-core files: tracked and untracked non-ignored regular, non-symlink `.py`, `.js` / `.mjs` / `.cjs` / `.ts` / `.mts` / `.cts`, `.go` and `.rs` files (no `.tsx`, `.jsx` or `.d.ts`; no dot segments, test, fixture, example, vendored, build or docs directories, harness skip dirs or `regenerable_dirs`; no test or generated file names). It reads at most the first 128 KiB of at most 4,000 files (sorted by path).

- **Flag rule:** a file is flagged when it has a transition signal (`transition_table`: an assignment to a `*TRANSITIONS` / `*Transitions` / `*transitions` identifier; `transition_fn`: a `transition*`, `next_state`, `apply_event`, `advance_state`, `set_state` or `change_state` function, camelCase too) and a state signal (`state_type`: a `*State` / `*Status` / `*Phase` / `*Stage` enum or type; `path_token`: a whole word such as `fsm`, `raft`, `ledger`, `lock`, `workflow`, `scheduler` or `state machine` in a directory or the file stem). `signals` keep that fixed order with the 1-based `line` of the first match (`null` for `path_token`).
- **Partition:** each flagged file is in exactly one list, sorted by `path`: `covered` when a `formal_spec` hook's `covers` glob matches it (`hooks` names them), else `waived` when an honored `formal_spec` gap waiver matches its stack and `paths`, else `gaps`. A waiver is honored only when the live `gap_waivers` list is valid and its label is not in `gate_loosening.loosened_gap_waivers`; such labels (or `gap_waivers` for an invalid list) are listed in `unhonored_waivers` and their files stay in `gaps`. `rationale` never echoes source text or a waiver `reason`.
- **Advisory only:** `stateful_core` never changes `drifted`, `severity`, `drift_classification`, `manifest_errors`, `warnings` or the exit code. With `gaps`, text output prints one `stateful_core_gaps:` line per file and an `Advisory (non-blocking):` recommendation: scaffold a model with `hermes factonio harness formal-starter` and cover the files with a `formal_spec` hook, or record an owner-approved `formal_spec` gap waiver. The scan is read-only and deterministic and never follows a symlink.

`harness audit` also always carries an advisory, non-blocking `gap_report` (schema v1): the ten categories `static_check`, `tests`, `architecture`, `code_health`, `property_test`, `mutation`, `formal_spec` (its fallback status follows `stateful_core`), `visual_diff`, `o11y_check` (`gap` with `adopt` / `waive` only when a configured `tracing_sdks` capability such as `opentelemetry-python` is detected, else `not_applicable`; a `gap` or `optional_only` status adds `scaffold` when a Stack Pack is `python`, `js_ts`, `go` or `rust`, see [O11y starters](#o11y-starters)) and `flag_audit` (`gap` with `waive` only when feature-flag signals are detected, else `not_applicable`) with a `gated` / `waived` / `optional_only` / `gap` / `not_applicable` / `planned` status and `adopt` / `scaffold` / `migrate` / `waive` actions, the Top-4 `toolkit` opportunities, the storage advisories decidable from Repository files, and `unhonored_waivers`. `harness init --dry-run --json` reports the feature-flag signals as `profile.feature_flags` (`detected`, `sdks` sorted by (`stack`, `name`), sorted `registries` and `registry_formats` mapping each of them to its format id; never written to harness.json): a root manifest of a detected Top-4 stack declaring an OpenFeature, LaunchDarkly, Unleash, Flagsmith or GrowthBook SDK (reported as `openfeature` / `launchdarkly` / `unleash` / `flagsmith` / `growthbook`; analytics SDKs such as PostHog are no signal; see the [Stack Support Matrix](../README.md#stack-support-matrix)), or a regular, non-symlink root `flags.json` / `.factonio/flags.json` of at most 1 MiB that is a strict-JSON (no NaN/Infinity) flag registry in one of three formats: `factonio` (a JSON object with integer `schema_version: 1` and a `flags` list), `openfeature_cli` (a CNCF OpenFeature CLI `flag-manifest.json`: a non-empty `flags` object whose every entry has a `flagType` of `boolean`, `string`, `integer`, `float`, `number` or `object` and a `defaultValue` key, `null` included) or `flagd` (a CNCF `flagd` `flags.json`: a non-empty `flags` object whose every entry has a `state` of `ENABLED` or `DISABLED`, a `variants` object and a string `defaultVariant`). Other top-level keys (`$schema`, `$evaluators`, `metadata`) are ignored; mixed OpenFeature CLI / `flagd` entries, an empty `flags` object, the `flagd` array form and any other shape are no registry. Like `stateful_core` it never changes the drift verdict, exit code or `trail.db` evidence and writes nothing.

### Formal starters

`hermes factonio harness formal-starter <repo> --stack python|js_ts|go|rust [--name <module>] [--dry-run] [--json]` writes a runnable starter kit for a `formal_spec` hook into `.factonio/formal/`: `<name>.qnt` (a Quint model of a three-phase job: `phase` `idle` -> `running` -> `done`, counters `started` / `completed`, actions `init`, `start`, `finish(ok)`, `reset`, `stutter`, `step`, invariant `safety_inv`), `<name>_trace.json` (a trace config for `harness verify-trace`) and `<name>_trace_emitter.<py|mjs|go|rs>`. `--name` defaults to `state_machine` and must match `^[a-z][a-z0-9_]{0,47}$` without being a Quint reserved word.

- **Emitters:** stdlib-only and directly runnable (`python3`, `node`, `go run`, or `rustc --edition 2021` then the binary; the exact command is `run_emitter`). Each prints the same 9-line demo trace (`demo_success`, `demo_retry`) as compact, sorted-key JSON lines (`args` omitted when empty, no `ts`), byte-identical across the four languages, and fails closed (writing nothing) on a non-identifier event or key, a bad `trace_id`, a trace not starting with an arg-less `init`, a value other than a bool, an integer within +/-(2^53-1), a printable-ASCII string without `"` / `\`, or a homogeneous list of those, a line over 65,536 bytes, or more than 2,000 records.
- **Never clobbers:** when any target path exists (a dangling symlink included) or `.factonio` / `.factonio/formal` is a symlink or not a directory, it writes nothing, exits 1 and reports `refused: true` with the blocking paths in `existing` (`REFUSED:`); a failed write removes every file and directory it created. `--dry-run` returns each file's `content` instead (`WOULD WRITE:`). `--force` is rejected.
- **Not a gate:** it never edits `harness.json`, registers a hook or adds a gap waiver. After adapting the model, the trace config and your emitter calls, the owner declares the `formal_spec` hook (`covers`, `sync_commit`, `trace_config`) and approves it.

### O11y starters

`hermes factonio harness o11y-starter <repo> --stack python|js_ts|go|rust [--dry-run] [--json]` writes exactly one file, `.factonio/o11y/otlp_capture.<py|mjs|go|rs>`: a zero-dependency, stdlib-only span capture (no OpenTelemetry SDK) that serializes OTLP/JSON for the `otel_traces` Report Parser. Repositories that already use an OpenTelemetry SDK can `adopt` its OTLP/JSON file export instead.

- **Capture API:** create a capture with a service name, start spans (name, optional attributes, optional parent), set attributes, end a span (optionally as an error), then serialize or write it. Spans use wall-clock nanoseconds and ids unique within the capture (OS CSPRNG; Rust hashes the time and a counter through `RandomState`); attribute values map string, bool, 64-bit integer and finite float to `stringValue`, `boolValue`, `intValue` and `doubleValue`, and anything else fails closed.
- **Demo:** run with no arguments (`run_demo`), each capture prints the same byte-identical OTLP/JSON document (one `service.name` resource, one trace with a 5 ms root span and a 2 ms child, no errors); `--out <path>` writes it instead, creating parent directories. `otel_traces` reads it as `spans: 2`, `traces: 1`, `error_spans: 0`, `orphan_spans: 0`, `duration_ms: 5.0`, `p95_duration_ms: 5.0`.
- **Suggested hook:** `--json` reports `ok`, `written`, `dry_run`, `repo`, `repo_path`, `stack`, `files` (`path`, `role: "capture"`, plus `content` with `--dry-run`), `run_demo`, `next_steps` and `suggested_hook`: a required `o11y_check` hook whose command runs the demo with `--out build/factonio/o11y/spans.json` and whose `report` is `{"parser": "otel_traces", "path": "build/factonio/o11y/spans.json", "required_attributes": ["service.name"]}`. Replace the demo with an instrumented run before the owner declares it in a schema-v4 `harness.json` and approves it.
- **Never clobbers:** an existing target (a dangling symlink included) or a symlinked or non-directory `.factonio` / `.factonio/o11y` writes nothing, exits 1 and reports `refused: true` with the blocking paths in `existing` (`REFUSED: ... (nothing written)`); so do `--force`, `--name`, a missing `--stack` and an unknown `--stack`. A failed write removes everything it created, `--dry-run` writes nothing (`WOULD WRITE:`), and it never edits `harness.json`.

### Report Parsers

A schema-v3 (or later) hook may declare `report` (`parser`: `sarif`, `mutation_v2`, `code_health`, `junit`, `lcov`, `coverage_py`, `flag_audit` or `otel_traces`, where only a `flag_audit` hook accepts `flag_audit` and only an `o11y_check` hook accepts `otel_traces`, both hook kinds needing a schema-v4 harness.json; a Repository-relative `path`; `thresholds`; `required_attributes` on `otel_traces` only), and then passes only when its command passes **and** the parsed report meets every threshold. Parsing always runs on the host, never inside a runner session: the parsers are zero-I/O, the report path is confined to the checkout (no `..`, absolute paths, `.git/` or `.factonio/`), opened without following any symlink, capped at 16 MiB, and a malformed, oversized or non-finite report fails closed (`ReportParseError`, `ok: false`). Every `report` is part of the owner approval digest (re-run `hermes factonio harness approve <repo>` after editing one), and a removed report, a changed parser or path, a weakened threshold or a dropped required attribute is flagged as gate loosening.

In a `code_health` report the `dry` (clone check) key is optional: without it `dry_failed` is `null`, and a present `dry` is validated strictly (`ran: true, ok: false` gives `1`, else `0`; an explicit `null` or non-boolean `ran` / `ok` fails closed). `max_dry_failed` defaults to `null` (unbounded), so a failed clone check gates only when a hook declares it; an explicit `max_dry_failed: 0` keeps the old behavior and fails closed (`dry_failed is undefined (null) but max_dry_failed is 0`) on a report without `dry`. Because the canonical default moved from `0` to `null`, a `code_health` hook that omitted `max_dry_failed` needs a one-time re-approval; one that declared it keeps its digest.

`junit` (JUnit XML, `.xml`, on `property_test` and `custom` hooks) recomputes `tests`, `passed`, `failures`, `errors` and `skipped` from every `<testcase>` at any depth under a `<testsuites>` or `<testsuite>` root, ignoring suite-level count attributes: a testcase with an `<error>` child is an error, else with `<failure>` a failure, else with `<skipped>` skipped, else passed. Failed and errored testcases are the findings (`<classname>.<name>: <message>`, with `path` / `line` from the testcase `file` / `line`). Defaults: `max_failures: 0`, `max_errors: 0`, `min_tests: 1`. A DOCTYPE, entity declaration, external or undefined entity reference, an unknown encoding, any other root element or a non-positive / non-decimal `line` fails closed.

`lcov` (LCOV tracefile, `.info` / `.lcov`) and `coverage_py` (coverage.py `coverage json`, `meta.format` 2 or 3, `.json`), both on `code_health`, `property_test` and `custom` hooks, expose each file's covered and missed line sets and recompute `file_count`, `line_count` (instrumented lines), `covered_line_count` and `line_coverage` (`100 * covered / instrumented`, `null` when nothing is instrumented) from the line records, ignoring the report's own `LF` / `LH` / `summary` / `totals`. Duplicate `lcov` records of one file merge: a line is covered when any record hits it. They publish `min_line_coverage` (default `null`); a percentage bound above `100` is a schema error. `lcov` fails closed on a record other than `TN:` outside an `SF` ... `end_of_record` block, a nested `SF`, a missing final `end_of_record`, an empty `SF` path, a non-positive `DA` line or negative / non-integer hit count, any line that is neither blank nor `TAG:value` / `end_of_record`, invalid UTF-8, NUL or no `SF` record; `coverage_py` on an unsupported `meta.format`, a missing or empty `files` object, non-list or non-positive-integer `executed_lines` / `missing_lines`, or a line listed as both.

Both coverage parsers also publish `min_changed_line_coverage` (default `null`). Only when it is bounded does the host gate diff the checkout from `merge-base(<base>, HEAD)` to the working tree, where `<base>` is `harness check --run-hooks --base <ref>`'s or Mechanical Verification's PR base and `HEAD` without one (`-U0`, no renames, added / modified lines; an untracked file counts as wholly changed), and intersect it with the report's line data: `changed_coverable_line_count` (changed lines the report instruments), `changed_covered_line_count` (those it hits) and `changed_line_coverage` (`100 * covered / coverable`, `100` when nothing coverable changed, so a docs-only diff passes). Uncovered changed lines are the findings (rule `uncovered_changed_line`, level `warning`, sorted by path then line). Report paths map to Repository-relative ones: relative paths are normalized (`./` stripped; any `..` never maps) and absolute ones must lie under the checkout root (as given or realpath'd); `.git/` and `.factonio/` never map, and a report with no file mapping into the Repository fails closed (`invalid`). Container-absolute paths never map, so `devcontainer` hooks must emit relative paths (e.g. coverage.py `relative_files = true`). A diff that cannot be computed (bad base, git error or timeout) fails the hook with `error_code` `diff_unavailable`. Unbounded, no diff runs and the three metrics stay `null`.

`flag_audit` (feature-flag audit report, `.json`, only on `flag_audit` hooks, which need a schema-v4 harness.json, so a schema-v3 harness cannot use it) reads strictly UTF-8 bytes (UTF-16 / UTF-32 fail closed) holding a JSON object with the integer `schema_version: 1`, a required `flags` list and a required `undeclared_references` list. Each flag has a non-blank `key` (unique) and a `status` (`active`, `permanent`, `stale` or `expired`), and optionally `owner` (string), `expires_at` (`YYYY-MM-DD`), `references_count` (integer >= 0), `has_default`, `tested_on` and `tested_off` (booleans); each undeclared reference is `{key, file, line?}` (`line` a positive integer). `as_of` (`YYYY-MM-DD`) is required whenever a flag declares `expires_at`. The metrics are recomputed from those items: `flag_count`; `undeclared` (undeclared references); `stale` (flags whose status is `stale` / `expired` or whose `expires_at` precedes `as_of`, while still referenced, i.e. `references_count` absent or positive); `missing_owner` (absent or blank `owner`); `missing_default` (`has_default` not `true`); and `untested_branches` (`active` / `permanent` flags without both `tested_on: true` and `tested_off: true`). Each counted item is a finding: `undeclared_flag` (with `path` / `line`), `stale_flag`, `missing_owner` and `missing_default` at level `error`, `untested_branch` at level `warning`. Defaults: `max_undeclared: 0`, `max_stale: 0`, `max_missing_owner: 0`, `max_missing_default: 0` and `max_untested_branches: null` (unbounded). Unknown keys are ignored; a wrong type, an explicit `null` on a known optional field, a duplicate flag `key`, an unknown status, or a date that is not a valid `YYYY-MM-DD` calendar date fails closed.

`otel_traces` (OTLP/JSON traces, `.json` / `.jsonl`, on `o11y_check` hooks only, which need a schema-v4 harness.json) reads one `ExportTraceServiceRequest` (`{"resourceSpans": [...]}`) or JSONL, one request per non-blank line (the OpenTelemetry Collector `file` exporter format). Metrics span the whole report: `spans`, `traces` (distinct trace ids), `error_spans` (`status.code` `2` / `STATUS_CODE_ERROR`), `orphan_spans` (a non-empty `parentSpanId` naming no span of the same trace anywhere in the report, so a parent exported on a later line is no orphan), `duration_ms` (the longest span) and `p95_duration_ms` (nearest rank, sorted durations at index `ceil(0.95 * n) - 1`); both durations are `null` without spans. Error and orphan spans are the findings (rules `error_span` / `orphan_span`, level `error`, message: the span name). Ids are hex (32 / 16 chars, any case) or protobuf-JSON base64 (24 / 12 chars) and compare as bytes; timestamps are JSON integers or decimal strings; omitted protobuf-JSON fields take their defaults. Defaults: `min_spans: 1`, `max_error_spans: 0`, `max_orphan_spans: 0`, `max_p95_duration_ms` and `max_duration_ms` unbounded. It fails closed on empty, non-UTF-8 or NUL input, a non-object document or line, a missing / non-list `resourceSpans`, legacy `instrumentationLibrarySpans` without `scopeSpans`, a span missing `traceId`, `spanId`, `startTimeUnixNano` or `endTimeUnixNano`, a malformed or all-zero id, a timestamp that is negative, non-integer or above `2**64 - 1`, `end < start`, an unknown `status.code`, an attribute without a non-empty string `key` or object `value`, or a duplicate `(traceId, spanId)`.

`required_attributes` (only `otel_traces` opts in; any other parser rejects it) is a list of 1–32 distinct non-empty printable strings of at most 128 characters, canonicalized sorted and carried in the canonical `report` only when declared, so every other report keeps its approval digest. Each key missing from some spans (on neither the span's nor its resource's `attributes`) is one violation, `` required attribute `<key>` is missing on <m> of <n> spans ``; dropping a committed key is gate loosening, adding one is free.

### Exclusive hooks

A schema-v3 hook may declare `"exclusive": true` (default `false`; any non-boolean is a schema error, and v2 / verify.md hooks may not declare it) when it cannot share the machine, e.g. a heavy build or a daemon-spawning tool. With parallel hooks (`--parallel-hooks`, `FACTONIO_PARALLEL_HOOKS=1` or Mechanical Verification), each exclusive hook runs alone first, in manifest order, then the other hooks share the bounded pool; without parallel hooks nothing changes. The report keeps manifest order. `exclusive` is a scheduling hint: it never changes the owner approval digest and toggling it is not gate loosening.

### Storage, caches and diagnostics

- **Throwaway checkout root:** Mechanical Verification and `prove-red` clone into `<root HERMES_HOME>/plugin-data/factonio/work/` (`0700`, owner-`flock`ed run directories, Mechanical Verification reusing `mv-slots/<id>/slot-<n>/`), so it shares a filesystem with `{cache_dir}` and `uv`, `pnpm`, `bun` and `yarn` link or clone from their caches instead of copying. A symlinked, foreign, group/other-accessible or unwritable `work/` (or `plugin-data/factonio/`) falls back to the system temp directory with one warning and `checkout_root: "temp_fallback"`.
- **Build Worktrees:** `hermes factonio harness setup .` runs the owner-approved `setup_steps` once in a linked Worktree with the registered Repository's caches, slots and runtime; `eval "$(hermes factonio harness env .)"` exports the same approved `cache_env` (slotted names and `null` opt-outs omitted) for ad hoc installs.
- **Housekeeping:** `hermes factonio cache status` is read-only (cache roots, `cache_env` and `deps/` logical bytes, busy slots, orphan roots, stale `work/` entries); owner-only `hermes factonio cache prune --deps|--orphans|--work|--tool-caches [--dry-run]` deletes only entries whose locks it takes without blocking. `hermes factonio worktrees --json` reports logical `size_bytes` / `local_bytes` / `regenerable_bytes` (copy-on-write clones and hardlinks may share extents), and `--strip-regenerable [--dry-run]` removes ignored regenerable trees from idle, unlocked linked Worktrees.
- **Diagnostics:** `hermes factonio harness check <repo> --json` adds an advisory `storage` block: `checkout_fs_matches_cache`, `work_root_fs_matches_cache`, `temp_is_memory_backed` (`tmpfs` / `ramfs` per `/proc/self/mountinfo`; `null` off Linux), `cow_clone` (`supported` / `unsupported` / `cross_device` / `unknown`, from one 4 KiB probe file cloned from `{cache_dir}` into `work/` and removed; `unknown` when either is absent or unsafe), `js_lockfile_packages` (keys of the root `package-lock.json` `packages`, read `O_NOFOLLOW` up to 32 MiB; larger counts as large), `dep_cache_plan` (`disabled` / `planned` / `unmatched`), `cargo_target_dir` (`shared` / `slotted` / `unset`; `null` without a root `Cargo.toml`) and `advisories` (both plan facts `null` for an invalid manifest). Codes: `cross_fs_checkout_cache`, `work_root_fallback`, `cow_unavailable`, `large_npm_repo_consider_pnpm_or_bun` (at least 1,000 packages installed with `npm ci` / `npm install`) and `playwright_browsers_cache_opt_in` (Playwright without `PLAYWRIGHT_BROWSERS_PATH` in `cache_env`), then the warm-cache codes, judged against the effective `cache_env` (Stack Pack defaults minus `null` opt-outs plus manifest entries) and never for an invalid manifest: `setup_without_cache_env` (setup steps with an empty `cache_env`), `dep_cache_opt_in` (`dep_cache` off while a Stack Pack default tree would plan, unless `cow_clone` is `unsupported` / `cross_device`), `dep_cache_unmatched` (`dep_cache` on but planning no tree, or ambiguously), `uv_cache_opt_in` (a `uv sync` / `uv pip` step without `UV_CACHE_DIR`), `uv_link_mode_clone` (such a step without `--link-mode` while `cow_clone` is `supported`), `go_cache_opt_in` (a root `go.mod` without both `GOCACHE` and `GOMODCACHE`), `cargo_target_dir_opt_in` (a root `Cargo.toml` without `CARGO_TARGET_DIR`) and `sccache_not_wired` (a root `Cargo.toml` with `SCCACHE_DIR` but no `build.rustc-wrapper` / `build.rustc-workspace-wrapper` in `.cargo/config.toml` or `.cargo/config` and no `RUSTC_WRAPPER=` / `RUSTC_WORKSPACE_WRAPPER=` in a setup, hook or phase command; a symlinked, unreadable, over-1-MiB or malformed config is unknown and never warrants it). Root `go.mod` / `Cargo.toml` count only as regular files (never symlinks). Text mode prints `advisory:` lines. `harness init --dry-run --json` reports the two Repository-file ones as `storage_advisories`. Advisories never change `ok`, `valid`, `errors` or `warnings`, and nothing is written to the checkout.

| Filesystem | `dep_cache` snapshots | Package-manager stores |
| --- | --- | --- |
| Linux btrfs, XFS (`reflink=1`); macOS APFS | Copy-on-write clones (`FICLONE` / `clonefile`) | Clones or hardlinks when on the `{cache_dir}` filesystem |
| Linux ext4, tmpfs, overlayfs | Bypassed (`cow_unsupported` / `cross_device`); setup runs normally | Same-filesystem hardlinks only |

Maven keeps the ambient `~/.m2` (see `jvm` above).

### Fast setup recipes

Merge a fragment into the schema v4 `.factonio/harness.json` that `harness init` writes for that stack, then re-approve. The `Silences:` line lists the `storage.advisories` codes it clears. `cache_env` holds only `{cache_dir}` paths, so literal knobs (`--link-mode`, the `sccache` wrapper) go in argv or committed tool config. `tests/test_stack_pack_contracts.py` validates every fragment and its `Silences:` line against a matching Repository fixture.

#### Python (`uv`)

```json
{
  "setup_steps": [{"cwd": ".", "argv": ["uv", "sync", "--frozen", "--link-mode=clone"]}],
  "cache_env": {"UV_CACHE_DIR": "{cache_dir}/uv"}
}
```

Silences: `setup_without_cache_env`, `uv_cache_opt_in`, `uv_link_mode_clone`.

`--link-mode=clone` makes `uv` clone packages copy-on-write from the shared `UV_CACHE_DIR` into `.venv`, so a warm `uv sync` copies almost nothing. Declare no `dep_cache` tree: a virtualenv (`.venv`, `venv`, `__pypackages__`) embeds absolute interpreter and checkout paths, and validation rejects it as a tree `dir`.

#### JS/TS (`bun` or `pnpm`)

```json
{
  "setup_steps": [{"cwd": ".", "argv": ["bun", "install", "--frozen-lockfile"]}],
  "cache_env": {"BUN_INSTALL_CACHE_DIR": "{cache_dir}/bun"},
  "dep_cache": {}
}
```

Silences: `setup_without_cache_env`, `dep_cache_opt_in`.

`dep_cache: {}` selects the `js_ts` default `bun install --frozen-lockfile` -> `node_modules` tree: a hit clones the sealed `node_modules` (relative `.bin` symlinks only) copy-on-write and skips the install.

```json
{
  "setup_steps": [{"cwd": ".", "argv": ["pnpm", "install", "--frozen-lockfile", "--prefer-offline"]}],
  "cache_env": {"PNPM_STORE_DIR": "{cache_dir}/pnpm-store", "PNPM_CONFIG_STORE_DIR": "{cache_dir}/pnpm-store",
                "NPM_CONFIG_STORE_DIR": "{cache_dir}/pnpm-store"}
}
```

Silences: `setup_without_cache_env`.

Declare no `dep_cache` for `pnpm`: it writes the store path into `node_modules/.modules.yaml` and the checkout path into `node_modules/.pnpm-workspace-state-v1.json`, so every seal would refuse (`baked_path`). It links from the shared `{cache_dir}/pnpm-store` instead: pnpm 11+ reads `PNPM_CONFIG_STORE_DIR`, pnpm 10 (and older npm-config-reading releases) reads `NPM_CONFIG_STORE_DIR`, and `PNPM_STORE_DIR` keeps the `js_ts` Stack Pack default on the same store.

#### Go

```json
{
  "setup_steps": [{"cwd": ".", "argv": ["go", "mod", "vendor"]}],
  "cache_env": {"GOCACHE": "{cache_dir}/go-build", "GOMODCACHE": "{cache_dir}/go-mod"},
  "dep_cache": {}
}
```

Silences: `setup_without_cache_env`, `go_cache_opt_in`, `dep_cache_opt_in`.

`dep_cache: {}` selects the `go` default `go mod vendor` -> `vendor` tree. Use it only when `vendor/` is gitignored (a tracked `vendor/` is never hydrated: `tracked_tree`), generated by that setup step, and the cache sits on a copy-on-write filesystem. Otherwise, or with local `replace` directives (see `dep_cache` above), drop `dep_cache` and run `["go", "mod", "download"]`: `GOMODCACHE` and `GOCACHE` alone keep modules and builds warm.

#### Rust (`sccache`)

```json
{
  "setup_steps": [{"cwd": ".", "argv": ["cargo", "fetch", "--locked"]}],
  "cache_env": {"CARGO_TARGET_DIR": "{cache_dir}/cargo-target", "SCCACHE_DIR": "{cache_dir}/sccache"}
}
```

```toml
# .cargo/config.toml (committed)
[build]
rustc-wrapper = "sccache"
```

Silences: `setup_without_cache_env`, `cargo_target_dir_opt_in`, `sccache_not_wired`.

`cache_env` blocks `RUSTC_WRAPPER`, so wire `sccache` outside it: the committed `.cargo/config.toml` above (every `cargo` call, contributors included, then needs `sccache` installed), or an `env RUSTC_WRAPPER=sccache` argv prefix on the setup steps and hook commands that compile.

## Local storage

Factonio stores registered Repositories in `<HERMES_HOME>/plugin-data/factonio/repos.json`, per-Workstream Specifications, designs, and reports under `<HERMES_HOME>/plugin-data/factonio/runs/`, and the append-only Decision Trail in `<HERMES_HOME>/plugin-data/factonio/trail.db`. `hermes factonio add` clones a Repository (unless `--no-clone`) to `--path` or `<repos_root>/<path>` (e.g. `<repos_root>/<owner>/<name>` or `<repos_root>/group/subgroup/repo`; default `~/dev`; an existing `<repos_root>/<name>` checkout whose `origin` is the same Repository is reused, and a path claimed by another registered Repository or occupied by an unrelated checkout fails closed), and Build works in git Worktrees under that checkout.
