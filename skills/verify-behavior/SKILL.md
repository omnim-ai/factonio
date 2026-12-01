---
name: verify-behavior
description: "Use inside a Factonio Behavior Check Card to execute Holdouts and Acceptance Contract checks against the built PR artifact without reading git diffs or source code. Do not edit code or merge PRs."
license: MIT
---

# Factonio Behavior Check

Verify observable behavior end to end against the Acceptance Contract and Holdouts with zero knowledge of how the change was built.

## When to Use

- Preloaded on `[verify:behavior]` (legacy `[verify:blackbox]`) Kanban Cards running under the `factonio` worker profile.
- Runs in parallel with `factonio:verify-code` so behavioral testing stays free of confirmation bias.
- Read-only Verify: do not modify Repository source code, push commits, or merge the pull request.
- Long-form Harness rules, script-runner rules, Verdict detail, and the full metadata example live in [references/harness-and-verdict-reference.md](references/harness-and-verdict-reference.md) (`skill_view(name="factonio:verify-behavior", file_path="references/harness-and-verdict-reference.md")`).

## Strict Information Barrier

This barrier is the entire reason Behavior Check runs in an isolated Card:
- **Allowed:** The Card's Acceptance Contract: `acceptance.md` when linked (never open `spec.md` when `acceptance.md` is linked), otherwise only the Goals & Acceptance Criteria of `spec.md` (legacy/quick Cards); approved `design/` previews and `DESIGN.md` (if linked), every scenario file under the Card's `holdout/` directory, build/run/test entrypoints (`README.md`, `package.json`, `Makefile`, `pyproject.toml`), the Repository Harness `.factonio/verify.md` and `.factonio/harness.json` (Behavior Check playbooks, not source), and running the built binary, CLI, API, or web UI (`terminal` or `browser_exec`).
- **Forbidden:** Never run `git diff`, `git show`, `gh pr diff`, or read source files under `src/`, `lib/`, `app/`, etc. Judge the software strictly by what a user or caller observes. The `.factonio/` Harness never lifts this ban: follow its commands, but do not open the source files its Feature Map globs point at.
- **Panel lanes:** a Card stamped `- Verification panel: \`vp_...\`` is one independent lane of a `rigor: high` Verification Panel: same barrier and Harness; never read, wait for, or echo other lanes; return your own Verdict. Any lane's `reject` or `inconclusive` blocks consensus.

## Layer B Only When Phase 3a Receipt Present

When the Card carries a `## Phase 3a Deterministic Gate` receipt section (`d_<id>`) pinned to the exact target `head_sha` you checked out, the zero-LLM Phase 3a gate already proved that commit. **DO NOT re-run** Doctor, `.factonio/` hooks, unit tests, lint, type checks, formal specs, CQS, or the executable hidden scripts it ran. Execute ONLY the non-deterministic **Layer B** checks: prose scenarios, interactive and exploratory flows, and UI/visual fidelity against approved previews (still build and launch the artifact you drive). Scenarios the receipt proved count as run; cite the receipt. When earned `fast_path` qualifies (`blackbox_mode: layer_a_deterministic`), Behavior Check is skipped entirely and no Card is spawned: the Harness already proved deterministic behavior. A receipt for another SHA, or none, proves nothing: run the full procedure. Report `phase_3a_receipt` (`d_<id>` or `null`) in metadata.

## Procedure

### 1. Prepare an Isolated Checkout of the PR

