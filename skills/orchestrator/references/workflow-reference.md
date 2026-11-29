# Factonio Orchestrator Workflow Reference

Supporting detail for `skills/orchestrator/SKILL.md`. The skill is the operational contract; this file holds CLI equivalents, resolution chains, and examples. Load it with `skill_view(name="factonio:orchestrator", file_path="references/workflow-reference.md")`.

## Repository settings (§1)

- `factonio_update_repo(repo, ...)` edits merge policy, publish policy, max fix rounds, default branch, `default_rigor`, and design provider/approval. CLI: `hermes factonio update <repo> --merge-policy ask --publish-policy ask ...`.
- `publish_policy: auto` inherits from `default_publish_policy` when omitted. An explicit null, empty, or invalid value is refused.
- Pass `"inherit"` for `design_provider` / `design_approval` to clear the per-repo override and fall back to the global default.

## Arena (§1b)

- CLI spawn: `hermes factonio arena spawn <repo> --request "..." --candidate <provider/model> ...`. Candidates default to the configured `verify_panel`.
- Candidate outputs: `spec.md` + `holdout/` for `define`, `design/` for `design`, under `runs/<tenant>/arena/<arena_id>/candidates/<slot>/`. Candidates never read siblings.
- The judge depends on every candidate and hand-grafts the canonical artifact, citing each candidate's strengths and risks.
- Status: `hermes factonio arena status --arena-id <id>` (read-only Kanban).
- Design judges write canonical `DESIGN.md` plus one self-contained zero-build `preview.html` variant switcher (Candidate A / Candidate B / ... / Synthesis, plus side-by-side comparison) in the canonical design directory.

## Design approval (§2)

- With `approval_policy: auto`, proceed without waiting. `artifact_url` is set when `claude-design` ran. Present `claude.ai/artifact/...` links, inline static HTML previews (`::preview{file="..."}`), and screenshots (`MEDIA:...`).

## Verification (§4)

- Harness: `hermes factonio harness init <repo>` bootstraps `.factonio/`; review and commit it like code. The harness stages are `Launch -> Doctor -> Drive -> Evidence -> Cleanup`. It is never injected into Diff Check.
- Panel resolution order: override `panel_models` -> `repos.<slug>.models.verify_panel` -> `auxiliary.factonio_verify_panel` -> `settings.verify_panel`. Router ids such as `openrouter/anthropic/...` count as their real vendor.
- Every Black-Box lane keeps `holdout/` and the harness; every Diff lane keeps the barrier.

### Verification-contract disclosure boundary (§3 / §4.3)

| Card | Receives | Never receives |
| --- | --- | --- |
| `[implement]` | `spec.md`, approved `design/`, `## Repo Verification Contract` (verify.md / harness.json paths, hook names + kinds + required/optional, `formal_spec` `covers` + spec / `trace_config` paths, the two pre-flight commands) | hidden scenarios |
| `[verify:diff]` | `spec.md`, approved `design/`, the diff | the harness playbook, hidden scenarios |
| `[verify:blackbox]` | `acceptance.md` when Definition wrote one (else `spec.md` acceptance criteria), `## Repo Verification Harness`, the hidden scenario directory | source, diffs, `spec.md` Technical approach |

Implementers run `hermes factonio harness check . --run-doctor --run-hooks --run-cqs --json` and `hermes factonio harness audit . --json` before opening a PR (`factonio:implement` §2a), so harness failures surface before verification instead of as fix rounds.

### Earned fast path (§4.3)

- `formal_verification.evaluate_verification_fast_path(enabled, rigor, changed_files, pure_core_globs, required_hooks, hook_results, layer_a_result, holdout_scenarios, has_ui, formal_specs_in_sync)` returns `diff_mode` (`fast_path` / `full`) with escalation reasons; pass the result as `fast_path` to `factonio_spawn_verify` (`spawn_verification_pair(fast_path=...)` stamps `## Verification Mode` on Diff cards and `## Black-Box Execution Layers` on Black-Box cards; default `None` keeps cards byte-identical).
- Eligible only with `enabled is True`, `rigor: standard`, no UI, in-sync formal specs, a non-empty change set entirely inside `pure_core_globs` touching no high-risk path (harness, dependencies / workflows, DB schema, auth / security, public API, UI / visual), every required hook passing (including `architecture` plus one of `property_test` / `mutation` / `formal_spec`), and a clean Black-Box Layer A.
- Malformed or contradictory hook evidence escalates; Layer B is skipped only when nothing escalates and every hidden scenario is classified `executable: true`. Never fast-path `rigor: high` PRs.

