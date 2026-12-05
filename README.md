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

**[Quick Start](#quick-start)** · **[How It Works](#how-it-works)** · **[Desktop UI](#desktop-ui)** · **[Develop & Contribute](#developing-and-contributing)**

![Animated walkthrough of Factonio taking an issue from Define and Design through parallel Build, an isolated Behavior Check catch, Retry 1, a Verify pass, and PR merge in Hermes Desktop](docs/images/demo-workflow.gif)

*End-to-end Factonio Workstream in Hermes Desktop: Define → Design → Build → isolated Code Check + Behavior Check Verify → bounded Retry → exact-HEAD Merge Gate.*

## Choose your starting point

| Run Factonio on your Repositories | Tune cross-model Verify | Develop or contribute |
|---|---|---|
| [Quick Start](#quick-start) | [Configure phase models](#3-configure-phase-models) | [Work guide](AGENTS.md) |
| Install the plugin, initialize the headless `factonio` worker profile, and register a GitHub, GitLab or local Repository. | Assign distinct models to the Build slot (`factonio_build`) and `factonio_verify` in Hermes Auxiliary Models. | Run the clean-room test suite locally, inspect the Desktop UI harness, and run the checks in [AGENTS.md](AGENTS.md). |

## How it works

Factonio runs autonomous software delivery on a dedicated headless `factonio` worker profile across four explicit Phases, with a strict **Information Barrier** during Verify to prevent confirmation bias and test overfitting:

![Factonio pipeline: Define, optional Design, parallel Build, isolated Code Check and Behavior Check behind an Information Barrier, then the exact-HEAD Merge Gate](docs/images/architecture.svg)

1. **Define (`factonio:define`)** explores the Repository, writes the **Specification** `spec.md` (acceptance criteria, technical plan, and a parallel Unit DAG) and the public **Acceptance Contract** `acceptance.md`, and authors hidden prose **Holdouts** (behavioral scenarios) under `holdout/`.
2. **Design — Optional UI/UX (`factonio:design`)** runs when a Unit touches UI (`has_ui: true` or on request). By default (`design_provider: hermes`) it builds pure-Hermes HTML/CSS previews; set `design_provider: claude-design` to opt in to supervising interactive Claude Design (`/design`) through the `claude` CLI on `PATH`.
3. **Build — Parallel (`factonio:build`)** dispatches independent Specification Units as `[build]` Cards in parallel git Worktrees (reading `spec.md` and approved `design/` only — never `holdout/`), runs Repository tests, and opens Changes (GitHub pull requests or GitLab merge requests).
4. **Verify — Isolated & Parallel (`factonio:verify-code` + `factonio:verify-behavior`)** verifies every Change in two stages:
   - **Mechanical Verification (zero-LLM):** before any AI check runs, Factonio runs the Repository's **Harness** (Doctor, required hooks, read-only probes and Gate Loosening checks; hidden `holdout/` Holdouts are prose and never executed) and **Formal Check** on the exact `head_sha` in a throwaway worktree, plus an optional remote CI pre-gate set by `gate_verify_on_ci` (`auto`: wait for green CI only before `rigor: high` Verification Panels; `always`: wait for green CI before every AI check; `never`: local checks only, CI still enforced at the **Merge Gate**). It records a `head_sha`-pinned `mechanical_verify` receipt in the Decision Trail and spawns no AI check when it fails or is pending. A passing receipt also earns the fast path automatically (Behavior Check is skipped only when zero Holdouts exist).
   - **AI Verification** launches two concurrent, mutually isolated checks that never repeat what Mechanical Verification already proved on that commit:
     - **Code Check** (`[verify:code]`) inspects the Specification (`spec.md`) and `git diff` without ever seeing `holdout/`, spending its turns on Specification fidelity, semantics, blast radius and gate integrity (including `.factonio/formal/` models) instead of re-running tests, lint or type checks.
     - **Behavior Check** (`[verify:behavior]`) runs the built artifact against the Acceptance Contract and Holdouts (`holdout/`) without reading source code or diffs, executing only the non-deterministic checks (prose, interactive, exploratory and UI/visual scenarios); it is skipped entirely when the earned fast path applies.
   - On a rejected **Verdict**, Factonio runs bounded **Retries** (up to the Repository's `max_retries` limit; reporting only observable symptoms). Once forge CI (a `local` Repository has none) and both checks pass on the **exact live `head_sha`**, the Change lands with the Repository's `merge_method` (`squash` by default) when `merge_policy: auto`, or waits for your approval under the default `merge_policy: ask`.
   - **Local-first publishing (`publish_policy: ask`):** `publish_policy` and `merge_policy` default to `ask` (globals `default_publish_policy` / `default_merge_policy`); Repositories that already persist an explicit `auto` keep it. With `publish_policy: auto`, Build pushes its branch and opens the Change itself. With `publish_policy: ask`, Build commits only on a local Worktree branch (no `git push`, no `gh pr create` / `glab mr create`), both checks (and `rigor="high"` Verification Panels) verify the unpublished branch at its exact `head_sha`, and nothing reaches the forge until you approve. The Orchestrator then publishes that exact verified SHA with `factonio_publish_change` (`hermes factonio publish-change`), and the normal forge CI, **Merge Gate**, and `merge_policy` flow takes over. A `local` Repository never publishes: its verified branches land directly on the default branch with `factonio_land_change` (`hermes factonio land-change`).

Canonical domain terms and pipeline boundaries are enforced in `vocabulary.py` and `tests/test_architecture_invariants.py`.

## Desktop UI

Factonio ships a zero-build Hermes Desktop UI (`desktop/plugin.js`) using only public `@hermes/plugin-sdk` surfaces and live host theme tokens.

### Metrics Dashboard (`/factonio`)

Track Workstream throughput, Code Check vs Behavior Check pass rates, rework rate, post-merge Escaped Regression (escape) rate, high-Rigor Verification Panel outcomes (with disagreements highlighted), a Trends strip of long-term `trail.db` snapshots (inline-SVG sparklines for pass rate, Escaped Regression rate and throughput), per-phase median/P90 durations and a one-line model routing status on the **Overview** tab; the append-only Decision Trail (Key Decisions / Flagged / All presets, search, an audit findings banner, folded routine gate ticks, inline supersession chains, an Evidence Inspector and confirmation-gated human decisions) on the **Decisions** tab; and registered Repositories on the **Repositories** tab. Governance alerts (audit findings, same-vendor verification) sit above all three tabs, and `?tab=` deep-links to any of them:

![Factonio Dashboard Overview tab showing the Overview / Decisions / Repositories tabs, governance alerts for audit findings and a same-vendor Verification Panel, the range selector, the model routing strip, KPI cards including Verification Panels, the Trends strip and Phase Durations](docs/images/dashboard.png)

### Inline Repository Settings Editor

Edit any registered Repository's `default_branch`, `merge_policy`, `merge_method`, `publish_policy`, max Retries (`max_retries`), `design_provider`, `design_approval`, `default_rigor`, `gate_verify_on_ci`, or `generated_rebuild_command` directly in `/factonio` — inherited global defaults read as quiet text (choose `Inherit (…)` to clear an override), while per-Repository overrides show as solid pills:

![Animated walkthrough of editing a registered Repository inline on the Factonio Repositories tab](docs/images/demo-repo-editor.gif)

### Docked Right-Sidebar Tab & Settings

Monitor active Workstreams beside your chat transcript in the hideable **Factonio** tab docked next to **Files** — with a calm signal spine per delivery Unit (Build, Mechanical Verification, a unified AI Verification card with Code | Behavior cells, Merge Gate / Publish change / Merged), compact `All` / `Active` filters, semantic Git icons, attention callouts, PR shortcuts, Workstream Mode badges (`refactor`, `perf`, `investigate · read-only`), opt-in `/arena` Arena strips (candidate and judge vendors), high-Rigor Verification Panel strips (consensus, vendor lanes and a disagreement callout), and expandable Card detail drawers. With the opt-in `factonio_summary` model configured, Workstreams, Units and substantive Cards show human-readable names (raw slugs, PR numbers and branches stay in tooltips), callouts, Verification Panel disagreements and Merge Gate holds read as a plain-English headline plus 1–2 sentences, a collapsed Workstream or Unit that needs you shows a one-line attention subtitle (calm rows stay one line), and the Card drawer keeps the original text under **Raw details & diagnostics**; Settings shows the Summary slot as `Off (not configured)` until you set it:

| Docked Factonio Sidebar Tab | Settings → Plugins → Factonio |
|:---:|:---:|
| ![Factonio Right Sidebar tab beside Files with a compact All / Active header and Dashboard button, a collapsible framing strip, delivery Units on a static hairline spine (Build with a Retry chip, Mechanical Verification, a unified AI Verification card with Code and Behavior cells, Merge Gate with a Git icon), one contextual detail strip with a needs-input card and Reply in chat, and an amber Ready to publish Unit with a Publish change action](docs/images/sidebar.png) | ![Settings Plugins Factonio landing page showing the Verification Panel status above Phase Models (with the opt-in Summary row Off (not configured)), and Agent settings](docs/images/settings.png) |

## Quick start

### Prerequisites

- [Hermes Agent](https://github.com/NousResearch/hermes-agent) installed and configured
- `git`, plus the CLI of each forge you register: GitHub CLI (`gh`, authenticated via `gh auth login`) for GitHub or GitHub Enterprise, GitLab CLI (`glab`, authenticated via `glab auth login`) for GitLab; registering a local Repository needs only `git`, but on a fresh install with no registered Repository `hermes factonio doctor` (step 2) still checks `gh` and reports a failing `gh` row until a local Repository is registered or `gh` is installed
- Optional: the `claude` CLI on `PATH`, only if you explicitly opt in to interactive Claude Design (`/design`) for Design with `design_provider: claude-design`; the default `design_provider: hermes` needs nothing beyond Hermes

### 1. Install and enable the plugin

```bash
hermes plugins install https://github.com/omnim-ai/factonio
hermes plugins enable factonio
```

> If using Hermes Desktop, toggle **Factonio** on once under **Capabilities → Plugins** to enable the Desktop dashboard, docked sidebar tab, Settings page, and status bar pill.

### 2. Initialize the headless worker profile

```bash
hermes factonio init --apply-config
hermes factonio doctor
```

`hermes factonio init` creates the dedicated headless `factonio` profile (`approvals.mode: off`), links the Factonio plugin into it so workers resolve every `factonio:*` skill, and applies the recommended root Kanban settings (`kanban.dispatch_in_gateway: true`, `kanban.auto_decompose: false`).

### 3. Configure phase models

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

### 4. Register a Repository and start work

```bash
hermes factonio add owner/repo                                      # GitHub (github.com)
hermes factonio add https://gitlab.com/group/subgroup/repo          # GitLab (gitlab.com, nested groups)
hermes factonio add group/repo --host gitlab.internal:8443 --forge gitlab   # self-managed GitLab
hermes factonio add owner/repo --host ghe.example.com --forge github        # GitHub Enterprise
hermes factonio add --local --path ~/src/app                        # local Git checkout, no remote
```

Every Repository persists one `forge` (`github`, `gitlab` or `local`) in `repos.json`. It is inferred from `github.com` / `gitlab.com` URLs, a bare `owner/repo` (GitHub) and `--local` / `local/<name>` (local); a self-hosted URL or `--host` without `--forge` fails closed with no write instead of guessing. Every `glab` call pins `GITLAB_HOST` to the Repository's host (gitlab.com by default), so an ambient `GITLAB_HOST` never redirects it. A Change is a PR on GitHub, an MR on GitLab, and a branch on a `local` Repository (`change_id` is the number or the branch name).

Onboard the Repository's verification Harness by asking your Hermes chat session to onboard `owner/repo`: the bundled `factonio:onboard` skill (`skills/onboard/`) is Adopt-First. It inspects the Repository's own task runners (`Makefile`, `justfile`, `Taskfile.yml`), CI configs (`.github/workflows/`, `.gitlab-ci.yml`) and environment managers (`mise.toml`, `.devcontainer/`), confirms `setup_steps`, required and optional hooks, `watched_files`, `cache_env`, `regenerable_dirs` and the `runtime` runner with you via `clarify`, and writes a thin schema v3 `.factonio/harness.json` + `.factonio/verify.md` that wraps those existing commands verbatim. Stack Packs (`adapters/stacks/*.yaml`) supply fallback hooks only where the Repository has none. The `runtime` runner is `host` by default; opt in to `mise` (`config_file`, `tools`) or `devcontainer` (`config_path`, `workspace_folder`) only when the Repository already uses that environment, and Build and Behavior Check Cards then carry matching wrapper instructions. Nothing runs until you approve it:

```bash
hermes factonio harness approve owner/repo
hermes factonio harness check owner/repo --run-doctor --run-hooks --json
```

Then ask your Hermes chat session to build a feature or fix an issue on `owner/repo` — Factonio's Orchestrator coordinates Define, optional Design, parallel Build, isolated Verify, and the Merge Gate automatically.

### Edit Repository settings anytime

Adjust any registered Repository's settings without re-adding it (only passed flags change):

```bash
hermes factonio update owner/repo --merge-policy ask --max-retries 5
hermes factonio update owner/repo --publish-policy ask   # verify locally, publish PRs only on approval
hermes factonio update owner-repo --default-branch develop
hermes factonio update owner/repo --design-provider hermes --design-approval auto
hermes factonio update owner/repo --design-provider inherit   # revert to global default
hermes factonio update owner/repo --overlap-rebase-policy conflicts_only   # Merge Gate allows GitHub-MERGEABLE trunk overlap
hermes factonio edit owner/repo --merge-policy auto --json    # `edit` is an alias
```

You can also edit settings from chat via `factonio_update_repo`, or inline on `/factonio` (`PATCH /api/plugins/factonio/repos/<slug>`, which requires `"confirmed": true`). Every successful update appends an immutable `update_repo` row to `trail.db` naming the changed fields and the actor (`human` Dashboard, `cli`, `orchestrator` agent tool). The safety/policy fields `merge_policy`, `publish_policy`, `generated_rebuild_command`, `gate_verify_on_ci`, `overlap_rebase_policy`, `default_rigor` and `design_approval` are owner-only: agent tools (`factonio_add_repo` / `factonio_update_repo`) and CLI runs inside the `factonio` worker profile refuse them, while the owner CLI and `PATCH /repos/{slug}` keep every field editable. The Retry limit is set only with `--max-retries N` / `max_retries` (an integer `>= 1`) on `add`, `update` / `edit`, `factonio_add_repo`, `factonio_update_repo` and `PATCH /repos/{slug}`, and is persisted as `max_retries` in `repos.json`; the retired `--max-fix-rounds` / `max_fix_rounds` input and invalid values fail closed with no write (CLI exit `2` / `1`, tool `ok: false`, HTTP `422`).

## CLI and agent tools reference

### CLI subcommands (`hermes factonio ...`)

| Command | Purpose |
|---|---|
| `hermes factonio init [--apply-config] [--workers N] [--force] [--force-link]` | Create or update the headless `factonio` worker profile and plugin link (refuses to link a persistent profile to an ephemeral worktree/workspace/scratch checkout unless `--force-link`) |
| `hermes factonio doctor [--json]` | Check `git`, the forge CLIs your Repositories need (`gh` / `gh auth` when a GitHub Repository is registered or none is, `glab` / `glab auth` when a GitLab one is; nothing extra for `local`), worker profile, Kanban config, and cross-model setup |
| `hermes factonio add <repo> [--forge github\|gitlab\|local] [--host HOST[:PORT]] [--local] [--path DIR] [--merge-policy auto\|ask] [--merge-method squash\|merge\|rebase] [--publish-policy auto\|ask] [--max-retries N] [--overlap-rebase-policy strict\|conflicts_only]` | Register a GitHub (`owner/repo`, URL, or `--host` + `--forge github`), GitLab (`group/subgroup/.../repo`, URL, or `--host` + `--forge gitlab`) or local (`--local --path DIR`) Repository, persisting its `forge` (ambiguous self-hosted input fails closed); clone (unless `--no-clone`; without `--path` into `<repos_root>/<path>`, reusing an existing `<repos_root>/<name>` checkout of the same Repository), anchor Hermes Project, and inspect required checks from GitHub branch protection and Repository Rulesets |
| `hermes factonio update\|edit <repo> [--merge-policy ...] [--merge-method squash\|merge\|rebase\|inherit] [--publish-policy auto\|ask] [--max-retries N] [--default-branch B] [--design-provider ...] [--design-approval ...] [--default-rigor standard\|high\|inherit] [--overlap-rebase-policy strict\|conflicts_only\|inherit]` | Update per-Repository settings (`inherit` clears design, rigor, merge method and overlap rebase overrides; an invalid `--overlap-rebase-policy` exits 1 without writes) |
| `hermes factonio list [--json]` | List registered Repositories and active settings |
| `hermes factonio remove <repo>` | Unregister a Repository (keeps local files intact) |
| `hermes factonio models [--repo SLUG] [--phase P] [--json]` | Show resolved provider/model per Phase (human output names `build`, not `implement`), default Rigor, the high-Rigor Verification Panel, and cross-model warning; `--phase` selects one of `define`, `design`, `build`, `verify`, `verify-code`, `verify-behavior`, `watchdog`, `summary` (historical `implement` / `verify-diff` / `verify-blackbox` spellings still read) and fails closed on unknown names; `--json` without `--phase` keeps its existing keys |
| `hermes factonio start <repo> <request> [--mode feature\|bug\|quick\|refactor\|perf\|investigate] [--title T] [--issue N] [--skip-define] [--escaped-from CARD] [--unit SLUG] [--json]` | Start a Workstream; `refactor` pins behavior, `perf` embeds the 7+7 benchmark checklist, `investigate` is read-only (writes `investigation.md`, no PRs, rejects `--skip-define`); `--unit` stamps a `Unit` slug on a direct Build Card (`quick` / `--skip-define` only) |
| `hermes factonio status [--workstream W] [--json]` | Show active Factonio Kanban Workstreams and Cards |
| `hermes factonio verify <repo> --workstream W (--change N \| --branch B --head-sha SHA [--base-branch B]) [--mechanical-only] [--rigor standard\|high] [--gate-verify-on-ci auto\|always\|never] [--has-ui\|--no-ui] [--impl-card-id ID] [--run-hint H] [--json]` | Run the zero-LLM Mechanical Verification on the exact head commit in a throwaway Worktree, log a pinned receipt to `trail.db`, and spawn Code Check + Behavior Check Cards only on a pass (fail or pending spawns zero Cards and exits non-zero; `--no-ui` lets a passing pure-core receipt earn the Code Check-only fast path) |
| `hermes factonio panel [panel_id] [--workstream W] [--change N \| --branch B] [--record] [--json]` | Evaluate a `rigor=high` Verification Panel's fail-closed consensus (`pass` / `reject` / `inconclusive` / `pending`), disagreement summary, and findings; `--record` logs a terminal consensus to `trail.db` (exits non-zero when no panel matches) |
| `hermes factonio arena spawn\|status [repo] [--request R] [--target define\|design] [--workstream W] [--candidate M ...] [--judge-model M] [--no-judge] [--strict-cross-vendor] [--arena-id ID] [--spawn-judge] [--json]` | Opt-in Arena: fan out competing cross-vendor Define or Design candidates (fails closed unless >= 2 vendor families) plus a dependent judge that hand-grafts the canonical artifact, or report read-only Arena progress |
| `hermes factonio change-gate <repo> [change_id] [--stack N,N,...] [--verified-sha SHA] [--fetch] [--json]` | Inspect a Change's live HEAD SHA, mergeability, review threads and CI status on its forge (GitHub PR, GitLab MR, or a `local` branch against the default branch); `--stack` gates stacked Changes bottom-to-top |
| `hermes factonio publish-change <repo> <branch> --expected-head-sha <sha> --title <title> [--body <text> \| --body-file <path>] [--base B] [--draft] [--remote R] [--workstream W] [--card-id ID] [--json]` | Publish a locally verified branch (`publish_policy: ask`): refuses on any HEAD drift, a missing passing local verification at that exact SHA and base, a Holdout reference in the title or body, or a `--body-file` that is not a regular, non-hidden, non-symlink file inside the registered checkout before any remote call, pushes exactly `<sha>:refs/heads/<branch>`, opens the Change (a GitHub PR via a temporary body file, a GitLab MR via `glab` with the body on stdin), and confirms it by live readback (exit `0` only when published; refused inside the `factonio` worker profile and for local-only Repositories) |
| `hermes factonio land-change <repo> <change_id> --expected-head-sha <sha> [--method squash\|merge\|rebase\|fast-forward] [--keep-branch] [--allow-patch-continuity] [--allow-stacked-merge] [--fetch] [--workstream W] [--card-id ID] [--json]` | Owner-only Merge Gate landing at the exact verified HEAD SHA under any `merge_policy` (default; on GitHub, the opt-in `--allow-patch-continuity` instead accepts a moved head only when `git patch-id --stable` proves it rebase-equivalent to the verified commit, so the landed SHA differs): a GitHub PR or GitLab MR number, or a `local` branch landed onto the default branch from a clean, non-diverged checkout only when it passed local verification at that exact SHA (`fast-forward` is `local` only; refused inside the `factonio` worker profile; exit `0` only when merged or queued) |
| `hermes factonio harness init\|check\|show\|audit\|prove-red\|prove-sensitivity\|verify-trace\|run-mechanical-checks\|approve <repo> [--force] [--dry-run] [--prove] [--base REF] [--run-doctor] [--run-hooks] [--run-read-only-probes] [--cmd C] [--negative-cmd C] [--test-file F] [--config P] [--trace P] [--spec P] [--holdout-dir D] [--timeout S] [--ref REF] [--revoke] [--json]` | Owner-only `approve` pins the exact SHA-256 digest of the Harness's auto-executed commands (printed with the command list; `--ref` reads a committed harness with `git show`, `--revoke` clears it); Doctor, hooks, read-only probes, `init --prove`, `run-mechanical-checks` and Mechanical Verification refuse to run anything until it matches. Bootstrap, validate, show, or read-only drift-audit the Repository's `.factonio/verify.md` + `harness.json` Behavior Check Harness; `prove-red` proves a regression test fails at `--base`, `prove-sensitivity` proves a faulted negative control fails for real, `verify-trace` replays a formal trace against its model (Quint by default, or TLA+ with the trace config's opt-in `backend: "tlc"`), and `run-mechanical-checks` runs the deterministic Mechanical Checks (Repository checks only), with `--holdout-dir` optional and never executed (`init --prove` fails closed and rolls back unless Doctor, required hooks and evidence survival pass; `check` fails when required gates were removed/downgraded vs `--base`, default `HEAD`; `audit` exits non-zero when `stale` or `missing` and classifies drift as `doc_drift` / `harness_gap` / `product_regression`). Migration: `--run-cqs` was replaced by `--run-read-only-probes`; existing Repositories must re-run `hermes factonio harness approve <repo>` after upgrading |
| `hermes factonio close-change <repo> <change_id> [--reason superseded\|abandoned] [--superseded-by N] [--delete-branch] [--archive-workstream] [--workstream W] [--card-id ID] [--why W] [--json]` | Close an abandoned or superseded PR / MR, archive the Cards targeting it (or the whole Workstream), optionally delete its head branch, and record a `close_change` decision in `trail.db` (local-only Repositories use `archive`) |
| `hermes factonio archive <workstream> [--repo R] [--why W] [--json]` | Archive every Card of a Workstream and record the decision in `trail.db` |
| `hermes factonio worktrees [repo] [--base REF] [--prune-safe] [--json]` | Safety-bucketed worktree audit across registered Repositories; `--prune-safe` removes only worktrees in the `safe` bucket |
| `hermes factonio issues <repo> [--issue N] [--label L] [--require-label L] [--allow-author A] [--allow-label L] [--limit N] [--json]` | Read-only forge issue triage (GitHub or GitLab): stop-the-line labels, ownership/allowlist gate, and active-Workstream / linked-Change / duplicate detection |
| `hermes factonio restack-change <repo> [change_id] [--parent-change N] [--from-branch B] [--new-base B] [--old-base-sha SHA] [--verified-sha SHA] [--no-push] [--no-retarget] [--dry-run] [--json]` | Rebase a stacked Change (or every open child of a parent) onto its new base in a throwaway Worktree and report `git patch-id` Verdict continuity |
| `hermes factonio eval ab\|audit\|bloat\|portability <inputs...> [--phase P] [--seed S] [--model-a/-b M] [--provider-a/-b P] [--judge-model M] [--judge-provider P] [--strict-vendor] [--record-trail] [--dry-run] [--baseline PATH] [--strict] [--json]` | Offline, deterministic blind skill/model eval (`--phase` takes canonical `build`, `verify-code`, `verify-behavior`, plus `define`, `design`, `verify-formal`, `orchestrator`, `onboard`; historical `implement` / `verify-diff` / `verify-blackbox` spellings are still read and output shows the canonical name): `ab` blinds two candidate transcripts into seeded `Candidate X` / `Candidate Y` packets and unblinds the winner (barrier leaks disqualify; `--strict-vendor` fails closed on any unknown candidate/judge vendor or a shared judge vendor; `--dry-run` never writes `trail.db`); `audit` flags real Information Barrier leaks (exit 1); `bloat` measures skill token budgets (soft 3000 / hard 4500) for files or whole skill directories and reports `over_budget` skills with exit 0, or exit 1 with `--strict` / `--fail-on-over-budget`; `portability` scans Markdown files or directories (every `*.md`, recursively) and reports each `github_only` finding (a `gh pr\|run\|api\|repo\|issue\|auth\|release\|workflow` call whose line, or fenced block plus the line before it, names none of `glab` / GitLab / GitHub / forge) and `python_only` finding (`pytest`, `python3 -m unittest\|pytest` or `python3 tools/` with no `e.g.`, `for example`, `Example:`, `Factonio's own` or non-Python runner such as `npm`, `bun`, `cargo`, `go test` in that scope) with its file and line (exit 0 when clean, 1 on any finding). Also runs without Hermes as `python3 -S tools/eval_skills.py ...` |
| `hermes factonio trail [--workstream W] [--repo R] [--phase P] [--card ID] [--limit N] [--markdown] [--audit] [--recall] [--query Q] [--json]` | Show the append-only Decision Trail (`trail.db`) as text, a Markdown table, or the `{decisions, summary, filters}` JSON contract (`--phase build` / `verify-code` / `verify-behavior` also match historical `implement` / `verify-diff` / `verify-blackbox` rows, and vice versa); `--audit` runs a read-only pre-handoff evidence audit (exit 1 on findings), `--recall` surfaces prior Escaped Regressions, dead ends and relevant decisions across Workstreams |
| `hermes factonio metrics [--range 1d\|3d\|7d\|30d\|90d\|all] [--workstream W] [--repo R] [--history] [--snapshot] [--source S] [--since S] [--limit N] [--json]` | Show factory KPIs; `--snapshot` appends a factory-wide snapshot to `trail.db`; `--history` lists long-term snapshots oldest -> newest as `{snapshots, summary, filters}` |

### Agent tools (toolset `factonio`)

Owner and Orchestrator sessions register all 17 tools below; inside the `factonio` worker profile or a Kanban worker run only the read/log worker-safe set (`agent_tools.WORKER_SAFE_TOOLS`: `factonio_change_gate`, `factonio_log_decision`) is registered.

- `factonio_add_repo` — register a GitHub, GitLab or local repository as a Repository and anchor its Hermes Project (optional `forge`, `host`, `local_only` and `max_retries` Retry limit; ambiguous self-hosted input fails closed)
- `factonio_update_repo` — update agent-editable per-Repository settings (`merge_method`, `max_retries`, `default_branch`, `design_provider`); owner-only policy fields are refused
- `factonio_start` — start a Workstream (`feature`, `bug`, `quick`, behavior-preserving `refactor`, benchmark-checked `perf`, read-only `investigate`, or `escaped_from` for Escaped Regressions); CLI: `hermes factonio start <repo> "<request>" --mode ...`
- `factonio_spawn_design` — spawn an optional UI/UX Design Card (pure-Hermes `hermes` by default; `claude-design` only on explicit opt-in)
- `factonio_spawn_build` — spawn a scoped git-Worktree `[build]` Build Card (optionally stacked on a parent Change via `base_branch` / `stack_parent_change_id`; optional `unit` enforces the unified Retry budget, and closed Workstreams are refused unless `allow_closed_workstream`)
- `factonio_spawn_verify` — run the zero-LLM Mechanical Verification (Harness, Formal Check and the `gate_verify_on_ci` CI pre-gate on the exact `head_sha`; fails fast with no Cards) and then spawn mutually isolated `[verify:code]` Code Check and `[verify:behavior]` Behavior Check Cards in parallel for a Change (`change_id`: PR / MR number) or an unpublished local branch (`branch` + `head_sha` [+ `base_branch`]); `rigor: "high"` (or a Repository's `default_rigor: high`) fans out one isolated pair per model of a multi-vendor `verify_panel`, failing closed unless it spans >= 2 vendor families
- `factonio_evaluate_panel` — aggregate a high-Rigor Verification Panel's lanes into a fail-closed consensus (`merge_allowed` only on unanimous `pass`), with `disagreement_summary` and aggregated findings, and log `verify_panel_consensus` to `trail.db`
- `factonio_spawn_arena` — opt-in Arena for contested Specifications or Designs: isolated cross-vendor candidates per vendor family plus a dependent hand-grafting judge
- `factonio_evaluate_arena` — read-only Arena progress (`ready_for_synthesis`, `synthesized`)
- `factonio_status` — inspect active Workstream Cards, registered Repositories, and resolved phase models
- `factonio_change_gate` — Merge Gate check: verify a Change's live HEAD SHA, review threads and CI status on its forge (`gh` for GitHub, `glab` for GitLab, git for a `local` branch); `stack_change_ids` gates a stack
- `factonio_land_change` — verify exact HEAD SHA and land a verified Change (PR / MR number, or a `local` branch as `change_id`) with the Repository's `merge_method` (default `squash`); under `merge_policy: ask` the `pre_tool_call` gate requires a one-shot human approval for that exact Change, SHA, method and merge flags; logs `land_change`
- `factonio_publish_change` — after explicit human approval, push the exact locally verified `expected_head_sha` of an unpublished branch and open its GitHub PR or GitLab MR (fail-closed on HEAD drift, invalid input, or unregistered Repository; logs `publish_change` to `trail.db`)
- `factonio_bootstrap_verify` — `init` / `check` / `show` / `audit` a Repository's `.factonio/` Harness (Launch / Doctor / Drive / Evidence / Cleanup playbook, feature map, schema v2 hooks: `static_check` / `architecture` / `code_health` / `property_test` / `mutation` / `formal_spec` / `visual_diff` / `custom`, fail-closed `formal_spec` staleness, `--run-read-only-probes` read-only probes) (running Doctor, hooks or read-only probes only once the owner ran `harness approve`; `prove-red` / `prove-sensitivity` are owner CLI only); Behavior Check Cards receive it automatically
- `factonio_restack_change` — after a parent Change lands, rebase its child Change(s) (`change_id` / `parent_change_id`) onto the new base, push with `--force-with-lease`, retarget the PR / MR, and report whether Verify Verdicts carry over (`verdict_continuous`); logs `restack_change`
- `factonio_triage_issues` — Hermes-native forge issue intake (GitHub or GitLab): read-only `triage` of open issues, or `verify_existing_fix` (deterministic before/after Verdict on an existing Change) before writing a duplicate fix; issue text is treated as untrusted data
- `factonio_log_decision` — append a decision (fork, pivot, Attack the Premise probe, gate countersign) to the append-only `trail.db`; correct one by logging a new row with `supersedes_id`; Factonio's own system decisions (`RESERVED_SYSTEM_DECISIONS`: `land_change`, `spawn_verify`, `mechanical_verify`, ...) are refused case-insensitively here and on `POST /trail/decisions`, both as the logged decision and as a `supersedes_id` target, the `actor` comes from the runtime context (`worker` / `orchestrator`, never an argument), and every row is Information Barrier-scrubbed before it is stored

### Canonical names and historical read compatibility

Every live contract uses canonical names: skills `factonio:build`, `factonio:verify-code` and `factonio:verify-behavior` (`skills/build/`, `skills/verify-code/`, `skills/verify-behavior/`), Card prefixes `[build]`, `[verify:code]` and `[verify:behavior]`, `phase="build"` / `spawn_build` for Build spawns in `trail.db`, and `verify-code` / `verify-behavior` for Verify phases.

- **Sole live contracts:** all 17 agent tool names (including `factonio_spawn_build`) and all 24 CLI subcommands; the canonical Change surfaces (tools `factonio_change_gate` / `factonio_land_change` / `factonio_publish_change` / `factonio_restack_change`, CLI `change-gate` / `land-change` / `publish-change` / `close-change` / `restack-change`, routes `POST /publish-change` / `POST /land-change`, `trail.db` decisions `change_gate` / `land_change` / `publish_change` / `restack_change` / `close_change`), which replaced the pre-rename pull-request names with no live CLI, agent-tool or HTTP route alias; the Retry limit `--max-retries` / `max_retries` (global `default_max_retries`); the `factonio_build` Auxiliary Model slot; and the canonical `verify_code_task_id` / `verify_behavior_task_id` / `code_model` / `behavior_model` keys in `factonio_spawn_verify` results and `spawn_verify` evidence; the Workstream scope `--workstream` / `workstream` (CLI, agent tools, `?workstream=` queries, `/workstreams/{workstream}/...` paths and JSON bodies) and the Workstream Mode `--mode` / `mode` (`vocabulary.WORKSTREAM_MODES`, `GET /cards` `workstreams[id].mode` and `card.workstream_mode`, `start_workstream` `evidence.mode`). The retired Workstream Mode and Workstream scope inputs fail closed with no side effects: the CLI rejects `--kind` / `--tenant` (non-zero exit), agent tools return `ok: false` for a `kind` / `tenant` argument, and the Dashboard API answers `422`. New writes to `trail.db`, `kanban.db`, `repos.json`, `config.yaml` and HTTP responses never emit the legacy spellings (except Hermes's own `kanban.db` `tasks.tenant` column, see the External Hermes Kanban boundary below), and the retired `--max-fix-rounds` / `max_fix_rounds` input is refused with no write.
- **Historical read compatibility (read-only):** historical Kanban Cards (`[implement]`, `[verify:diff]`, `[verify:blackbox]`, `factonio:implement` / `factonio:verify-diff` / `factonio:verify-blackbox`) and historical `trail.db` rows (`implement`, `verify-diff`, `verify-blackbox`, `spawn_implement`, `verify_diff_task_id` / `verify_blackbox_task_id`) are still read, filtered, audited and counted exactly like their canonical spellings across `status`, `trail`, `trail --audit`, `metrics`, the Dashboard API and the Desktop UI; a persisted `repos.json` `max_fix_rounds`, a `config.yaml` `default_max_fix_rounds` and an `auxiliary.factonio_implement` route are still read (canonical keys win), and updating a Repository rewrites it with `max_retries` only. Legacy `--phase` spellings in `models`, `eval` and `trail` still select the canonical Phase. Historical `trail.db` v1-v3 stores (Workstream column `tenant`) are read under canonical `workstream` keys by read-only queries without being migrated, and are renamed in place to `workstream` (schema v4, now v5) on their first write; historical `start_workstream` rows with `evidence.kind` still resolve their Workstream Mode, and the Desktop UI still reads mixed-era wire fields from an older gateway. Pre-rename pull-request `trail.db` decision rows are read the same way: a merged pre-rename merge row settles its numbered Change (positive integer change or pull-request number only, never a branch) in `GET /cards` `merged_prs` / `governing_trail`, `status` and the Desktop UI; pre-rename gate ticks fold like `change_gate` under `signal=key`; pre-rename close rows and `evidence.pr_numbers` lists close escalations in `trail --audit`; and the Desktop Decision History titles them like their canonical names. The five pre-rename pull-request decision names stay reserved, so a user or agent can neither log nor supersede them.
- **External Hermes Kanban boundary:** Hermes Agent's own Kanban still spells a Card's Workstream `tenant` (`kanban.db` `tasks.tenant`, `kanban_create(..., tenant=...)`, `kanban_list(tenant=...)`, `HERMES_TENANT`); `store_kanban.py` is the only Factonio module that translates it, so every other Factonio surface says `workstream`.

Factory transitions (start, Escaped Regression, Design/Build/Verify spawns, Change publication, Merge Gate and landing outcomes, under the decision keys `publish_change`, `change_gate`, `land_change`, `restack_change` and `close_change` with `change_id` evidence) are recorded in `<HERMES_HOME>/plugin-data/factonio/trail.db` automatically and served at `GET /api/plugins/factonio/trail?workstream=&repo=&phase=&card_id=&limit=` (single rows at `GET /api/plugins/factonio/trail/{decision_id}`; additive `actor`, `q`, `signal=all|key|attention` and `include_superseded` filters; read-only `trail --audit` findings at `GET /api/plugins/factonio/trail/audit`; confirmation-gated human decisions via `POST /api/plugins/factonio/trail/decisions`). The same API exposes the Desktop control-plane actions: `GET /repos` (each entry's `forge` and `host`), `POST /publish-change` (locally verified branches only), `POST /land-change` (owner landing of a `change_id` at an exact verified HEAD SHA), `POST /repos/{slug}/harness/audit`, `POST /panels/evaluate`, `POST /arenas/evaluate`, and the read-only `GET /workstreams/{workstream}/report` investigation viewer. Merges, terminal Verification Panel consensus, and `retro` decisions also append a factory KPI snapshot to `trail.db` (schema v5; `metric_snapshots` since v2 (canonical columns since v3); a pre-v5 store is read as-is and upgraded in place on its first write), so trends survive `kanban.db` resets; read them at `GET /api/plugins/factonio/metrics/history?repo=&workstream=&source=&since=1d|3d|7d|30d|90d|all|<ISO-8601>&limit=` or with `hermes factonio metrics --history`.

## Security, permissions, and local storage

Factonio runs with your OS user's permissions. Before enabling it, know what it does on your machine:

- **Subprocesses:** runs `git`, the GitHub CLI `gh` (GitHub Repositories) and the GitLab CLI `glab` (GitLab Repositories, always pinned to the registered host through `GITLAB_HOST`), your Repositories' own build/test/verification commands (from `.factonio/harness.json` and the Kanban Cards; on the host by default, or as explicit argv through `mise exec` or a `devcontainer` session container only when the Harness `runtime` opts in, which also requires the `mise` or `devcontainer` CLI with `docker` / `podman`), and the `claude` CLI only when you explicitly set `design_provider: claude-design`. It never reads vendor credential stores such as `~/.claude/`.
- **Env Runner boundary:** a `mise` or `devcontainer` runtime only runs deterministic Harness commands (`setup_steps`, Doctor, hooks, read-only probes, `prove-red`). Git probes, gate-loosening detection, owner approval, hidden scenario isolation and every LLM worker session stay on the host. A `devcontainer.json` declaring the host-side `initializeCommand` is refused before anything spawns, session containers are removed afterwards, and any `runtime` edit invalidates owner approval.
- **Opt-in hook reports:** a schema-v3 hook may declare `report` (`parser`: `sarif`, `mutation_v2` or `code_health`; a Repository-relative `path`; `thresholds`), and then passes only when its command passes **and** the parsed report meets every threshold. Parsing always runs on the host, never inside a runner session: the parsers are zero-I/O, the report path is confined to the checkout (no `..`, absolute paths, `.git/` or `.factonio/`), opened without following any symlink, capped at 16 MiB, and a malformed, oversized or non-finite report fails closed (`ReportParseError`, `ok: false`). Every `report` is part of the owner approval digest (re-run `hermes factonio harness approve <repo>` after editing one), and a removed report, a changed parser or path, or a weakened threshold is flagged as gate loosening.
- **Formal backends:** `formal_spec` models run with Quint (`npx`) by default; the opt-in `tlc` backend runs TLA+ specs with the `tla2tools.jar` named by an absolute `$FACTONIO_TLA2TOOLS_JAR` and `java` on `PATH` (Factonio never downloads either). Both stage files in a throwaway temp dir, never write the checkout, and spawn argv lists only; a TLC trace replay that reports fewer distinct states than the trace has records is rejected, not passed.
- **Forge operations via `gh` / `glab`:** with your existing `gh auth` / `glab auth` token it reads Repository metadata, CI checks, and issues, and pushes branches, opens, closes, and merges pull / merge requests (with each Repository's `merge_method`, default `squash`) according to its `publish_policy` and `merge_policy`; on a `local` Repository it only merges verified branches into the default branch of your checkout. Both policies default to `ask`, keeping a human in the loop: a `pre_tool_call` hook blocks `factonio_land_change` / `factonio_publish_change` in the `factonio` worker profile and in unattended, YOLO or approvals-off sessions, and otherwise asks you to approve the exact call (every argument, `head_sha` included); only your approval, never a denial or timeout, authorizes that one call. Keep forge branch protection (GitHub Rulesets, GitLab protected branches) enabled too.
- **Dedicated worker profile:** `hermes factonio init` (run explicitly, never on install) creates a separate headless `factonio` profile with `approvals.mode: off` so Kanban workers can run non-interactively. It never changes your active profile's approval settings.
- **Root config:** `hermes factonio init` only *recommends* root `config.yaml` Kanban settings (`kanban.dispatch_in_gateway`, `kanban.auto_decompose`, `kanban.max_in_progress`); it writes them only when you pass `--apply-config`. Plugin settings you change live under `plugins.entries.factonio.settings`.
- **Local storage:** registered Repositories in `<HERMES_HOME>/plugin-data/factonio/repos.json`, per-Workstream Specifications, designs, and reports under `<HERMES_HOME>/plugin-data/factonio/runs/`, and the append-only Decision Trail in `<HERMES_HOME>/plugin-data/factonio/trail.db`. `hermes factonio add` clones a Repository (unless `--no-clone`) to `--path` or `<repos_root>/<path>` (e.g. `<repos_root>/<owner>/<name>` or `<repos_root>/group/subgroup/repo`; default `~/dev`; an existing `<repos_root>/<name>` checkout whose `origin` is the same Repository is reused, and a path claimed by another registered Repository or occupied by an unrelated checkout fails closed), and Build works in git Worktrees under that checkout.

See [SECURITY.md](SECURITY.md) for the full trust model and how to report vulnerabilities.

## Developing and contributing

Contributions are welcome — bug reports, skill improvements, Orchestrator/Watchdog fixes, Desktop UI enhancements, tests, and documentation.

### Local development checkout

```bash
git clone git@github.com:omnim-ai/factonio.git
cd factonio
ln -sfn "$PWD" "${HERMES_HOME:-$HOME/.hermes}/plugins/factonio"
hermes plugins enable factonio
```

### Run tests and checks

Every test runs in an isolated temporary `HERMES_HOME` (`tests._env.isolated_hermes_home()`) and never touches your real `~/.hermes`:

```bash
# Full test suite (requires a Hermes Agent checkout + Node 22.15+)
PYTHONPATH=/path/to/hermes-agent /path/to/hermes-agent/.venv/bin/python -m unittest discover -s tests -v

# Standalone static & integrity checks
python3 -W error -m compileall -q .
uvx ruff check .
uvx mypy
node --check desktop/plugin.js
python3 tools/check_repo_integrity.py
```

Read **[AGENTS.md](AGENTS.md)** for local verification commands (`python3 tools/run_tests.py`, `bun run desktop:*`, and `python3 tools/capture_readme_media.py --capture`).

Report security vulnerabilities privately through **[SECURITY.md](SECURITY.md)**. See **[GitHub Releases](https://github.com/omnim-ai/factonio/releases)** for release history.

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
