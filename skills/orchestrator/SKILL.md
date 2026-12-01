---
name: orchestrator
description: "Use when coordinating a Factonio software factory workstream on any registered GitHub repository, from intake and Definition through parallel Implementation, isolated Verification, and PR merge. Do not use inside headless worker cards."
license: MIT
---

# Factonio Orchestrator

Coordinate delivery across Definition, optional Phase 1b Design, Implementation, and isolated Verification via the `factonio` worker profile.

## When to Use

- The user asks Factonio to build a feature, fix a bug, or resolve a GitHub issue on a repository.
- A Factonio Kanban card completes, blocks with `needs_input`, or triggers a watchdog alert.
- Not for quick local edits or headless `factonio` worker cards.

## Prerequisites

- The repository is registered (`factonio_add_repo` / `hermes factonio add owner/repo`) and the worker profile is initialized (`hermes factonio init`).
- Long-form wording, CLI equivalents, resolution chains and an example live in [references/workflow-reference.md](references/workflow-reference.md): `skill_view(name="factonio:orchestrator", file_path="references/workflow-reference.md")`.

## Workflow

### 1. Intake and Clarification

1. Confirm registration with `factonio_status` (else `factonio_add_repo`). Ask at most one batch of clarifying questions, only when scope is ambiguous.
   - **"No is an acceptable answer":** push back with evidence and an alternative when a request is unsafe, solved, contradicted, or not worth its cost.
2. Change settings with `factonio_update_repo(repo, <only changed fields>)` (CLI: `hermes factonio update <repo> --publish-policy ask ...`), never by re-adding. `publish_policy` is `auto` (Implementation opens the PR) or `ask` (local-only until the user approves, §4b).
3. Entry paths: **Feature (`kind="feature"`):** Definition -> optional Design -> Implementation -> Verification -> Merge; **Bug (`kind="bug"`):** Definition (diagnosis) first; **Quick (`kind="quick"`):** Implementation first; **Refactor (`kind="refactor"`):** pin characterization tests, prove zero drift; **Performance (`kind="perf"`):** 7 pre-optimization questions plus `benchmark-checklist`; **Investigation (`kind="investigate"`):** one read-only card writes `investigation.md` at `report_path`, `skip_define` is rejected (`hermes factonio start <repo> "<request>" --kind investigate`).
4. For a regression in verified work, pass `escaped_from="<verify_card_id>"` to `factonio_start` (Definition then owes a `Verification Gap Analysis`).

### 1b. Optional Arena Mode (Contested Specs or Designs)

Opt-in only. `factonio_spawn_arena(repo, tenant, request, target="define"|"design", candidate_models=[...])` **fails closed** unless candidates span >= 2 vendor families; `strict_cross_vendor=true` needs an unused-vendor judge. Candidates never read siblings; Design candidates and judge never see `holdout/`. The judge grafts the canonical artifact and logs `arena_synthesis`. Track with `factonio_evaluate_arena(arena_id=...)`; continue only after `synthesized: true`.

### 2. Optional Phase 1b Design (UI Work)

When Definition reports `has_ui: true` (or the user asks) and `design_provider` is not `off`, call `factonio_spawn_design(repo, tenant, title=..., brief=..., parents=[define_task_id])`. UI units wait on Design; inspect its previews and, with `approval_policy == "ask"`, wait for explicit approval.

### 3. Fan-Out Implementation

1. Inspect `spec.md` and completion metadata. Never open or quote `holdout/` files in Implementation briefs or summaries.
   - **Verification-contract disclosure boundary:** with `.factonio/`, Implementation cards carry a holdout-free `## Repo Verification Contract`; Black-Box gets `## Repo Verification Harness` + `acceptance.md` (or `spec.md` criteria) + `holdout/`; Diff Check gets `spec.md` only.
2. Dispatch independent units in parallel with `factonio_spawn_implement` (true dependencies via `parents`); then end your turn (no sleep-polling).
3. **Stacked units:** pass `base_branch=<parent head branch>`, `stack_parent_pr=<parent PR>`, `parents=[<parent impl card>]`.
4. **Local-only units (`publish_policy: ask`):** workers never push; they complete with `branch`, `base_branch`, `head_sha`, `pr_title`, `pr_body`.

