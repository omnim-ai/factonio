# Pipeline: Phases, Verify and the Merge Gate

Scope: how a [Workstream](https://factonio.omnim.ai/docs/reference/glossary/#term-workstream) moves through Factonio's four Phases, two-stage Verify, bounded Retries, local-first publishing and the Merge Gate.

**[← README](../README.md)** · [Configuration](configuration.md) · [CLI, tools and API](cli-and-tools.md) · [Compatibility](compatibility.md)

Workers run on a headless `factonio` profile. An [Information Barrier](https://factonio.omnim.ai/docs/reference/glossary/#term-information-barrier) during Verify stops confirmation bias and test overfitting.

![Factonio pipeline: Define, optional Design, parallel Build, isolated Code Check and Behavior Check behind an Information Barrier, then the exact-HEAD Merge Gate](images/architecture.svg)

Canonical domain terms and pipeline boundaries are enforced in `vocabulary.py` and `tests/test_architecture_invariants.py`.

## The four Phases

Each Workstream runs Define, an optional Design, Build and Verify. The [Manual](https://factonio.omnim.ai/docs/learn/how-factonio-works/#the-four-phases) explains each Phase, Specification, Acceptance Contract, Holdout, Unit, Card and Change.

1. **Define (`factonio:define`)** writes the **Specification** `spec.md` (criteria, plan, Unit DAG), the public **Acceptance Contract** `acceptance.md` (on new Workstreams [generated from `spec.md`](#generated-acceptance-contract)) and hidden prose **Holdouts** in `holdout/`.
   - Read the result with `hermes factonio plan review <repo> <workstream>` in your own terminal, with or without a Design. `plan status` says where the plan stands. A review alone is a preview and changes nothing.
   - **Plan approval** (off by default): after `hermes factonio plan policy <repo> --set ask`, no new Design or Build starts until you approve its exact plan with `plan review <repo> <workstream> --choice approve`, or directly in the Desktop Inbox, Sidebar or Inspector. This covers a Design Arena, further Units, stacked Builds and Retries. A Define Arena can still write the plan. Quick and skip-Define starts are refused.
     - `--choice hold` keeps the plan waiting until you choose again. One approval covers every Unit of the unchanged plan.
     - `--choice request-changes --why "<feedback>"` closes this exact plan to approval and returns it to Define in the same Workstream. One new Define Card gets your feedback, the original request and the obligations of its mode. New Design and Build work waits until you approve the replacement, even if its text is the same. No Retry is spent.
     - If that Card cannot be created yet, for example while other Cards of the Workstream are open or it is paused, the request stays recorded and `plan status` says `changes_requested`. Repeat the same command with the same feedback to finish the delivery. It never creates a second Card for one request.
     - Any edit to `spec.md` or `acceptance.md`, a new Define result, or turning the setting off and on needs a fresh approval.
     - Approving starts nothing. Continue the session that drives the Workstream, which requests the Design or Build again. Work already created keeps running.
     - It is separate from `design_approval`: neither one stands in for the other. The Design step below shows how the two combine.
2. **Design, optional (`factonio:design`)** runs for UI (`has_ui: true` or on request). `design_provider: hermes` (default) builds HTML/CSS previews, `claude-design` uses the `claude` CLI, `design_provider: off` skips it.
   - `design_approval: ask` (default) waits for you before Build, `design_approval: auto` does not.
   - While plan approval is on, a UI plan (`has_ui: true`, or any plan you asked a Design for) goes plan, then Design, then Build:

     | `plan_approval` | `design_approval` | Before Build |
     |---|---|---|
     | `ask` | `ask` | You approve the plan, Design runs, you approve that Design |
     | `ask` | `auto` | You approve the plan, then Design runs and completes |
     | `auto` | either | No plan stop, and Design works as described above |

     - Every Build of that plan waits, because Factonio cannot tell which of its Units touch the UI. A plan with no UI, or with `design_provider: off`, skips Design but never the plan approval.
     - Only the newest Design counts, made for the approved plan. After a revision request or a changed plan, a new Design is needed. Each such Design Card writes its own `designs/<key>/` directory. Build links only that Card's directory, and Verify only the one its Build was given, unless you asked for a revision of it. Files left in `design/` release nothing.
   - Design delivers the smallest design you can approve and Build can implement without guessing: a binding `DESIGN.md`, self-contained HTML previews and rendered screenshots, scaled to the change.
3. **Build, parallel (`factonio:build`)** runs each Unit as a `[build]` Card in its own Worktree. It reads `spec.md` and approved `design/`, never `holdout/`, and opens a Change (PR or MR).
4. **Verify, isolated (`factonio:verify-code` + `factonio:verify-behavior`)** has two stages.
   - **Mechanical Verification (zero-LLM)** runs the [Harness](https://factonio.omnim.ai/docs/reference/glossary/#term-harness) (Doctor, required hooks, read-only probes, Gate Loosening checks) and **Formal Check** on the exact `head_sha` in a throwaway worktree, never the prose Holdouts.
   - `gate_verify_on_ci` sets a CI pre-gate: `auto` waits for green CI only before `rigor: high` Verification Panels (multi-vendor Code Checks plus one Behavior Check), `always` before every AI check, `never` never. Local checks run while required CI is pending, and a local failure is reported at once. Only failed CI skips them. The **Merge Gate** still enforces CI.
   - Its `head_sha`-pinned `mechanical_verify` receipt goes to the Decision Trail (the decision log). A failed or pending one spawns no AI check.
   - A passing receipt earns the fast path: Behavior Check is skipped only when zero Holdouts exist.
   - **AI Verification** runs two isolated checks in parallel that skip what Mechanical Verification proved.
     - **Code Check** (`[verify:code]`) reads `spec.md` and `git diff`, never `holdout/`. It judges Specification fidelity, semantics, blast radius and gate integrity (`.factonio/formal/` too), not tests.
     - **Behavior Check** (`[verify:behavior]`) runs the artifact against the Acceptance Contract and `holdout/`, never source or diffs, for prose, interactive, exploratory and UI checks.

## Retries and the Merge Gate

A rejected **Verdict** starts a bounded Retry, and a Change lands only at its exact verified head. The [Manual](https://factonio.omnim.ai/docs/learn/retries-panels-stacking-and-trail/#the-exact-head-merge-gate) explains both.

- Retries stop at `max_retries` and report only observable symptoms. Each Retry Build Card and assessment Card carries the generated findings ledger, with every finding's complete safe evidence bound to the Verdict run or receipt that recorded it. A Retry Build completes only once its `corrections` cover every mandatory finding. A new Code Check report states its checked coverage and each blocker's cause.
- Open `scenario` or `verification` findings never get a Build Retry. They go to a scenario fix (a Define amendment) or a verification fix. When a later Verdict reports one `open` again, Verify is refused until a `verification_fix` decision records the fix for that exact recurrence.
- At the limit no Build is created. Nor is one below the limit when a check reports the same blocking `code` finding still open, by id, on a new head after a completed repair of it. Similar wording is not a repeat. One read-only `[assess]` Card decides exactly one outcome (`complete_fix`, `different_approach`, `spec_conflict` or `verification_problem`) with a recommendation, and the orchestrator asks the owner once. Only the owner's recorded `retry_limit_decision` lets Builds continue. `hermes factonio retry-decision` or the approval-gated `factonio_record_retry_decision` records it. At the limit the Desktop Inbox (the dashboard's `POST /retry-decision`) does too, but the Desktop does not show a wait below the limit. Nothing proceeds on silence, and archiving the assessment Card below the limit does not end the wait: restore it to Ready on the Hermes Kanban board so it can finish, then decide. An assessment is decided once: if its Card runs again after a CLI, tool or plain dashboard decision, that decision no longer counts. Archive that Card and request the Build again, which starts a new assessment to decide on. If the reviewed Build Card is archived, keep it archived: the PM first reconciles the delivery it already made. The dashboard records the assessment's recommendation as the why, so there is no reason to type. The exception is `different_approach` / `spec_conflict` in a `quick` Workstream: with no Specification to amend, the owner types the reason that directs the next Build. It then asks the Workstream's driving session to continue when the Hermes host allows it. Otherwise it tells the owner to continue that session by hand.
- The decision's first step needs no chat. While the Hermes dispatcher runs, Factonio itself starts the one Build or Define amendment the decision allows, on the reviewed branch or Change. `verification_problem` becomes a follow-up for the PM instead, never a Build. A request by hand that came first counts as that step. A pause or a plan that waits for you is a visible hold, checked again every minute. Evidence that changed since the decision starts nothing, by hand either. `hermes factonio trail --card <assessment_card_id>` shows whether the step is queued, held, refused or escalated, who acts next and how long it took.
- Forge CI (none for `local`), both checks and every required [specialist reviewer](configuration.md#required-specialist-review-at-publication-and-landing) must pass on the **exact live `head_sha`** (a failing required reviewer only through its own [owner countersign](configuration.md#owner-countersign-of-failing-specialist-reviewers), never a built-in one). The Change then lands with `merge_method` (default `squash`) under `merge_policy: auto`, or waits under the default `merge_policy: ask`.
- `factonio_change_gate` / `hermes factonio change-gate` read a Change's live HEAD SHA, mergeability, reviews and CI. `--stack` / `stack_change_ids` gate a stack bottom-to-top.
- `factonio_land_change` / `hermes factonio land-change` land only at the verified HEAD SHA (see the [CLI reference](cli-and-tools.md#cli-subcommands-hermes-factonio-)).
- **Forge:** with your `gh auth` / `glab auth` token Factonio reads metadata, CI and issues, and pushes, opens, closes and merges PRs / MRs per `publish_policy` and `merge_policy`. `local` only merges verified branches into its default branch.
- Both policies default to `ask`. A `pre_tool_call` hook blocks `factonio_land_change` / `factonio_publish_change` in the `factonio` worker profile and unattended, YOLO or approvals-off sessions.
- Elsewhere it asks you to approve the exact call (`head_sha`, Workstream and destination included). Only approval, never a denial or timeout, authorizes it.
- Keep forge branch protection on.
- **Stacked Changes:** a Build Card can stack on a parent Change (`base_branch` / `stack_parent_change_id`). After the parent lands, `factonio_restack_change` / `hermes factonio restack-change` rebase the open children in a throwaway Worktree and report `git patch-id` Verdict continuity.
- **Open children at landing:** a GitHub landing with `delete_branch` (default) moves each open direct child to the branch the parent landed on, then reads it back. Every open Change on the forge counts, with or without a Factonio record. A child stays put when its own Workstream is paused or anything about it is uncertain. A long-lived source branch is the default branch or one covered by any branch protection or ruleset. Open Changes based on it are not stacked children, so they keep their base. They also keep it when the forge cannot say whether the branch is protected. GitLab landings report children without moving them. Factonio never deletes the remote parent branch, because no forge can delete it only while nothing targets it: remove it yourself once unused. The result and the parent's `land_change` row carry the same `child_protection` report. Restack a moved child by its own number: `restack-change <repo> <child> --parent-change <parent> --new-base <landed base>`.
- **Absorbed children:** a child the forge already merged into the parent's branch has nothing left to restack. The parent may land on the default branch with its own Verify passed and recorded at the exact landed head (a legacy Verdict that records no head lands the parent alone). That landing then settles each tracked direct child that the forge merged into the parent branch no later, with its merge commit in that head. The forge must also attest, after the merge, that the parent landed on the default branch its gate saw and name the full merge or squash commit it put there. Only structured Build handoffs and publications locate or claim a child: a Change reference in Card text does neither. One `land_change` row (`result: merged`, `absorbed: true`) names the parent landing decision, both Changes, the child merge commit and the parent head. The child's Unit then reads Merged. A child merged later, into another branch or outside the landed head stays unsettled and still blocks Done. So does one already recorded closed, one with any recorded Build handoff or active publication naming another forge, host, repository, Change number or an unreadable URL, or any unreadable Build handoff (whatever its age). So does one that a Build or publication of another or an unknown Workstream names, whatever base it records. So does one whose proof cannot be read, or whose parent's head branch the forge does not attest is in the registered repository (a fork or unknown). An active publication of the repository whose recorded evidence cannot be read, or a registry or discovery failure after the parent's row is recorded, settles no child. Nothing else changes: the parent landing stands, and no child Verify, review or branch deletion is claimed.

## Needs you: blocking items only

`GET /v2/inbox` puts every item in one `lane`, and only `needs_you` items count toward `Needs you`. The [Manual](https://factonio.omnim.ai/docs/guides/desktop-ui/#needs-you-blocking-items-only) explains the lanes.

- It feeds the inbox `need_you_count` and preview, `/status.attention`, each Workstream's `needs_you_count`, `needs` and status, and each Unit's `need`.
- Others keep their actions, in `handled` (a Build Retry runs) or `maintenance` (`maintenance_count`, with a `lane_reason`).
- A rejected Change needs a countersign only while its stored gate snapshot says `open` (an unlanded local branch counts) and no Build Retry runs.
- **Not accepting a round:** beside Countersign, `Don't accept this round` leads to that exact review on the signed-in Hermes Dashboard (`/factonio?rejection=<item_id>&version=<version>`, a path to copy). Only `Confirm dismissal` there records it (`dismiss_rejection`). The item moves to `Being handled` with its evidence and `Undo dismissal` (`undo_rejection_dismissal`), which takes the same route.
  - A dismissal removes the prompt and nothing else. The round stays rejected, landing stays blocked and no Retry starts. It never expires.
  - It holds for that round only. A new round or a rerun asks again, even at the same head. A queued or running Build Retry takes precedence over both choices.
- A failed forge read keeps the stored state. A merged, closed or unread Change is `maintenance`.
- `POST /v2/refresh {}` re-checks, in the background, each countersign Change whose snapshot is missing or due.
- An unapproved Harness needs you only while an active Workstream (a running, ready, todo, blocked or triage Card) uses it.
- Every item of a closed Workstream is `maintenance`.
- Each item serves an `intervention`: a worker `decision` with its options, a guard `blocker` (nobody waits for a reply), a `gate`, or a `message` when no request is bound to the current block. Its `responses[]` are drafts only: nothing is sent or changed until you send one. A `decision` the owner can answer in place also serves its answer in `actions[]`.
- **Refused Define handoff:** a Define Card carrying the `factonio:define` skill gets its `kanban_complete` refused, naming each failed check, until its declared outputs pass. The Card stays `running` meanwhile. The [Manual](https://factonio.omnim.ai/docs/learn/safety-gates-and-threat-model/#the-handoff-gate) explains the gate.
  - `spec_missing`, `spec_task_dag_missing`, `spec_references_hidden_scenarios`: `spec.md` with a `## Task DAG` Unit line naming no hidden scenario path or file.
  - `acceptance_missing`: a non-empty `acceptance.md`.
  - `use_cases_missing`: `spec.md` and `acceptance.md` each need a plain-text `## Goals and acceptance criteria` holding a `### Use cases` heading (level 3 to 6). At least one unindented one-line entry `- Starting state: ... Action: ... Expected: ...` must follow it, each label once, in that case and order, each value with a letter or digit. Other lines are ignored. From the top of the file to the end of that section, no code fence, `<` or `&` is allowed. Headings are those the CommonMark parser markdown-it-py reports, and only the first Goals section counts. The line names the file and the expected shape.
  - `use_cases_unverifiable`: markdown-it-py cannot be imported, so the use cases cannot be checked. The line names the missing module.
  - `acceptance_differs`, `spec_outline`, `spec_boundary_uncertain`, `spec_section_blank`, `spec_criterion_missing`, `spec_invalid`, `acceptance_invalid`, `spec_references_private_material`, `acceptance_references_private_material`, `contract_format_invalid`: only on Cards with a [generated contract](#generated-acceptance-contract). Each line says what to correct.
  - `scenarios_missing`, `scenarios_not_prose`: one or more non-empty prose `.md` scenarios and nothing else.
  - `report_missing`: `investigate` needs only the report.
  - `outputs_undeclared`: the Card header is malformed. Restart the Workstream.
  - Arena Cards (competing Define or Design candidates) and Cards titled `[define]` without the skill are exempt.
- **`role_drift` block:** a Define Card's tool calls except `kanban_block` are refused while its own worktree has a modified or staged tracked file (`git status --porcelain --untracked-files=no`). They are also refused once its current run reaches 1,800 seconds with `spec.md` (`investigation.md` for `investigate`) missing or empty. Scratch and other checkouts never count. Keep what you want on a Build branch, restore the listed checkout (`git restore --staged --worktree --recurse-submodules .`) and unblock. The [Manual](https://factonio.omnim.ai/docs/learn/safety-gates-and-threat-model/#the-role-drift-guard) explains the guard.
  - The worker blocks the Card `needs_input`, reason `role_drift:` plus each checkout and file. The first hit writes one reserved `role_drift` Trail row.
  - The guard reverts nothing. The restore resets listed submodules too, and the next call re-checks.
  - Its Needs you card reads the report as is until you press `Check again` (see [intervention cards](#needs-you-intervention-cards)).
  - After a deadline stop, unblock the Card: the new run gets its own 1,800 seconds.
  - Never delete the worktree of a running Card: a missing worktree or a failing `git status` fails closed.
  - Untracked files, new commits and a moved `HEAD` never count. `role_drift guard failed closed`: git or the Card read failed, fix it.
  - A worker ending its turn without `kanban_block` is respawned and refused. Three in a row park the Card `blocked` (sticky) with a `protocol_violation` error.
  - The `role_drift` row carries the worker's run id, so the block that follows is served as a guard `blocker` that names what the guard reported: modified tracked files, the missed output deadline or both. Only reported files offer `Check again`, which does not check the output.
- **`kanban_block` handoff check:** on a Card carrying a `factonio:*` skill, a worker's `kanban_block` with kind `needs_input` is refused, with instructions, until `factonio_request_intervention` recorded a request in the same run. It refuses at most twice per worker process (overlapping checks run one at a time, so the count and numbering stay exact), then the block proceeds. Hermes tells overlapping hook calls apart by their `tool_call_id`. Calls sent without one are one call to Hermes, and Hermes refuses the overlapping ones itself (`timed out or is still running`) before Factonio sees them. It never refuses other kinds, a run without `HERMES_KANBAN_RUN_ID`, a process whose calls the `role_drift` guard refused, or when its own read fails.

## Generated Acceptance Contract

A new `feature`, `bug`, `refactor` or `perf` Define Card is stamped `- Acceptance Contract format:`. Its author edits only `spec.md` and generates `acceptance.md` with the command on the Card. Every later plan revision and amendment of that Workstream carries the stamp. Older Workstreams, quick and skip-Define starts, investigations and Arena Cards keep their rules.

```sh
python3 -B tools/define_outcomes.py render DIR   # create or atomically replace DIR/acceptance.md
python3 -B tools/define_outcomes.py check DIR    # compare the pair, write nothing
```

- **Content:** the Goals and acceptance criteria, Non-goals and Verification commands sections of `spec.md`, byte for byte and in that order.
- **Accepted `spec.md`:** a `# Title` line, then `## Goals and acceptance criteria`, `## Non-goals`, `## Technical approach`, `## Verification commands` and `## Task DAG`, once each and with content. `## Failing Regression Test`, `## Verification Gap Analysis` and `## Arena Synthesis` may be added and stay out of the contract. No other level-2 heading is accepted: no other line may start with exactly two `#`, code blocks included. `### Use cases` and other `###` or deeper headings are fine.
- **Refusal:** exit 1 with a reason that quotes neither the documents nor a path. The previous `acceptance.md` stays as it was.
- **Handoff and plan review:** both refuse a pair that is not exactly this, even when each document looks valid alone, and repair nothing. Agreement approves nothing: promise and plan approvals still apply.
- **Assigned rounds:** a Behavior Check keeps the version it was assigned.

### Typed definition (offline preview)

The same tool can check a plan written as one `definition.json` and generate both documents from it. No Card, handoff or review reads this format yet, so it neither replaces `render` and `check` nor approves anything.

```sh
python3 -B tools/define_outcomes.py validate < definition.json       # print `valid`
python3 -B tools/define_outcomes.py public UNIT < definition.json    # print what the Unit with this ID must deliver
python3 -B tools/define_outcomes.py render-definition DIR            # DIR/definition.json -> spec.md and acceptance.md
python3 -B tools/define_outcomes.py check-definition DIR             # compare both, write nothing
```

```json
{"schema_version": 1, "title": "Receipt", "has_ui": false,
 "units": [{"id": "print", "title": "Show receipt", "depends_on": []}],
 "criteria": [{"id": "visible", "kind": "local", "outcome": "The receipt is visible.", "scope": {"units": ["print"]},
               "cases": [{"start": "A saved order.", "action": "Open the order.", "expected": "One receipt appears."}],
               "checks": ["Open a saved order."]}],
 "non_goals": ["Refunds."], "approach": "Keep the existing layout."}
```

- **Scope:** `{"units": [...]}` names the Units that own a criterion, `{"workstream": true}` makes it a constraint on every delivery. Naming every Unit is not the same as the Workstream. Each Unit needs a `local` criterion that applies to it.
- **Kind:** `local`, or `forge_checks` / `forge_review` for the two aggregate forge results. Those two take one fixed outcome text, which a refusal quotes.
- **Private text:** `approach` and the optional `regression`, `gap_analysis` and `synthesis` appear only in `spec.md`.
- **Unit contract:** the criteria the Unit owns or shares and the Workstream constraints, once each. It names no other Unit, dependency or approach.
- **Refusal:** exit 1, `refused:` and the field by position, without repeating the input. An unknown field, a repeated ID or outcome, an unresolved reference or a cycle refuses the whole file. The previous documents stay as they were. A render can also fail after it began to replace them, for example in its final comparison. It then undoes its own writes: it puts each previous document back, or removes the new one if there was none before. An edit saved meanwhile [can be lost](#editing-during-a-render). `views_unrestored` names each document it could not undo: either the hidden `.previous` file beside it that keeps the earlier version, or that there was none before and the new document could not be removed.
- **Size:** `definition.json` and each generated document may hold at most 1 MiB of UTF-8. Quoting can make a document larger than its source, so `validate` does not promise that every document fits. `public` measures only the contract it prints. `render-definition` and `check-definition` measure both documents. One that is too large is refused with `view_too_large`, never cut short.
- **Overlapping renders:** `render-definition` writes alone in its directory until it has finished or put the documents back. Another `render-definition` or `render` there meanwhile changes nothing and exits 1 with `views_busy`. Run it again afterwards. This coordinates Factonio's render commands only. It does not hold off an editor or any other program.

#### Editing during a render

Change `definition.json` and generate both documents again. Do not edit `spec.md` or `acceptance.md` while a render runs, because a failed render can discard your save without a warning. Before it undoes each document, it checks whether the file is still the one it wrote:

| Your save of `spec.md` or `acceptance.md` | A previous version existed | First publication |
|---|---|---|
| Already visible at that check | Your save stays | Your save stays |
| After that check, before the document is put back or removed | Overwritten by the previous version | Deleted |

None of these four outcomes reports `views_unrestored`. That warning means only that putting back or removing a document failed, so its absence does not prove that your save survived.

## Needs you: intervention cards

A blocked Card brings you a decision, not a log to read. Each inbox item renders as one intervention card in the Work tab, the Inspector and the sidebar, where each question sits under the Unit, stage, Workstream or Repository it is about. The card shows the fields the item serves in `intervention` and never reads the worker's prose for meaning.

- **Brief:** the headline, why it matters, who can act, the worker's recommendation, then each option with its consequence, all in full at any width. `N comments since this was raised` counts comments by anyone but the assignee since the block (`replies_since`). A Card in `triage` reads `Parked after N blocks` (`parked`).
- **Request:** a worker calls `factonio_request_intervention` before its `needs_input` `kanban_block` (the handoff check above). The request binds only to that run's block, so an answered question shows under `Earlier on this card`, never as the current one.
- **Answer in place:** a worker's question shows its goal, why it is asked now and what each option changes. `Send` beside an option posts that answer as one comment and resumes only that Card. Nothing else on the card sends. If the answer is saved but the Card stays blocked, the card shows the saved choice and only `Retry resume`, also after a reload. An already answered, replaced or closed question is never answered again. `Send` is unavailable, with the reason, in a worker, on a Hermes version the guarded resume does not support, and while the Workstream is paused or its pause state is unknown. An answer never lands, publishes, countersigns or approves anything.
- **Drafts only place text:** each response button shows its served `label`, and its served `effect` shows before you press it. A press puts the served `draft`, which names the Card (and the option of a decision), in the chat composer, or on the clipboard when no composer is open. Nothing is sent, unblocked or resumed until you send the draft yourself.
- **Re-check:** a `role_drift` blocker first reads `Reported (age). Not checked since.` `Check again` (`POST /v2/inbox/{item_id}/recheck`) reads `git status` in the reported registered checkout and records one `blocker_recheck` Trail row. The card then reads `Still present` with the files modified now, `Cleared` with `Draft resume request`, or `The checkout could not be read`. It changes nothing in the checkout.
- **Missing context:** a notice names what is missing for a block with no bound request (`legacy`), a request that cannot be served (`unavailable`: `invalid_request`, `unsupported_schema` or `withheld`) or an older backend's item. The worker message as served and one generic `Draft a reply` follow.
- **Details on demand:** an opened sidebar item, the selected Work item and the Inspector read `GET /v2/inbox/{item_id}` for the whole worker message, comments, what the worker tried and earlier blocks. A closed sidebar item reads nothing.

## Local-first publishing (`publish_policy: ask`)

With `publish_policy: ask`, nothing reaches the forge until you approve. The [Manual](https://factonio.omnim.ai/docs/guides/local-git/#local-first-verification-with-publish_policy-ask) walks through it.

- `publish_policy` and `merge_policy` default to `ask` (globals `default_publish_policy` / `default_merge_policy`). A stored `auto` stays.
- `publish_policy: auto`: Build pushes its branch and opens the Change.
- `publish_policy: ask`: Build only commits locally (no `git push`, `gh pr create` or `glab mr create`). Both checks (and `rigor="high"` panels) verify that `head_sha`.
- On approval, `factonio_publish_change` (`hermes factonio publish-change`) publishes that SHA. Forge CI, the **Merge Gate** and `merge_policy` take over.
- `local` never publishes: `factonio_land_change` (`hermes factonio land-change`) lands verified branches on its default branch.
- A criterion that needs a published Change (forge CI or review) is declared under `### Merge Gate criteria` as `forge_checks` or `forge_review`, so Behavior Check defers it in `deferred_criteria` and local Verify can still pass. Every land path then refuses until the forge reports that evidence at the exact head.

## Verification Panels (`rigor: high`)

A high-Rigor Verify runs one isolated Code Check per model of a multi-vendor `verify_panel` and one Behavior Check on the Verify model. It passes only when every lane does and the Code Checks span >= 2 known vendor families. Panels recorded earlier with a Behavior Check per model stay readable. The [Manual](https://factonio.omnim.ai/docs/learn/retries-panels-stacking-and-trail/#verification-panels) explains the consensus.

- `rigor: "high"` applies per call or via `default_rigor: high`, failing closed below 2 vendor families.
- `gate_verify_on_ci: auto` waits for green CI.
- `factonio_evaluate_panel` (or `hermes factonio panel`) folds the lanes into a fail-closed `pass` / `reject` / `inconclusive` / `pending`, with `merge_allowed` only on unanimous `pass`.
- It adds a `disagreement_summary` and findings, and logs `verify_panel_consensus` to `trail.db`.
- One multi-vendor router can supply every lane (see [Configuration](configuration.md#phase-models)).

## Specialist reviewers

A Repository owner can add reviewers for one concern each, such as SDK compatibility or maintainability. [Configuration](configuration.md#specialist-reviewers) documents the policy, its commands and the API.

- The policy lives only in the Repository registry under the Hermes home. Only the owner writes it, never a worker, an agent tool or a checkout.
- After Mechanical Verification passes, every Verify round spawns one isolated `factonio:verify-specialist` Card per reviewer beside the built-in checks. This includes a docs-only Change, an earned fast path and `rigor: high`.
- A specialist Card reads the Code Check inputs and its own brief. It never reads `holdout/`, another reviewer's brief or other findings, and its Verdict never counts as a Code Check, Behavior Check or Panel lane.
- A `required` reviewer gates publication and landing at the exact head, base and required policy revision. A `reject` or `inconclusive` passes only through its own owner countersign (`hermes factonio countersign --specialist`).
- An `advisory` reviewer is shown and never waited for.
- The [example briefs and offline walkthrough](examples/specialist-reviewers/README.md) show an advisory duplication finding, a countersigned intentional SDK break, a docs-only review and a missing baseline.

## Arena (opt-in)

An Arena runs rival candidates for a contested Specification or Design. The [Manual](https://factonio.omnim.ai/docs/learn/retries-panels-stacking-and-trail/#the-arena) explains the judge.

- `factonio_spawn_arena` (`hermes factonio arena spawn`) spawns one Define or Design candidate per vendor family (>= 2, else it fails closed) and a judge that grafts the canonical artifact. While plan approval is on, a Design Arena and its judge need the approved plan.
- `factonio_evaluate_arena` (`hermes factonio arena status`): read-only progress (`ready_for_synthesis`, `synthesized`).

## Formal backends

`formal_spec` models run on the default `quint` backend (Quint via `npx`) or opt-in `tlc`. The [Manual](https://factonio.omnim.ai/docs/learn/formal-verification/#quint-and-tlc) compares them.

- `tlc` needs an absolute `$FACTONIO_TLA2TOOLS_JAR` and `java` on `PATH`, never downloaded.
- Both stage files in a temp dir, never write the checkout and spawn argv lists only.
- A TLC replay reporting fewer distinct states than trace records is rejected.
- A `formal_spec` hook names the code it `covers`. When that code changes, advance `sync_commit` only after the model check, broken-variant proof and trace replay pass.
- An optional `covered_sha256` (covered files digest) alone decides freshness, squash-safe. `sync_commit` is then provenance.
- `hermes factonio harness verify-trace` replays a trace against its model (Quint, or TLA+ with the opt-in `backend: "tlc"`).
- A `tlc` model check is a bounded `-simulate` run by default (`mode: "simulate"`). `mode: "check"` runs exhaustive BFS (no `-simulate`, `-depth` or `-seed`), judged by TLC's exit code.
- An optional `specification` (a TLA+ identifier such as `Spec == Init /\ [][Next]_vars /\ WF_vars(Next)`) replaces `INIT` / `NEXT` in the `.cfg`.
- `properties` (unique identifiers, `mode: "check"` only) adds one `PROPERTY` line each. `check_deadlock: false` (strict boolean, default `true`) skips the deadlock check.
- Trace replay always uses `init` / `next` with deadlock checks, so a diverging step fails.
- Options left at their defaults are omitted from the canonical config.