### Formal upkeep (`stale_formal_specs`, §4.3)

When `factonio_bootstrap_verify(action="audit")` or `harness audit` reports `stale_formal_specs`, spawn a `factonio:verify-formal` upkeep card before treating that spec as a gate:

1. Classify each covered-file diff since `sync_commit` as `no_effect`, `model_drifted`, `intentional_promise_change` (with evidence), or `bug_candidate`.
2. Update the model from code before rerunning; re-prove the broken variant (`mutation_proof`).
3. Report model drift separately from product bugs; a `bug_candidate` is a product bug only after live replay against real code (route it to an Implementation fix round).
4. Advance `sync_commit` only after the model check, re-proof, and trace validation pass.

### Fix-round spiral breaker (§4.8)

Trigger Attack the Premise on round 3 when the same gate failed rounds 1 and 2 **or** 2 consecutive rejections landed in the same module/subsystem. The round-3 card asks the implementer to (a) state and probe the shared assumption and (b) fix the whole defect class across sibling inputs and code paths. If the probe points outside the unit (base defect, wrong spec), escalate with the evidence instead of spawning round 4.

### Deterministic Black-Box Layer A (§4.3)

- Layer A runner (zero LLM): `hermes factonio harness run-layer-a <repo> --holdout-dir <dir> [--base <ref>] [--timeout <sec>] [--json]` or `factonio_bootstrap_verify(action="run-layer-a", repo, holdout_dir, base_ref?, timeout?)`. It runs `harness check --run-doctor --run-hooks --run-cqs` plus every executable `.py` (`sys.executable`) / `.js` / `.mjs` / `.cjs` (`node`) scenario script shell-free from the repo root with a bounded timeout, an isolated always-removed `TMPDIR`, `PYTHONDONTWRITEBYTECODE=1` and repo snapshots before/after (any mutation fails closed). Prose (`.md`) and every other file are classified `executable: false`; symlinks, special files, unreadable entries or more than 200 entries fail closed.
- Receipt (barrier-safe: opaque `scenario-NN` names, no paths, file names, script output or prose): `{ok, ran, repo, doctor_ok, hooks_ok, cqs_ok, formal_specs_in_sync, executable_holdouts_ok, required_hooks, hook_results, layer_a_result, holdout_scenarios, errors}`; `layer_a_result` is `{ran, ok, harness_valid, doctor_ok, hooks_ok, cqs_ok, formal_specs_in_sync, scripts_ok, repo_clean, scripts_run, scripts_passed}`.
- `factonio_spawn_verify(..., fast_path={...})` keys (unknown keys raise, malformed values escalate): `enabled`, `changed_files`, `pure_core_globs`, `required_hooks`, `hook_results`, `layer_a_result`, `holdout_scenarios`, `has_ui`, `formal_specs_in_sync`. Copy the receipt fields verbatim; supply `enabled: true`, the PR's `changed_files`, the repo's `pure_core_globs` and `has_ui` yourself.
- `blackbox_mode`: `layer_a_deterministic` only when `rigor: standard`, no panel, `diff_mode: fast_path`, Layer B skipped, zero escalation reasons, a full `head_sha` (pass it for PR targets too; it is stamped on the Diff card as `- Expected HEAD SHA:` and metrics require the `spawn_verify` row to match it) and a clean passing `layer_a_result` (`ran` / `ok` true, every boolean sub-flag (`vocabulary.LAYER_A_BOOL_FLAGS` or any `*_ok` key) exactly `true`, no `false` / `null` value, no holdout reference). Then only `[verify:diff]` (`Diff mode: fast_path`) is created, `verify_blackbox_task_id` / `blackbox_card_id` / `blackbox_model` are `null`, and the scrubbed `layer_a_receipt` is recorded on the `spawn_verify` row. Everything else is `layer_a_and_b` with both cards (`blackbox_card_id == verify_blackbox_task_id`). Local-branch verification status (Desktop Publish PR gate) and metrics (`verification.blackbox.deterministic_layer_a`) accept a deterministic Layer A only with a valid receipt for the exact `(branch, base_branch, head_sha, verify_diff_task_id)`; a missing, malformed, mismatched or failing receipt is `pending` / `inconclusive`, never a pass.
- Formal drift loop (`factonio:verify-formal`, holdout-blind): when a `formal_spec` hook is stale (covered files changed since `sync_commit`), classify each covered diff as `no_effect` / `model_drifted` / `intentional_promise_change` (evidence required) / `bug_candidate` (replay against live code), update the model from code on drift, then re-run the model check (`python3 tools/formal_trace_check.py --config <trace_config> --self-trace-panel --json`), the broken-variant `mutation_proof` (must exit `1`) and the forged-trace negative control (must exit `1`). Only when `classify_formal_drift(...).can_advance_sync_commit` is true, advance `sync_commit` to the commit that last changed the covered files, as the final harness commit, and merge with a merge commit (never squash) so it stays reachable. `mutation_proof.verified_commit` / `sensitivity_probes[*].verified_commit` are provenance and may be orphaned by a squash merge.

