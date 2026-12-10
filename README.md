<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/banner.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/images/banner-light.svg">
    <img src="docs/images/banner.svg" width="100%" alt="Factonio, an Omnim project: a pure-Hermes software factory that takes a GitHub issue to a merged pull request">
  </picture>
</p>

**Pure-Hermes, phase-based software factory plugin for any GitHub, GitLab or local Git repository.**
Define, optional UI Design, parallel git-Worktree Build, and mutually isolated Code Check + Behavior Check Verify — using only [Hermes Agent](https://github.com/NousResearch/hermes-agent), `git`, and your forge's CLI (`gh` for GitHub, `glab` for GitLab, nothing more for a local Repository).

[![CI](https://github.com/omnim-ai/factonio/actions/workflows/ci.yml/badge.svg)](https://github.com/omnim-ai/factonio/actions/workflows/ci.yml)
[![Hermes Upstream](https://github.com/omnim-ai/factonio/actions/workflows/hermes-upstream.yml/badge.svg)](https://github.com/omnim-ai/factonio/actions/workflows/hermes-upstream.yml)
[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**[Quick Start](#quick-start)** · **[How It Works](#how-it-works)** · **[Desktop UI](#desktop-ui)** · **[Stack Support](#stack-support-matrix)** · **[Guides](#guides)** · **[Develop & Contribute](#developing-and-contributing)**

![Animated walkthrough of Factonio taking an issue from Define and Design through parallel Build, an isolated Behavior Check catch, Retry 1, a Verify pass, and PR merge in Hermes Desktop](docs/images/demo-workflow.gif)

*End-to-end Factonio Workstream in Hermes Desktop: Define → Design → Build → isolated Code Check + Behavior Check Verify → bounded Retry → exact-HEAD Merge Gate.*

## Choose your starting point

| Run Factonio on your Repositories | Tune cross-model Verify | Develop or contribute |
|---|---|---|
| [Quick Start](#quick-start) | [Configure phase models](#3-configure-phase-models) | [Work guide](AGENTS.md) |
| Install the plugin, initialize the headless `factonio` worker profile, and register a GitHub, GitLab or local Repository. | Assign distinct models to the Build slot (`factonio_build`) and `factonio_verify` in Hermes Auxiliary Models. | Run the clean-room test suite locally, inspect the Desktop UI harness, and run the checks in [AGENTS.md](AGENTS.md). |

## How it works

Factonio runs software delivery on a dedicated headless `factonio` worker profile across four Phases:

![Factonio pipeline: Define, optional Design, parallel Build, isolated Code Check and Behavior Check behind an Information Barrier, then the exact-HEAD Merge Gate](docs/images/architecture.svg)

1. **Define** writes `spec.md`, the Acceptance Contract `acceptance.md` and hidden prose Holdouts.
2. **Design** (optional, UI only) builds pure-Hermes previews, or opts in to Claude Design.
3. **Build** runs each Unit as a `[build]` Card in a parallel git Worktree and opens a Change.
4. **Verify** first runs zero-LLM Mechanical Verification (Harness + Formal Check) on the exact `head_sha`, records a `mechanical_verify` receipt and fails fast with no AI check; `gate_verify_on_ci` (`auto` / `always` / `never`) adds a remote CI pre-gate. Then a Code Check and a Behavior Check run in parallel, isolated by the **Information Barrier**. Rejections trigger bounded Retries; the Merge Gate lands only the exact verified `head_sha`.

Details: [docs/pipeline.md](docs/pipeline.md).

## Desktop UI

A zero-build Hermes Desktop UI (`desktop/plugin.js`) adds a Metrics Dashboard at `/factonio` (Overview, Decisions, Repositories), an inline Repository settings editor, a docked **Factonio** sidebar tab and a Settings page ([details](docs/cli-and-tools.md#desktop-ui)):

![Factonio Dashboard Overview tab with governance alerts, KPI cards, the Trends strip and Phase Durations](docs/images/dashboard.png)

![Factonio Inbox tab: a "Needs you" list with a ready-to-land Change expanded to its detail and Inspector link, a harness approval, and a "Being handled" rejection whose countersign waits on a retry](docs/images/inbox.png)

![Animated walkthrough of editing a registered Repository inline on the Factonio Repositories tab](docs/images/demo-repo-editor.gif)

| Docked Factonio Sidebar Tab | Settings → Plugins → Factonio |
|:---:|:---:|
| ![Factonio sidebar tab beside Files showing delivery Units on a signal spine, a Unit waiting on a reply, and folded blocked and rejected Units with one-line attention summaries](docs/images/sidebar.png) | ![Settings Plugins Factonio page showing the Verification Panel status, Phase Models and Agent settings](docs/images/settings.png) |

## Quick start

### Prerequisites

- [Hermes Agent](https://github.com/NousResearch/hermes-agent) installed and configured
- `git`, plus `gh` (GitHub) or `glab` (GitLab), authenticated; a local Repository needs only `git`
- Optional: the `claude` CLI, only for opt-in `design_provider: claude-design`
- Linux or macOS; Windows only via WSL2, with Hermes home and Repositories on the Linux filesystem (e.g. under `~/`), not `/mnt/c/`. Native Windows is unsupported: Factonio refuses to load there with an actionable message

### 1. Install and enable the plugin

```bash
hermes plugins install https://github.com/omnim-ai/factonio
hermes plugins enable factonio
```

In Hermes Desktop, toggle **Factonio** on under **Capabilities → Plugins** to enable the dashboard, sidebar tab, Settings page and status bar pill.

### 2. Initialize the headless worker profile

```bash
hermes factonio init --apply-config
hermes factonio doctor
```

### 3. Configure phase models

| Slot | Phase |
|---|---|
| `factonio_define` | Define |
| `factonio_design` | Design (optional) |
| `factonio_build` | Build |
| `factonio_verify` | Verify: use a **different vendor family from Build** |
| `factonio_watchdog` | Stall triage (optional) |
| `factonio_summary` | Plain-English summaries (opt-in) |

Set them in `hermes model` → **Auxiliary Models**, then check with `hermes factonio models`.

### 4. Register a Repository

```bash
hermes factonio add owner/repo                              # GitHub
hermes factonio add https://gitlab.com/group/subgroup/repo  # GitLab
hermes factonio add --local --path ~/src/app                # local Git checkout
```

Then ask your Hermes chat session to onboard `owner/repo` and build a feature on it. Edit settings anytime with `hermes factonio update`; see [docs/configuration.md](docs/configuration.md).

## Stack Support Matrix

| Capability | Python (`python`) | JS/TS (`js_ts`) | Go (`go`) | Rust (`rust`) |
|-|-|-|-|-|
| Lint & Types (SARIF) — `static_check` | `ruff`, `mypy` | `oxlint`, `tsrs` | `golangci-lint`, `go-vet` | `cargo-clippy`, `clippy-sarif` |
| Tests & Coverage (`junit` / `lcov` / `coverage_py`) — `custom` | `pytest`, `coverage-py` | `vitest`, `bun-test` | `gotestsum`, `gcov2lcov` | `cargo-llvm-cov` |
| Dependency Rules — `architecture` | `python-ast-invariants`, `import-linter` | `dependency-cruiser` | `depguard` | `cargo-deny`, `rust-workspace` |
| Code Health / CRAP (no forced DRY) — `code_health` | `ruff` | `oxlint` | `gocyclo` | `cargo-clippy` |
| Property Tests — `property_test` | `hypothesis` | `fast-check` | `go-fuzz` | `proptest` |
| Mutation — `mutation` | `mutmut` | `stryker` | `gremlins` | `cargo-mutants` |
| Fast Setup & CoW Caches ([recipes](docs/configuration.md#fast-setup-recipes)) | uv clone | bun CoW | Go caches | sccache |
| Formal Trace Starters | `--stack python` | `--stack js_ts` | `--stack go` | `--stack rust` |
| Phase 2 seams (`o11y_check`, `flag_audit`) | Reserved | Reserved | Reserved | Reserved |

**Adopt-First fallback:** `cpp`, `dotnet`, `elixir`, `generic`, `jvm`, `php`, `ruby` adopt your checks ([Stack Packs](docs/configuration.md#stack-packs)).

## Guides

- [Pipeline](docs/pipeline.md): Phases, Verify, Retries, publishing, Verification Panels, Arena, Formal Backends
- [Configuration](docs/configuration.md): phase models, Repository settings, Harness, Stack Packs, Env Runners
- [CLI, tools and API](docs/cli-and-tools.md): every subcommand, agent tool, skill and HTTP route
- [Compatibility](docs/compatibility.md): canonical names and historical read compatibility
- [ARCHITECTURE.md](docs/ARCHITECTURE.md), [SECURITY.md](SECURITY.md), [THREAT_MODEL.md](docs/THREAT_MODEL.md), [AGENTS.md](AGENTS.md)

## Security, permissions, and local storage

Factonio runs with your OS user's permissions:

- **Subprocesses:** `git`, `gh`, `glab` (pinned via `GITLAB_HOST`), your Repositories' own commands, and the `claude` CLI only with `design_provider: claude-design`. It never reads `~/.claude/`.
- **Env Runners:** opt-in `mise` / `devcontainer` runtimes run only Harness commands; gates and LLM sessions stay on the host, and `initializeCommand` is refused.
- **Hook reports:** opt-in `sarif`, `mutation_v2`, `code_health`, `junit`, `lcov` and `coverage_py` reports are parsed on the host only and fail closed.
- **Formal backends:** `quint` by default, opt-in `tlc`; neither writes the checkout.
- **Forge operations:** `gh` / `glab` push, open, close and merge Changes per `publish_policy` / `merge_policy`, both `ask` by default.
- **Worker profile:** `hermes factonio init` creates a separate `factonio` profile with `approvals.mode: off`.
- **Root config:** Kanban settings are written only with `--apply-config`.
- **Local storage:** `<HERMES_HOME>/plugin-data/factonio/` holds `repos.json`, `runs/` and `trail.db`.

See [SECURITY.md](SECURITY.md) for the full trust model and how to report vulnerabilities.

## Developing and contributing

Contributions are welcome — bug reports, skills, Orchestrator/Watchdog fixes, Desktop UI, tests and docs.

```bash
git clone git@github.com:omnim-ai/factonio.git
cd factonio
ln -sfn "$PWD" "${HERMES_HOME:-$HOME/.hermes}/plugins/factonio"
hermes plugins enable factonio
python3 tools/run_tests.py
```

The full suite needs a Hermes Agent checkout and Node 22.15+, and every test runs in an isolated temporary `HERMES_HOME` (`tests._env.isolated_hermes_home()`), never your real `~/.hermes`. Read **[AGENTS.md](AGENTS.md)** for every check (`bun run desktop:*`; Desktop source lives in `src/desktop/`) and `python3 tools/capture_readme_media.py --capture` for README media. See **[GitHub Releases](https://github.com/omnim-ai/factonio/releases)** for release history.

## Acknowledgments

Special thanks to **Lauren Tan ([@poteto](https://x.com/poteto))** and **[pstack](https://github.com/cursor/plugins/tree/main/pstack)** (MIT License). Factonio's worker contract and phase skills adapt several pstack engineering patterns:

- **Worker execution contract:** the card's acceptance bar is the whole bar, autonomy on reversible choices, and no blocking on pre-existing base defects.
- **Define rigor:** data-shape-first design, an Architect step with two candidate shapes, empirical prototypes, a Throughput Checkpoint before the Unit DAG, and binary-search bug diagnosis.
- **Build discipline:** the Attack the Premise circuit breaker, skeptical review-thread triage with prompt-injection hygiene, comment hygiene, and a short PR briefing template.
- **Verify and Merge Gate rigor:** run-proven findings, blast-radius proof, base-vs-PR attribution, tri-state `pass`/`reject`/`inconclusive` Verdicts, the tiered Merge Gate, live merge readback, and `git patch-id` verdict continuity.
- **Observability, audit & liveness adaptations:** `show-me-your-work` (the append-only `trail.db` Decision Trail and `factonio_log_decision`), `ketchup` (decision-ready human handoffs in the Orchestrator skill), `/correct` (the retro's recurring-mistake mining, enforcement ladder, and prove-it-fails rule, plus Escaped Regression Verification Gap Analysis), `worktree-audit.sh` (safety-bucketed worktree audit and opt-in pruning), and side-effect liveness (Watchdog progress detection beyond heartbeats).
- **Stacked PR & Verification Panel adaptations:** stacked PR landing (`base_branch` / `stack_parent_change_id` Build Cards and `--onto` restacks in a throwaway Worktree with `git patch-id` Verdict continuity via `factonio_restack_change`), and an opt-in multi-model Verification Panel (`rigor: high` Verify fanned out across distinct vendor families with fail-closed consensus via `factonio_evaluate_panel`).

pstack's copyright and permission notice is reproduced in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Setting this up for your team

Factonio is free and MIT-licensed. If you want help deploying a software factory in your team's Repositories, tuning the pipeline for your codebase, or figuring out broader AI adoption in your engineering workflow, reach out at [tony@omnim.ai](mailto:tony@omnim.ai) or connect on [LinkedIn](https://www.linkedin.com/in/antolourenco).

## Affiliation and trademarks

Factonio is an **independent open-source project by [Omnim AI](https://github.com/omnim-ai)**. It is built for compatibility with [Hermes Agent](https://github.com/NousResearch/hermes-agent) and is not officially affiliated with, endorsed by, or sponsored by Nous Research.

## License

Licensed under the [MIT License](LICENSE).