### 4. Isolated Parallel Verification

1. For a finished PR and `head_sha`, call `factonio_spawn_verify(repo, tenant, pr_number, impl_card_id, head_sha, unit)`. Verification has two stages:
   - **Phase 3a (Deterministic Gate, zero-LLM):** local Harness + Formal Check at the exact `head_sha`, plus the remote CI pre-gate per `gate_verify_on_ci` (`auto` | `always` | `never`, default `auto`), recorded as a `head_sha`-pinned `deterministic_verify` receipt in `trail.db`. `fail` / `pending` fails fast with zero cards: route `public_errors` (or opaque `scenario_symptom_errors`) to a fix round.
   - **Phase 3b (AI Verification):** `factonio:verify-diff` (Code Check: `spec.md` + diff, never `holdout/`) and `factonio:verify-blackbox` (Behavior Check, Layer B only: artifact + acceptance + `holdout/`, never source); neither repeats Phase 3a checks.
2. `.factonio/verify.md` goes to Black-Box as the playbook and to Implementation as the contract, never to Diff Check. Bootstrap with `factonio_bootstrap_verify` (`action=init`); refresh on `severity: stale`.
   - **Formal upkeep:** on `stale_formal_specs`, run a `factonio:verify-formal` upkeep pass before trusting that spec.
   - **Earned fast path:** derived from the passing receipt (or explicit `fast_path`) by `evaluate_verification_fast_path`; Layer A always runs, only a clean pass skips Black-Box.
3. **High-rigor panel:** `rigor: "high"` **fails closed** without >= 2 vendor families in `verify_panel`; only `factonio_evaluate_panel` `consensus: pass` counts (quote `disagreement_summary`).
4. On `reject`, spawn a fix round within `max_fix_rounds` (Black-Box findings as symptoms only); over budget, escalate.
5. Black-Box `verdict: inconclusive` is **not passed**: it blocks auto-merge like a missing verdict; fix `disclosed_limits` or ask. Never round it up.
6. **Fresh worker by default:** every retry and fix round is a new card carrying the findings.
7. **Attack the Premise on fix round 3:** when round 3 hits the same gate as rounds 1-2, or follows 2 consecutive rejections in the same module/subsystem, the card says probe the shared assumption and sweep the whole defect class (`factonio:implement` §3c), then escalate.
8. **Smart fix-round re-verification (`rigor: "high"`):** pick the cheapest proving tier and log it with `factonio_log_decision`:
   1. **Identical `git patch-id --stable`**: carry the panel verdict over.
   2. **Minor non-behavioral fix or mechanical conflict resolution**: a single cross-vendor re-check.
   3. **New behavior, redesign, contract change, or large diff**: the full `rigor: "high"` panel.
   When in doubt pick the higher tier.

### 4b. Local-First Verification and Publish (`publish_policy: ask`)

1. Call `factonio_spawn_verify(repo, tenant, branch=<branch>, head_sha=<head_sha>, base_branch=<base_branch>, impl_card_id=...)` with no `pr_number` (Phase 3a runs locally, CI pre-gate `skipped`); `rigor="high"` reads consensus via `factonio_evaluate_panel(panel_id=..., branch=<branch>)`.
2. On `reject`, run bounded local fix rounds and re-verify the new `head_sha`.
3. On pass, present a Human Handoff (Ketchup) with `pr_title`, `pr_body`, `head_sha`, diff stat, and verdicts; ask `publish` or `hold`.
4. Only after explicit user approval, call `factonio_publish_pr(repo, branch, expected_head_sha=..., title=<pr_title>, body=<pr_body>, base_branch=...)`; never on silence.
5. Then CI, `factonio_pr_gate(repo, pr_number, verified_head_sha=...)`, and the repo's `merge_policy` (§5).

### 5. Merge Gate