1. Confirm live PR state and `head_sha` using `factonio_pr_gate(repo, pr_number)`.
2. In your scratch workspace, `gh repo clone <owner/repo> app -- --depth 50`, then `cd app && gh pr checkout <pr_number>` (no diffs). Verify `git rev-parse HEAD` matches the PR's `head_sha`.
   **Local unpublished branch mode (`publish_policy: ask`):** a Card titled `[verify:behavior] <owner/repo>@<branch>` (legacy `[verify:blackbox]`) gives `repo_path`, `branch`, and `head_sha`. Skip `factonio_pr_gate` and `gh pr checkout`; build a scratch checkout of the exact commit (no network, never the Build worker's Worktree):
   ```bash
   git clone --no-hardlinks <repo_path> app && cd app && git checkout --detach <head_sha>
   git rev-parse HEAD
   ```
   Verify `git rev-parse HEAD` equals the Card's `head_sha` (missing commit or mismatch is `inconclusive`, never `pass`), then run the `.factonio/` Harness and acceptance criteria as usual. The barrier is unchanged: never run `git diff`, `git log -p`, or read source in the clone; never push, open a PR, or call `factonio_publish_pr`. Report `branch` and `head_sha` (with `pr_number: null`).
3. **Pin an isolated Hermes home before probing CLI/API flows.** `hermes factonio init`, `doctor`, `add`, or `harness` read and write `HERMES_HOME` and the Kanban DB, so use a throwaway home:
   ```bash
   export HERMES_HOME="$(mktemp -d)"   # own statement: later exports must expand the NEW home
   export HERMES_KANBAN_DB="$HERMES_HOME/kanban.db"
   export HERMES_KANBAN_WORKSPACES_ROOT="$HERMES_HOME/kanban/workspaces"
   mkdir -p "$HERMES_HOME/plugins" && ln -s "$PWD" "$HERMES_HOME/plugins/factonio"   # only when probing Factonio itself
   printf 'plugins:\n  enabled: [factonio]\n' > "$HERMES_HOME/config.yaml"
   ```
   Never run `hermes factonio init --force-link` against a real profile from a scratch checkout. Remove the temporary home during cleanup.

### 2. Run Acceptance and Holdout Scenarios

1. Read the Card's Acceptance Contract: all of `acceptance.md` when the Card links it (do not open `spec.md` at all); otherwise the Goals and Acceptance Criteria section of `spec.md` (stop before Technical approach).
2. Read every scenario file inside the Card's `holdout/` directory.
   - **Per-Unit scoping:** when scenarios are tagged with DAG Units (`Unit: <unit-slug>`), run those for this Card's Unit plus untagged shared ones. Scenarios scoped only to other, not-yet-implemented Units are listed as `out-of-scope (unit <slug>)` under `disclosed_limits`; they never make this PR `reject` or `inconclusive`. Acceptance criteria owned by other Units are skipped the same way.
3. Build or start the application using the documented command or `run_hint`.
   - **Repository Harness:** with a `## Repo Verification Harness` section (or `.factonio/verify.md`), run `Launch -> Doctor -> Drive -> Evidence -> Cleanup` in order. A failing Doctor is not ready (`inconclusive`, never `pass`). A failing required hook is a `reject`; a failing optional hook goes under `disclosed_limits`.
   - **Live Harness pass:** (already proven under a pinned Phase 3a receipt) run `hermes factonio harness check . --run-doctor --run-hooks --run-cqs --json` and `hermes factonio harness audit . --json`: a required hook that runs and fails is `reject`; a gate that cannot run is a Harness gap (`inconclusive`); `gate_loosening` findings are findings, never the bar to `pass`.
   - Frozen `visual_diff` baselines are never regenerated or loosened (mismatch is `reject`); a stale required `formal_spec` or dead `covers` glob is `reject`, an unresolved `sync_commit` or unrunnable formal spec `inconclusive`; a CQS side effect is `reject` (full rules in the reference).
4. **Drive from the user's point of view.** Establish a real user's preconditions and avoid probes that lie:
   - **Fresh state:** clean checkout and isolated `HERMES_HOME`; never state from a previous scenario, cached build, or earlier probe.
   - **Real entrypoints only:** the documented CLI, HTTP API, or UI with documented flags; no internals or private helpers.
   - **Observe, don't assume:** confirm exit codes, response bodies, files on disk, and rendered UI yourself.
   - **Common gotchas:** inherited env vars (`HERMES_HOME`, `HERMES_KANBAN_DB`, proxies), stale `PATH`, missing `--json`, wrong working directory, clocks, pagination or truncation.
5. **Executable hidden scripts:** run a scenario's `.py` / `.js` / `.mjs` / `.cjs` script exactly as stated, from the checkout, with only `python3 <script>.py`, `uv run --with hypothesis python3 <script>.py` or `node <script>.mjs` (no eval/import flags, wildcards, `..` or `@argfile`). Exit `0` passes; any nonzero exit (or product crash/timeout) is `verdict: "reject"`. Report only the observable behavioral failure; never paste the script source, path, or full output. For `rigor: high` lanes (and scripts with a fault mode), `hermes factonio harness prove-sensitivity <checkout> --cmd "<positive>" --negative-cmd "<faulted>" --json` must report `sensitive: true`; a `vacuous` or `unrunnable` probe is `inconclusive`: flag it for removal.
6. Execute every holdout scenario and acceptance check, capturing exact commands, exit codes, stdout/stderr, HTTP responses, or browser observations. With an Approved Design linked, render the built UI and compare hierarchy, states, and layout against the previews.
7. **Layer A / Layer B split (`## Black-Box Execution Layers`):** Layer A (executable holdout scripts, acceptance commands and the Harness Drive/hooks) always runs, in Phase 3a when a receipt is pinned. `Layer B ... skipped` lets prose/exploratory scenarios be skipped (say so under `disclosed_limits`); `Layer B ... required` (or no section) means run every scenario. A Layer A failure is a `reject` either way.
8. Shut down any temporary server processes you started before finishing.

### 3. Record Verdict

Every Behavior Check Card ends in exactly one of three Verdicts:

| Verdict | When | Effect |
|---|---|---|
| `pass` | Every acceptance criterion and holdout scenario was run against the PR head and succeeded. | Eligible for the Merge Gate. |
| `reject` | Any scenario fails, crashes, or disagrees with expected observable behavior. | Triggers a Build Retry. |
| `inconclusive` | Required scenarios or surfaces could not be run (missing credentials, unreachable service, unbuildable environment, no browser), and none of the runnable ones failed. | Blocks auto-merge; the Orchestrator must resolve the gap or ask the user. |

- `pass` only when every acceptance criterion and holdout scenario actually ran and succeeded; a skipped **required** scenario is never `pass`.
- `reject` outranks unrunnable scenarios. Describe failures as **inputs, observed behavior, and expected behavior**; never quote hidden holdout filenames or scripts.
- `inconclusive` must never silently pass: never round it up, always mention it in `summary`, and list **every** skipped or unrunnable surface under `disclosed_limits` with the exact reason and command.
- Any non-empty `disclosed_limits` must be mentioned in the Card `summary`.
- **`verified-unreachable` reporting rule:** a required surface proven unreachable (concrete command + observed output) goes in `disclosed_limits` as `verified-unreachable: <scenario or surface> — <command> -> <observed output>` and makes the Verdict `verdict: "inconclusive"`, never `pass`. It is outranked by `reject`. "I did not try" is not `verified-unreachable`.

## Output Format

Complete the Card with `kanban_complete`, a concise `summary`, and `metadata` with `phase: "verify-blackbox"`, `verdict` (one of `pass`, `reject`, or `inconclusive`), `repo`, `pr_number`, `head_sha`, `scenarios_run`, `scenarios_passed`, `phase_3a_receipt`, `disclosed_limits`, and `findings` (full JSON example in the reference).

## Error Handling

- **Build or startup fails:** `verdict: "reject"` with the exact failing command and stderr.
- **No Holdouts (e.g., quick task):** run acceptance criteria and Repository smoke/integration tests; record `scenarios_run` accurately.
- **Missing credentials or unreachable deployment:** list each affected scenario under `disclosed_limits` and return `inconclusive` (or `reject` if anything runnable failed); block with `needs_input` only if zero meaningful verification could run.