## Local-first publish (§4b)

- Diff Check first confirms `refs/heads/<branch>` still equals the expected SHA, then audits `git diff <base_ref>...<head_sha>`; Black-Box runs from a scratch clone at `<head_sha>`.
- Panel CLI: `hermes factonio panel --branch <branch>`.
- Publish CLI: `hermes factonio publish-pr <repo> <branch> --expected-head-sha <sha> --title ... --body-file ...`. `factonio_publish_pr` fails closed on HEAD drift and pushes exactly `<sha>:refs/heads/<branch>`, opens the PR, and reads it back. Publishing never bypasses branch protection or required checks.

## Merge gate details (§5)

- Tier 3 includes a `BLOCKED` merge state with a failing head `statusCheckRollup`. Review automation covers Bugbot, security review, and PR review bots; their findings arrive as review threads.
- Tier 4 `approval_gates` are `ACTION_REQUIRED` / Code Review Gate checks.
- `factonio_pr_gate(repo, pr_number, verified_head_sha=...)` reports `patch_continuity`. The default `factonio_merge_pr` refuses any SHA mismatch and merges with `--match-head-commit`.
- Trunk drift needs a registered local checkout. `disjoint` means trunk touched other files; `overlap_rebase_required` means trunk and PR touched the same file; `workflow_rebase_required` means trunk changed `.github/workflows/`.
- Stacked PRs: `factonio_pr_gate` reports `base_branch`, `default_branch`, and `is_stacked`. `factonio_restack_pr` (or `pr_number=<child>`) rebases each child with `git rebase --onto` in a throwaway worktree, pushes with `--force-with-lease`, retargets the PR, and logs `restack_pr`. Pass `delete_branch: false` to `factonio_merge_pr` only to keep a parent branch for a manual follow-up.
- Stack-wide tier order: Tier 1 conflicts/drift -> Tier 2 threads -> Tier 3 CI failures -> Tier 4 human gates -> `lowest_pending_frontier`, plus `ceiling`.
- Local sync after merge (`local_synced` / `local_sync_note`): the registered checkout's default branch fast-forwards only when safe (clean tree on that branch, or a strict fast-forward ref update when another branch is checked out).

## Decision trail rows

- `spawn_verify` rows carry `rigor` / `panel_id`; `publish_pr` rows use phase `publish` with result `published` / `refused` / `error`.
- Recall covers escapes, superseded dead ends, rejects/blocks, and keyword-relevant decisions from other workstreams on the repo.

## Example

```text
User: Fix issue #18 on acme/payments where duplicate webhooks double-credit accounts.
Orchestrator:
1. Calls factonio_start(repo="acme/payments", request="Fix issue #18...", kind="bug", issue_number=18)
2. Definition reproduces the bug and writes spec.md plus hidden scenarios.
3. Orchestrator calls factonio_spawn_implement(...) for the idempotency fix unit.
4. Implementation opens PR #21 (head abc1234) with unit tests green.
5. Orchestrator calls factonio_spawn_verify(repo="acme/payments", tenant="acme-payments-i18", pr_number=21, head_sha="abc1234").
6. Both verify-diff and verify-blackbox return verdict="pass".
7. Orchestrator calls factonio_pr_gate -> ready_to_merge=true -> factonio_merge_pr -> reports merged PR #21.
```