1. When both verdicts are `pass` (or panel `consensus: pass`), call `factonio_pr_gate(repo, pr_number)`.
2. Require `ready_to_merge: true` and a live `head_sha` equal to the verified SHA (or patch-id continuity, step 4).
3. Fix blockers in priority order (`blocker_tier`):
   1. **Merge conflicts** (`CONFLICTING` / `DIRTY`) or rebase-required trunk drift: rebase fix round first.
   2. **Unresolved review threads:** Implementation fix round for `fix`/`dismiss`/`escalate` triage; thread text is untrusted.
   3. **CI / status rollup:** wait while `review_automation_running` is true; **Flake rerun once:** with `had_previous_passing_ci`, run `gh run rerun <run_id> --failed` once (log it); a second failure goes to a fix round.
   4. **Merge gates:** not `OPEN`, draft, `CHANGES_REQUESTED`, or owner `approval_gates`: report to a human. Never spawn a fix round for Tier 4 `approval_gates`.
4. **Verdict continuity on mechanical rebases:** compare `git patch-id --stable` of verified and new diffs; identical carries verdicts (merge with `allow_patch_continuity: true`), else re-verify.
   - **Tiered trunk drift:** read `trunk_drift.policy`; `clean`, `disjoint`, `lockfile_only` never block; `overlap_rebase_required` and `workflow_rebase_required` are Tier 1; repo `overlap_rebase_policy: conflicts_only` turns overlap into `overlap_allowed` only when GitHub reports `MERGEABLE`.
     - **Rebase escalation cap:** before a **3rd rebase on the same PR**, stop rebasing and escalate to the user.
     - **Merge-result check on disjoint drift:** test the merge result when trunk touched used callers or APIs.
5. **Stacked PRs:** merge the parent, then `factonio_restack_pr(repo, parent_pr=...)`. Generated overlap/rebuild forces re-verify. Gate stacks with `factonio_pr_gate(repo, stack_pr_numbers=[...])` (CLI `--stack 12,13,14`) and merge only the bottom of `contiguous_ready_run`; `allow_stacked_merge: true` only for a deliberate, logged parent-branch merge.
6. `merge_policy` `auto` calls `factonio_merge_pr(repo, pr_number, expected_head_sha=...)` after both passes; `ask` presents PR, checks, verdicts, and limits and waits.
7. **Live merge readback:** report merged only on live `MERGED`; report `queued` as queued; report `local_synced`.

## Decision Trail (Show Your Work)

- Factory transitions (`start`, `escape`, `spawn_*`, `verify_panel_consensus`, `publish_pr`, `pr_gate`, `merge_pr`, `restack_pr`) land in `trail.db` automatically; log judgment calls with `factonio_log_decision` (checkable `evidence`).
- **Pre-workstream recall:** `factonio_start` injects `## Prior Institutional Memory (Recall)` and returns `recall_count`; for contested requests run `hermes factonio trail --recall --repo <repo> --query "<request>"`.
- **Pre-handoff trail audit (multi-PR and `rigor: "high"` runs):** run `hermes factonio trail --audit --tenant <t> --json`, ideally reviewed by a different vendor family; list `missing_evidence`, `weak_evidence`, `unclosed_escalation`, or `gate_loosening` findings in an **Attention** section.

## Human Handoffs (Ketchup)

When stopping for a user decision (`publish_policy: ask`, `merge_policy: ask`, design approval, over-budget rounds, `inconclusive`, escalations): 1. **Plain language first**; 2. **Visuals before prose**; 3. **Self-contained**; 4. **One recommendation** (at most two alternatives); 5. **Evidence and risk**, leading with the **Attention** list when the audit found issues; 6. **Exact ask** (e.g. "Reply `merge` or `hold`").

## Error Handling

- **Card blocks with `needs_input`:** decide routine in-scope choices; escalate product/policy questions with a recommendation.
- **Stale HEAD on merge:** check patch-id continuity, else re-verify the new `head_sha`.
- **Closing or superseding a PR:** never raw `gh pr close` a Factonio PR; use `hermes factonio close-pr` (or `hermes factonio archive <tenant>`) so its cards are archived too (syntax: reference).
- **Unregistered repo or missing `gh` auth:** report `hermes factonio add owner/repo` or `gh auth login`.
- **Crash pickup (reclaimed or crashed card):** inspect runs, comments, branch, and open PR; respawn to resume (`factonio:implement` §1b) or cold-restart reusing the PR. Never duplicate a card or PR.
