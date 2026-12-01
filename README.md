<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/banner.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/images/banner-light.svg">
    <img src="docs/images/banner.svg" width="100%" alt="Factonio, an Omnim project: a pure-Hermes software factory that takes a GitHub issue to a merged pull request">
  </picture>
</p>

**Pure-Hermes, phase-based software factory plugin for any GitHub repository.**
Definition, optional UI Design, parallel git-worktree Implementation, and mutually isolated Diff + Black-Box Verification — using only [Hermes Agent](https://github.com/NousResearch/hermes-agent), `git`, and `gh`.

[![CI](https://github.com/omnim-ai/factonio/actions/workflows/ci.yml/badge.svg)](https://github.com/omnim-ai/factonio/actions/workflows/ci.yml)
[![Hermes Upstream](https://github.com/omnim-ai/factonio/actions/workflows/hermes-upstream.yml/badge.svg)](https://github.com/omnim-ai/factonio/actions/workflows/hermes-upstream.yml)
[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**[Quick Start](#quick-start)** · **[How It Works](#how-it-works)** · **[Desktop UI](#desktop-ui)** · **[Develop & Contribute](#developing-and-contributing)** · [Glossary](GLOSSARY.md) · [Architecture](docs/architecture.md)

![Animated walkthrough of Factonio taking an issue from Definition and Design through parallel Implementation, isolated Black-Box catch, Fix Round 1, Verification pass, and PR merge in Hermes Desktop](docs/images/demo-workflow.gif)

*End-to-end Factonio workstream in Hermes Desktop: Define → Design → Implement → isolated Diff + Black-Box Verification → bounded fix round → exact-HEAD merge.*

## Choose your starting point

| Run Factonio on your repos | Tune cross-model verification | Develop or contribute |
|---|---|---|
| [Quick Start](#quick-start) | [Configure phase models](#3-configure-phase-models) | [Development guide](docs/development.md) |
| Install the plugin, initialize the headless `factonio` worker profile, and register a GitHub repo. | Assign distinct models to `factonio_implement` and `factonio_verify` in Hermes Auxiliary Models. | Run the clean-room test suite locally, inspect the Desktop UI harness, and read [CONTRIBUTING.md](CONTRIBUTING.md). |

## How it works

Factonio runs autonomous software delivery on a dedicated headless `factonio` worker profile across four explicit phases, with a strict **Information Barrier** during verification to prevent confirmation bias and test overfitting:

![Factonio pipeline: Define, optional Design, parallel Implementation, isolated Diff and Black-Box checks behind an information barrier, then the exact-HEAD merge gate](docs/images/architecture.svg)

1. **Phase 1 — Definition (`factonio:define`)** explores the repository, writes `spec.md` (acceptance criteria, technical plan, and a parallel task DAG), and authors hidden prose black-box acceptance scenarios under `holdout/`.
2. **Phase 1b — Optional UI/UX Design (`factonio:design`)** runs when a task touches UI (`has_ui: true` or on request). By default (`design_provider: hermes`) it builds pure-Hermes HTML/CSS previews; set `design_provider: claude-design` to opt in to supervising interactive Claude Design (`/design`) through the `claude` CLI on `PATH`.
3. **Phase 2 — Parallel Implementation (`factonio:implement`)** dispatches independent spec units in parallel git worktrees (reading `spec.md` and approved `design/` only — never `holdout/`), runs repository tests, and opens GitHub pull requests.
4. **Phase 3 — Isolated Parallel Verification (`factonio:verify-diff` + `factonio:verify-blackbox`)** verifies every PR in two stages:
   - **Phase 3a — Deterministic Verification Gate (zero-LLM):** before any AI check runs, Factonio runs the repository's **Harness** (Doctor, required hooks, CQS and gate-loosening checks; hidden `holdout/` scenarios are prose and never executed) and **Formal Check** on the exact `head_sha` in a throwaway worktree, plus an optional remote CI pre-gate set by `gate_verify_on_ci` (`auto`: wait for green CI only before `rigor: high` panels; `always`: wait for green CI before every AI check; `never`: local checks only, CI still enforced at the **Merge Gate**). It records a `head_sha`-pinned `deterministic_verify` receipt in the Decision Trail and spawns no AI check when it fails or is pending. A passing receipt also earns the fast path automatically (Black-Box Check is skipped only when zero `holdout/` scenarios exist).
   - **Phase 3b — AI Verification** launches two concurrent, mutually isolated checks that never repeat what Phase 3a already proved on that commit:
     - **Diff Check** (Code Check) inspects `spec.md` and `git diff` without ever seeing `holdout/`, spending its turns on spec fidelity, semantics, blast radius and gate integrity (including `.factonio/formal/` models) instead of re-running tests, lint or type checks.
     - **Black-Box Check** (Behavior Check) runs the built artifact against acceptance criteria and `holdout/` without reading source code or diffs, executing only the non-deterministic checks (prose, interactive, exploratory and UI/visual scenarios); it is skipped entirely when the earned fast path applies.
   - On rejection, Factonio runs bounded repair rounds (up to `max_fix_rounds`, reporting only observable symptoms). Once GitHub CI and both checks pass on the **exact live `head_sha`**, the PR merges with the Repository's `merge_method` (`squash` by default) when `merge_policy: auto`, or waits for your approval under the default `merge_policy: ask`.
   - **Local-first publishing (`publish_policy: ask`):** `publish_policy` and `merge_policy` default to `ask` (globals `default_publish_policy` / `default_merge_policy`); Repositories that already persist an explicit `auto` keep it. With `publish_policy: auto`, Implementation pushes its branch and opens the PR itself. With `publish_policy: ask`, Implementation commits only on a local worktree branch (no `git push`, no `gh pr create`), both checks (and `rigor="high"` panels) verify the unpublished branch at its exact `head_sha`, and nothing reaches GitHub until you approve. The orchestrator then publishes that exact verified SHA with `factonio_publish_pr` (`hermes factonio publish-pr`), and the normal GitHub CI, PR gate, and `merge_policy` flow takes over.

For canonical domain terminology see [GLOSSARY.md](GLOSSARY.md). For a full technical breakdown of worktrees, storage locking, watchdog ticks, and API endpoints, see [docs/architecture.md](docs/architecture.md).

## Desktop UI

Factonio ships a zero-build Hermes Desktop UI (`desktop/plugin.js`) using only public `@hermes/plugin-sdk` surfaces and live host theme tokens.

### Metrics Dashboard (`/factonio`)

Track workstream throughput, Diff vs Black-Box pass rates, rework rate, post-merge escape rate, high-rigor verification panel outcomes (with disagreements highlighted), a Trends strip of long-term `trail.db` snapshots (inline-SVG sparklines for pass rate, escape rate and throughput), per-phase median/P90 durations and a one-line model routing status on the **Overview** tab; the append-only Decision Trail (Key Decisions / Flagged / All presets, search, an audit findings banner, folded routine gate ticks, inline supersession chains, an Evidence Inspector and confirmation-gated human decisions) on the **Decisions** tab; and registered repositories on the **Repositories** tab. Governance alerts (audit findings, same-vendor verification) sit above all three tabs, and `?tab=` deep-links to any of them:

![Factonio Dashboard Overview tab showing the Overview / Decisions / Repositories tabs, governance alerts for audit findings and a same-vendor verification panel, the range selector, the model routing strip, KPI cards including Verification Panels, the Trends strip and Phase Durations](docs/images/dashboard.png)

### Inline Repository Settings Editor

Edit any registered repository's `default_branch`, `merge_policy`, `merge_method`, `publish_policy`, `max_fix_rounds`, `design_provider`, `design_approval`, `default_rigor`, `gate_verify_on_ci`, or `generated_rebuild_command` directly in `/factonio` — inherited global defaults read as quiet text (choose `Inherit (…)` to clear an override), while per-repository overrides show as solid pills:

![Animated walkthrough of editing a registered repository inline on the Factonio Repositories tab](docs/images/demo-repo-editor.gif)

### Docked Right-Sidebar Tab & Settings

Monitor active workstreams beside your chat transcript in the hideable **Factonio** tab docked next to **Files** — with a calm signal spine per delivery unit (Build, Automated Checks, Code | Behavior, Merge Gate / Publish PR / Merged), compact `All` / `Active` filters, semantic Git icons, attention callouts, PR shortcuts, workstream mode badges (`refactor`, `perf`, `investigate · read-only`), opt-in `/arena` strips (candidate and judge vendors), high-rigor verification panel strips (consensus, vendor lanes and a disagreement callout), and expandable card detail drawers:

| Docked Factonio Sidebar Tab | Settings → Plugins → Factonio |
|:---:|:---:|
| ![Factonio Right Sidebar tab beside Files with a compact All / Active header and Dashboard button, a collapsible Phase 1 strip, delivery units on a static hairline spine (Build with a retry chip, Code and Behavior tiles, Merge Gate with a Git icon), one contextual detail strip with a needs-input card and Reply in chat, and an amber Ready to publish unit with a Publish PR action](docs/images/sidebar.png) | ![Settings Plugins Factonio landing page showing the verification panel status above Phase Models, and Agent settings](docs/images/settings.png) |

## Quick start

### Prerequisites

- [Hermes Agent](https://github.com/NousResearch/hermes-agent) installed and configured
- `git` and GitHub CLI (`gh`), authenticated via `gh auth login`
- Optional: the `claude` CLI on `PATH`, only if you explicitly opt in to interactive Claude Design (`/design`) for Phase 1b with `design_provider: claude-design`; the default `design_provider: hermes` needs nothing beyond Hermes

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
| `factonio_define` | Definition | Strong reasoning/planning model |
| `factonio_design` | Phase 1b Design (optional) | UI/frontend-capable model |
| `factonio_implement` | Implementation | Fast, accurate coding model |
| `factonio_verify` | Diff + Black-Box Verification | **Different vendor family from Implementation** for cross-model independence (e.g. Claude vs GPT or Gemini) |
| `factonio_watchdog` | Ambiguous stall triage (optional) | Low-cost fast model |
| `factonio_summary` | Human-readable names and plain-English attention summaries (opt-in: `Off (not configured)` until set; never falls back to the profile default) | Low-cost fast model |

> **Single-provider multi-vendor routers work out of the box:** If you use **Nous Portal (`nous`)**, **OpenRouter (`openrouter`)**, **Vertex (`vertex`)**, **Bedrock (`bedrock`)**, or another multi-vendor router, you do **not** need a second chat provider for cross-vendor verification or `rigor="high"` panels — simply pick models from different vendor families on that same provider (for example `nous` with `anthropic/claude-...` for `factonio_implement` and `nous` with `openai/gpt-...` or `google/gemini-...` for `factonio_verify`).

Set them in `hermes model` → **Auxiliary Models** or Hermes Desktop **Settings → Model → Auxiliary**, then verify the resolved matrix:

```bash
hermes factonio models
```

### 4. Register a repository and start work

```bash
hermes factonio add owner/repo
```

Then ask your Hermes chat session to build a feature or fix an issue on `owner/repo` — Factonio's orchestrator coordinates Definition, optional Design, parallel Implementation, isolated Verification, and the PR merge gate automatically.

### Edit repository settings anytime

Adjust any registered repository's settings without re-adding it (only passed flags change):

```bash
hermes factonio update owner/repo --merge-policy ask --max-fix-rounds 5
hermes factonio update owner/repo --publish-policy ask   # verify locally, publish PRs only on approval
hermes factonio update owner-repo --default-branch develop
hermes factonio update owner/repo --design-provider hermes --design-approval auto
hermes factonio update owner/repo --design-provider inherit   # revert to global default
hermes factonio update owner/repo --overlap-rebase-policy conflicts_only   # Merge Gate allows GitHub-MERGEABLE trunk overlap
hermes factonio edit owner/repo --merge-policy auto --json    # `edit` is an alias
```

You can also edit settings from chat via `factonio_update_repo`, or inline on `/factonio` (`PATCH /api/plugins/factonio/repos/<slug>`).

## CLI and agent tools reference

### CLI subcommands (`hermes factonio ...`)

| Command | Purpose |
|---|---|
| `hermes factonio init [--apply-config] [--workers N] [--force] [--force-link]` | Create or update the headless `factonio` worker profile and plugin link (refuses to link a persistent profile to an ephemeral worktree/workspace/scratch checkout unless `--force-link`) |
| `hermes factonio doctor [--json]` | Check `git`, `gh auth`, worker profile, Kanban config, and cross-model setup |
| `hermes factonio add <owner/repo> [--path DIR] [--merge-policy auto\|ask] [--merge-method squash\|merge\|rebase] [--publish-policy auto\|ask] [--max-fix-rounds N] [--overlap-rebase-policy strict\|conflicts_only]` | Register, clone (unless `--no-clone`; without `--path` into `<repos_root>/<owner>/<name>`, reusing an existing `<repos_root>/<name>` checkout of the same Repository), anchor Hermes Project, and inspect required checks from branch protection and Repository Rulesets |
| `hermes factonio update\|edit <repo> [--merge-policy ...] [--merge-method squash\|merge\|rebase\|inherit] [--publish-policy auto\|ask] [--max-fix-rounds N] [--default-branch B] [--design-provider ...] [--design-approval ...] [--default-rigor standard\|high\|inherit] [--overlap-rebase-policy strict\|conflicts_only\|inherit]` | Update per-repo settings (`inherit` clears design, rigor, merge method and overlap rebase overrides; an invalid `--overlap-rebase-policy` exits 1 without writes) |
| `hermes factonio list [--json]` | List registered repositories and active settings |
| `hermes factonio remove <repo>` | Unregister a repository (keeps local files intact) |
| `hermes factonio models [--repo SLUG] [--json]` | Show resolved provider/model per phase, default rigor, the high-rigor verify panel, and cross-model warning |
| `hermes factonio start <repo> <request> [--kind feature\|bug\|quick\|refactor\|perf\|investigate] [--title T] [--issue N] [--skip-define] [--escaped-from CARD] [--unit SLUG] [--json]` | Start a workstream; `refactor` pins behavior, `perf` embeds the 7+7 benchmark checklist, `investigate` is read-only (writes `investigation.md`, no PRs, rejects `--skip-define`); `--unit` stamps a `Unit` slug on a direct Build card (`quick` / `--skip-define` only) |
| `hermes factonio status [--tenant T] [--json]` | Show active Factonio Kanban workstreams and cards |
| `hermes factonio verify <repo> --tenant T (--pr N | --branch B --head-sha SHA [--base-branch B]) [--deterministic-only] [--rigor standard\|high] [--gate-verify-on-ci auto\|always\|never] [--has-ui\|--no-ui] [--impl-card-id ID] [--run-hint H] [--json]` | Run the zero-LLM Phase 3a deterministic gate on the exact head commit in a throwaway worktree, log a pinned receipt to `trail.db`, and spawn Diff + Black-Box verification cards only on a pass (fail or pending spawns zero cards and exits non-zero; `--no-ui` lets a passing pure-core receipt earn the Diff-only fast path) |
| `hermes factonio panel [panel_id] [--tenant T] [--pr N] [--record] [--json]` | Evaluate a `rigor=high` verification panel's fail-closed consensus (`pass` / `reject` / `inconclusive` / `pending`), disagreement summary, and findings; `--record` logs a terminal consensus to `trail.db` (exits non-zero when no panel matches) |
| `hermes factonio arena spawn\|status [repo] [--request R] [--target define\|design] [--tenant T] [--candidate M ...] [--judge-model M] [--no-judge] [--strict-cross-vendor] [--arena-id ID] [--spawn-judge] [--json]` | Opt-in arena: fan out competing cross-vendor Definition or Design candidates (fails closed unless >= 2 vendor families) plus a dependent judge that hand-grafts the canonical artifact, or report read-only arena progress |
| `hermes factonio pr-gate <repo> <pr_number> [--json]` | Inspect live PR HEAD SHA, mergeability, and CI check status |
| `hermes factonio publish-pr <repo> <branch> --expected-head-sha <sha> --title <title> [--body <text> \| --body-file <path>] [--base B] [--draft] [--remote R] [--tenant T] [--card-id ID] [--json]` | Publish a locally verified branch (`publish_policy: ask`): refuses on any HEAD drift before any remote call, pushes exactly `<sha>:refs/heads/<branch>`, opens the PR via a temporary body file, and confirms it by live readback (exit `0` only when published) |
| `hermes factonio harness init\|check\|show\|audit\|prove-red\|prove-sensitivity\|verify-trace\|run-layer-a <repo> [--force] [--dry-run] [--prove] [--base REF] [--run-doctor] [--run-hooks] [--run-cqs] [--cmd C] [--negative-cmd C] [--test-file F] [--config P] [--trace P] [--spec P] [--holdout-dir D] [--timeout S] [--json]` | Bootstrap, validate, show, or read-only drift-audit the repo's `.factonio/verify.md` + `harness.json` black-box verification harness; `prove-red` proves a regression test fails at `--base`, `prove-sensitivity` proves a faulted negative control fails for real, `verify-trace` replays a formal trace against its Quint model, and `run-layer-a` runs the deterministic Layer A Repository checks, with `--holdout-dir` optional and never executed (`init --prove` fails closed and rolls back unless Doctor, required hooks and evidence survival pass; `check` fails when required gates were removed/downgraded vs `--base`, default `HEAD`; `audit` exits non-zero when `stale` or `missing` and classifies drift as `doc_drift` / `harness_gap` / `product_regression`) |
| `hermes factonio close-pr <repo> <pr_number> [--reason superseded\|abandoned] [--superseded-by N] [--delete-branch] [--archive-workstream] [--tenant T] [--card-id ID] [--why W] [--json]` | Close an abandoned or superseded PR, archive the cards targeting it (or the whole workstream), optionally delete its head branch, and record the decision in `trail.db` |
| `hermes factonio archive <tenant> [--repo R] [--why W] [--json]` | Archive every card of a workstream and record the decision in `trail.db` |
| `hermes factonio worktrees [repo] [--base REF] [--prune-safe] [--json]` | Safety-bucketed worktree audit across registered repos; `--prune-safe` removes only worktrees in the `safe` bucket |
| `hermes factonio issues <repo> [--issue N] [--label L] [--require-label L] [--allow-author A] [--allow-label L] [--limit N] [--json]` | Read-only GitHub Issues triage: stop-the-line labels, ownership/allowlist gate, and active-workstream / linked-PR / duplicate detection |
| `hermes factonio restack <repo> [pr_number] [--parent-pr N] [--from-branch B] [--new-base B] [--old-base-sha SHA] [--verified-sha SHA] [--no-push] [--no-retarget] [--dry-run] [--json]` | Rebase a stacked PR (or every open child of a parent) onto its new base in a throwaway worktree and report `git patch-id` verdict continuity |
| `hermes factonio eval ab\|audit\|bloat <inputs...> [--phase P] [--seed S] [--model-a/-b M] [--provider-a/-b P] [--judge-model M] [--judge-provider P] [--strict-vendor] [--record-trail] [--dry-run] [--baseline PATH] [--strict] [--json]` | Offline, deterministic blind skill/model eval: `ab` blinds two candidate transcripts into seeded `Candidate X` / `Candidate Y` packets and unblinds the winner (barrier leaks disqualify; `--strict-vendor` fails closed on any unknown candidate/judge vendor or a shared judge vendor; `--dry-run` never writes `trail.db`); `audit` flags real Information Barrier leaks (exit 1); `bloat` measures skill token budgets (soft 3000 / hard 4500) for files or whole skill directories and reports `over_budget` skills with exit 0, or exit 1 with `--strict` / `--fail-on-over-budget`. Also runs without Hermes as `python3 tools/eval_skills.py ...` |
| `hermes factonio trail [--tenant T] [--repo R] [--phase P] [--card ID] [--limit N] [--markdown] [--audit] [--recall] [--query Q] [--json]` | Show the append-only decision trail (`trail.db`) as text, a Markdown table, or the `{decisions, summary, filters}` JSON contract; `--audit` runs a read-only pre-handoff evidence audit (exit 1 on findings), `--recall` surfaces prior escapes, dead ends and relevant decisions across workstreams |
| `hermes factonio metrics [--range 1d\|3d\|7d\|30d\|90d\|all] [--tenant T] [--repo R] [--history] [--snapshot] [--source S] [--since S] [--limit N] [--json]` | Show factory KPIs; `--snapshot` appends a factory-wide snapshot to `trail.db`; `--history` lists long-term snapshots oldest -> newest as `{snapshots, summary, filters}` |

### Agent tools (toolset `factonio`)

- `factonio_add_repo` — register a GitHub repository and anchor its Hermes Project
- `factonio_update_repo` — update per-repository settings (`merge_policy`, `merge_method`, `publish_policy`, `max_fix_rounds`, `default_branch`, `design_provider`, `design_approval`, `default_rigor`, `overlap_rebase_policy`)
- `factonio_start` — start a workstream (`feature`, `bug`, `quick`, behavior-preserving `refactor`, benchmark-checked `perf`, read-only `investigate`, or `escaped_from` for post-merge regressions); CLI: `hermes factonio start <repo> "<request>" --kind ...`
- `factonio_spawn_design` — spawn a Phase 1b UI/UX Design card (pure-Hermes `hermes` by default; `claude-design` only on explicit opt-in)
- `factonio_spawn_implement` — spawn a scoped git-worktree Implementation card (optionally stacked on a parent PR via `base_branch` / `stack_parent_pr`; optional `unit` enforces the unified Retry budget, and closed workstreams are refused unless `allow_closed_workstream`)
- `factonio_spawn_verify` — run the zero-LLM Phase 3a Deterministic Verification Gate (Harness, Formal Check and the `gate_verify_on_ci` CI pre-gate on the exact `head_sha`; fails fast with no cards) and then spawn mutually isolated Diff Check and Black-Box Check cards in parallel for a PR (`pr_number`) or an unpublished local branch (`branch` + `head_sha` [+ `base_branch`]); `rigor: "high"` (or a repo's `default_rigor: high`) fans out one isolated pair per model of a multi-vendor `verify_panel`, failing closed unless it spans >= 2 vendor families
- `factonio_evaluate_panel` — aggregate a high-rigor panel's lanes into a fail-closed consensus (`merge_allowed` only on unanimous `pass`), with `disagreement_summary` and aggregated findings, and log `verify_panel_consensus` to `trail.db`
- `factonio_spawn_arena` — opt-in arena for contested specs or designs: isolated cross-vendor candidates per vendor family plus a dependent hand-grafting judge
- `factonio_evaluate_arena` — read-only arena progress (`ready_for_synthesis`, `synthesized`)
- `factonio_status` — inspect active workstream cards, registered repos, and resolved phase models
- `factonio_pr_gate` — verify live PR HEAD SHA and CI status checks via `gh`
- `factonio_merge_pr` — verify exact HEAD SHA and merge a verified PR with the Repository's `merge_method` (default `squash`)
- `factonio_publish_pr` — after explicit human approval, push the exact locally verified `expected_head_sha` of an unpublished branch and open its GitHub PR (fail-closed on HEAD drift, invalid input, or unregistered repo; logs `publish_pr` to `trail.db`)
- `factonio_bootstrap_verify` — `init` / `check` / `show` / `audit` a repo's `.factonio/` verification harness (Launch / Doctor / Drive / Evidence / Cleanup playbook, feature map, schema v2 hooks: `static_check` / `architecture` / `code_health` / `property_test` / `mutation` / `formal_spec` / `visual_diff` / `custom`, fail-closed `formal_spec` staleness, `--run-cqs` read-only checks) and `prove-red` a regression test against a base ref; Black-Box Verification cards receive it automatically
- `factonio_restack_pr` — after a parent PR lands, rebase its child PR(s) onto the new base, push with `--force-with-lease`, retarget, and report whether verification verdicts carry over (`verdict_continuous`)
- `factonio_triage_issues` — Hermes-native GitHub Issues intake: read-only `triage` of open issues, or `verify_existing_fix` (deterministic before/after verdict on an existing PR) before writing a duplicate fix; issue text is treated as untrusted data
- `factonio_log_decision` — append a decision (fork, pivot, Attack the Premise probe, gate countersign) to the append-only `trail.db`; correct one by logging a new row with `supersedes_id`

Factory transitions (start, escape, design/implement/verify spawns, PR publication, PR gate and merge outcomes) are recorded in `<HERMES_HOME>/plugin-data/factonio/trail.db` automatically and served at `GET /api/plugins/factonio/trail?tenant=&repo=&phase=&card_id=&limit=` (single rows at `GET /api/plugins/factonio/trail/{decision_id}`; additive `actor`, `q`, `signal=all|key|attention` and `include_superseded` filters; read-only `trail --audit` findings at `GET /api/plugins/factonio/trail/audit`; confirmation-gated human decisions via `POST /api/plugins/factonio/trail/decisions`). The same API exposes the Desktop control-plane actions documented in [docs/architecture.md](docs/architecture.md): `POST /publish-pr` (locally verified branches only), `POST /repos/{slug}/harness/audit`, `POST /panels/evaluate`, `POST /arenas/evaluate`, and the read-only `GET /workstreams/{tenant}/report` investigation viewer. Merges, terminal verification panel consensus, and `retro` decisions also append a factory KPI snapshot to `trail.db` (schema v2 `metric_snapshots`), so trends survive `kanban.db` resets; read them at `GET /api/plugins/factonio/metrics/history?repo=&tenant=&source=&since=1d|3d|7d|30d|90d|all|<ISO-8601>&limit=` or with `hermes factonio metrics --history`.

## Security, permissions, and local storage

Factonio runs with your OS user's permissions. Before enabling it, know what it does on your machine:

- **Subprocesses:** runs `git` and the GitHub CLI `gh`, your repositories' own build/test/verification commands (from `.factonio/harness.json` and the Kanban cards), and the `claude` CLI only when you explicitly set `design_provider: claude-design`. It never reads vendor credential stores such as `~/.claude/`.
- **GitHub operations via `gh`:** with your existing `gh auth` token it reads repo metadata, CI checks, and issues, and pushes branches, opens, closes, and merges pull requests (with each repository's `merge_method`, default `squash`) according to its `publish_policy` and `merge_policy`. Both policies default to `ask`, keeping a human in the loop; keep GitHub branch protection or Rulesets enabled too.
- **Dedicated worker profile:** `hermes factonio init` (run explicitly, never on install) creates a separate headless `factonio` profile with `approvals.mode: off` so Kanban workers can run non-interactively. It never changes your active profile's approval settings.
- **Root config:** `hermes factonio init` only *recommends* root `config.yaml` Kanban settings (`kanban.dispatch_in_gateway`, `kanban.auto_decompose`, `kanban.max_in_progress`); it writes them only when you pass `--apply-config`. Plugin settings you change live under `plugins.entries.factonio.settings`.
- **Local storage:** registered repos in `<HERMES_HOME>/plugin-data/factonio/repos.json`, per-workstream specs, designs, and reports under `<HERMES_HOME>/plugin-data/factonio/runs/`, and the append-only decision trail in `<HERMES_HOME>/plugin-data/factonio/trail.db`. `hermes factonio add` clones a repository (unless `--no-clone`) to `--path` or `<repos_root>/<owner>/<name>` (default `~/dev`; an existing `<repos_root>/<name>` checkout whose `origin` is the same repository is reused, and a path claimed by another registered repository or occupied by an unrelated checkout fails closed), and Implementation works in git worktrees under that checkout.

See [SECURITY.md](SECURITY.md) for the full trust model and how to report vulnerabilities.

## Developing and contributing

Contributions are welcome — bug reports, skill improvements, orchestrator/watchdog fixes, Desktop UI enhancements, tests, and documentation.

### Local development checkout

```bash
git clone git@github.com:omnim-ai/factonio.git
cd factonio
ln -sfn "$PWD" "${HERMES_HOME:-$HOME/.hermes}/plugins/factonio"
hermes plugins enable factonio
hermes skills trust   # auto-loads contributor skills in .agents/skills/ (e.g. update-readme-media)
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

Read **[CONTRIBUTING.md](CONTRIBUTING.md)** for PR expectations, core invariants, and the change-to-checks guide, and **[docs/development.md](docs/development.md)** for setting up a pinned Hermes checkout, understanding the zero-build Node ESM Desktop test harness, and keeping README screenshots/GIFs up to date via the [`.agents/skills/update-readme-media/SKILL.md`](.agents/skills/update-readme-media/SKILL.md) contributor skill (enforced on UI PRs in CI).

Report security vulnerabilities privately through **[SECURITY.md](SECURITY.md)**. See **[GitHub Releases](https://github.com/omnim-ai/factonio/releases)** for release history.

## Acknowledgments

Special thanks to **Lauren Tan ([@poteto](https://x.com/poteto))** and **[pstack](https://github.com/cursor/plugins/tree/main/pstack)** (MIT License). Factonio's worker contract and phase skills adapt several pstack engineering patterns:

- **Worker execution contract:** the card's acceptance bar is the whole bar, autonomy on reversible choices, and no blocking on pre-existing base defects.
- **Definition rigor:** data-shape-first design, an Architect step with two candidate shapes, empirical prototypes, a Throughput Checkpoint before the task DAG, and binary-search bug diagnosis.
- **Implementation discipline:** the Attack the Premise circuit breaker, skeptical review-thread triage with prompt-injection hygiene, comment hygiene, and a short PR briefing template.
- **Verification and merge rigor:** run-proven findings, blast-radius proof, base-vs-PR attribution, tri-state `pass`/`reject`/`inconclusive` verdicts, the tiered PR gate, live merge readback, and `git patch-id` verdict continuity.
- **Wave 2 adaptations:** `show-me-your-work` (the append-only `trail.db` decision trail and `factonio_log_decision`), `ketchup` (decision-ready human handoffs in the orchestrator skill), `/correct` (the retro's recurring-mistake mining, enforcement ladder, and prove-it-fails rule, plus escaped-regression Verification Gap Analysis), `worktree-audit.sh` (safety-bucketed worktree audit and opt-in pruning), and side-effect liveness (watchdog progress detection beyond heartbeats).
- **Wave 3 adaptations:** stacked PR landing (`base_branch` / `stack_parent_pr` implementation cards and `--onto` restacks in a throwaway worktree with `git patch-id` verdict continuity via `factonio_restack_pr`), and an opt-in multi-model review panel (`rigor: high` verification fanned out across distinct vendor families with fail-closed consensus via `factonio_evaluate_panel`).

pstack's copyright and permission notice is reproduced in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Setting this up for your team

Factonio is free and MIT-licensed. If you want help deploying a software factory in your team's repositories, tuning the pipeline for your codebase, or figuring out broader AI adoption in your engineering workflow, reach out at [tony@omnim.ai](mailto:tony@omnim.ai) or connect on [LinkedIn](https://www.linkedin.com/in/antolourenco).

## Affiliation and trademarks

Factonio is an **independent open-source project by [Omnim AI](https://github.com/omnim-ai)**. It is built for compatibility with [Hermes Agent](https://github.com/NousResearch/hermes-agent) and is not officially affiliated with, endorsed by, or sponsored by Nous Research.

## License

Licensed under the [MIT License](LICENSE).
