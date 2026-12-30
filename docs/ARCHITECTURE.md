# Factonio architecture

Factonio is a Hermes Agent plugin that runs a phase-based software factory (Define, optional Design, Build,
Verify, [Merge Gate](https://factonio.omnim.ai/docs/reference/glossary/#term-merge-gate)) over Kanban
[Cards](https://factonio.omnim.ai/docs/reference/glossary/#term-card). This page is the stable C4 Level 1 and Level 2 view plus the placement
rules the build enforces. Component-level detail (C4 Level 3) is generated on demand, never committed.

- Security boundaries and controls: [THREAT_MODEL.md](THREAT_MODEL.md)
- Python layering source of truth: [tests/test_architecture_invariants.py](../tests/test_architecture_invariants.py)
- Desktop layering source of truth: [.dependency-cruiser.cjs](../.dependency-cruiser.cjs) and
  [tools/desktop/desktop-sdk-imports.ts](../tools/desktop/desktop-sdk-imports.ts)
- Freshness gate: [.github/workflows/architecture.yml](../.github/workflows/architecture.yml) fails a pull request that
  changes a container, store or seam file below without touching this page (or the `no-arch-change` label).

## System context (C4 level 1)

```mermaid
flowchart LR
  owner([Owner]) -->|CLI, Desktop UI, chat| factonio[Factonio plugin]
  factonio -->|plugin API, hooks, kanban_* tools| hermes[Hermes Agent and Kanban]
  hermes -->|dispatches Cards to| factonio
  factonio -->|git / gh / glab argv via git_cli.py| forge[(Code Forges)]
  factonio -->|Worktrees, .factonio/ Harness| repo[(Target Repositories)]
  hermes -->|model calls| llm[LLM Providers]
  factonio -.->|design_provider: claude-design only| claude[claude CLI]
  factonio -.->|otlp_export: http / both only| otlp[OTLP Collector]
```

| External system | Role | Constraint |
| --- | --- | --- |
| Hermes Agent and Kanban | Hosts the plugin, owns profiles, sessions, the Kanban dispatcher and `kanban.db` | Factonio uses public Hermes APIs only; board reads are read-only (see storage below) |
| Code Forges (GitHub `gh`, GitLab `glab`, local `git`) | Changes, CI status, review threads, merges | Every call is an argv list through [git_cli.py](../src/factonio/foundation/git_cli.py); forge specifics live behind [ports.py](../src/factonio/foundation/ports.py) |
| Target Repositories and `.factonio/` Harness | Code under delivery; Harness hooks, probes and formal models | Harness commands run as the OS user in a throwaway copy at the exact `head_sha` |
| LLM Providers | Phase models for workers, Verification Panels and summaries | Reached only through Hermes model routing; CI never holds model credentials |
| Env Runner toolchains (optional: `mise`, `devcontainer` CLI with `docker` / `podman`) | Opt-in execution environments for deterministic Harness commands | Spawned only as explicit argv through `git_cli.run_process_captured` by [adapters/runners/](../src/factonio/adapters/runners/__init__.py); a `devcontainer.json` declaring the host-side `initializeCommand` is refused before anything spawns, and session containers are removed in `finally` |
| `claude` CLI (optional) | Interactive Claude Design for the Design Phase | Probed on `PATH` only when `design_provider: claude-design`; vendor credential stores are never read |
| OTLP collector (optional) | Receives Factonio's own pipeline traces (OTLP/HTTP `http/json`) | Contacted only when the owner sets `otlp_export: http` or `both` with a validated `otlp_endpoint`; best-effort POSTs from [runtime/otlp_sinks.py](../src/factonio/runtime/otlp_sinks.py) (2 s timeout, no redirects, auth headers only from `OTEL_EXPORTER_OTLP_*HEADERS` env) |

## Containers, processes & ownership (C4 level 2)

```mermaid
flowchart TB
  subgraph gateway["Gateway host (long-lived Hermes process)"]
    runtime["Plugin Runtime: src/factonio/__init__.py register(), hooks, agent tools"]
    api["Dashboard FastAPI router: dashboard/plugin_api.py"]
  end
  subgraph browser["Browser (Hermes Desktop)"]
    ui["Desktop UI: src/desktop/ bundled to desktop/plugin.js"]
  end
  subgraph fresh["Fresh subprocesses"]
    cli["Owner CLI: hermes factonio (commands.py)"]
    worker["Headless factonio Worker Profile (Information Barrier)"]
  end
  ui -->|/api/plugins/factonio/*| api
  runtime --> stores[(Plugin data stores)]
  api --> stores
  cli --> stores
  worker -->|factonio_* tools| stores
  runtime -->|read-only| kanban[(kanban.db)]
  api -->|read-only| kanban
  worker --> wt[(Repo checkouts and Worktrees)]
```

| Container | Process boundary | Responsibility |
| --- | --- | --- |
| Plugin Runtime ([src/factonio/__init__.py](../src/factonio/__init__.py) behind the thin root [__init__.py](../__init__.py) shim, [agent_tools.py](../src/factonio/entrypoints/agent_tools.py)) | Long-lived Gateway host | Registers hooks, agent tools, the CLI and the bundled `factonio:*` skills (`SKILL_NAMES`; the interactive `factonio:onboard` Harness setup runs only in owner chat sessions, never on the worker profile); dispatch-tick watchdog, summary drain and [Retry continuation](#first-action-of-a-retry-decision); Verify runs that outlast their `factonio_spawn_verify` call (`orchestrator/verify_runs.py`: one thread each, in-memory handles only, read by `factonio_status`); the Workstream pause gate (`orchestrator/pause.py`, installed into `store_kanban.create_workstream_task`, the single Card creation point; no hook reads pause state), its forge gates (`repos/pause_gate.py`, called first by publish, land and restack, which refuse while paused or when pause state is unknown) and the paused-worker push guard in `pre_tool_call`; the Workstream closure board gate (`pause_actions.require_archive_board`, shared by Archive, Close with Archive and manual Done; registered through `foundation/host_bindings.py` because `repos` cannot import `orchestrator`, and called by `repos/close_archive.py`, for Archive once Cards match and for `close-change --archive-workstream` once the Workstream is resolved, before the forge is contacted, since a closed Change or deleted branch cannot be rolled back; called directly by `orchestrator/workstream_done.py` before a stored key can replay, and rechecked in the write transaction): before any Card, hold, cleanup, forge or successful Trail change it compares the real path of the one `kanban.db` the operation uses throughout with the board the Trail records for the Workstream (newest pause or resume, else its origin), and refuses another board (`other_board`) or an unreadable Trail (`state_unknown`); a healthy Trail that names no board allows all three, and so does a pause on the owning board; a Change-only close has no board gate; `pre_tool_call` approval gate for publish and merge, Define handoff gate and Verify handoff gate (a Code Check / Behavior Check Verdict must be a complete report and a Retry Build must report `corrections` for its mandatory findings: `agent_tools_verify_handoff.py`, rules in `verification/findings_ledger.py` and `verification/review_correction.py`) on `kanban_complete` and Define role-drift guard on every Define Card tool call but `kanban_block`, over the Card's own worktree and its 1,800-second primary-output deadline (`orchestrator/define_guardrails.py`), and the `kanban_block` needs-input handoff check (`agent_tools_intervention.py`); the Retry limit (`orchestrator/retry_limit.py` over the pure `verification/retry_assessment.py`; when only advisories are open, `orchestrator/gate_retry.py` reads the Merge Gate of the Unit's own Change once and `repos/gate_rules.py` `repair_state` decides whether it needs a repair): a refused Build spawns one read-only `assess` Card, whose `kanban_complete` is gated on a valid outcome, and the owner's reserved `retry_limit_decision` is written only by the Desktop Inbox (the dashboard's `POST /retry-decision`, which then wakes the driving session through `orchestrator/retry_wake.py`; a wake is a courtesy, the work starts as [below](#first-action-of-a-retry-decision)), `hermes factonio retry-decision` or the always-approval-gated `factonio_record_retry_decision` (`agent_tools_retry.py`), and `factonio_spawn_amendment` spawns the Define amendment Card that decision (or an open non-code finding) calls for, whose `kanban_complete` the Define handoff gate refuses with `promise_changed` when a digest-stamped promise changed, unless the owner's reserved `promise_approval` (`retry-decision --approve-promise` or Desktop) binds to that Card; the owner's sidebar Design decision (`POST /trail/decisions`, `orchestrator/design_decision.py` over the pure `metrics/design_decision.py`) is recorded once per Workstream and Design Card and wakes the Workstream's starting session through the same seam; the import publishes every registration but loads no domain package: the `repos`, `harness`, `orchestrator`, `metrics`, `trail` and `summaries` facades resolve their names on first access ([lazy_exports.py](../src/factonio/foundation/lazy_exports.py)), callbacks import what they need when they run, and a gate that cannot import its rules refuses (`tests/test_plugin_first_use.py`; paired cold timings: `tools/bench_discovery.py`); on a non-POSIX host it registers only an explanatory CLI that exits 1 |
| Dashboard FastAPI router ([dashboard/plugin_api.py](../dashboard/plugin_api.py)) | Long-lived Gateway host | Read-mostly JSON API at `/api/plugins/factonio/`; scrubs `holdout` text and Hermes home paths from every response; `GET /cards?workstream=` kicks the bounded background Merge Gate refresher and `POST /changes/{slug}/{change_id}/refresh-gate` runs one deduplicated manual refresh; `POST /workstreams/{ws}/done` records the owner's confirmed manual Done and `POST /workstreams/{ws}/pause` / `/resume` run the owner's pause and resume (`dashboard/control_actions.py`, `409` with `blocked_by` when refused); the owner's Plan, Promise and Merge-only decisions (`dashboard/owner_gates.py`, a mounted sub-router); additive `/v2/*` read-model routes are thin shells over [projections/](../src/factonio/projections/__init__.py) (see below) |
| Desktop UI ([src/desktop/index.tsx](../src/desktop/index.tsx) -> `desktop/plugin.js`) | Browser renderer | Thin Presentation Adapter over the `GET /status` + `/v2` projections of `dashboard/plugin_api.py`: zero-build bundle on public `@hermes/plugin-sdk` surfaces; one long-poll change feed, server-served `ActionV2` mutations; never renders HTML, never mirrors domain logic |
| Owner CLI ([commands.py](../src/factonio/entrypoints/commands.py)) | Fresh subprocess per `hermes factonio ...` | Owner actions such as `init`, `add`, `start`, `status`, `trail`, `harness`, `publish-change`, `land-change`, `countersign`, `retry-decision` (the owner's Retry-limit decision), `plan review` (the owner reads the current Define result, `orchestrator/plan_review.py` over the Pure Core `verification/plan_review.py`; with `--choice` the owner approves it, holds it or returns it to Define, `orchestrator/plan_choice.py` and `orchestrator/plan_revision.py`, and every new Design and Build passes `orchestrator/plan_checkpoint.py` (a Build also `orchestrator/plan_design.py`) under the board's spawn lock and `plan_approval_lock`), `plan policy --set` (`repos/plan_policy.py`) and `done` (manual Workstream Done, both refused inside a worker) |
| Worker Profile (`factonio`) | Fresh headless subprocess per Kanban Card | Runs one Phase skill in a Worktree; the Information Barrier hides `holdout/` from Design, Build, Code Check, Formal Check and the Retry assessment, and source and diffs from Behavior Check; a worker-only prompt section ([worker_execution.py](../src/factonio/foundation/worker_execution.py)) says how to get reliable evidence and names [report_field.py](../tools/report_field.py), which reads one field of a complete JSON report from stdin; a Define Card names [define_outcomes.py](../tools/define_outcomes.py) of the installed plugin, which generates `acceptance.md` from `spec.md` by the same pure decision ([define_outputs.py](../src/factonio/verification/define_outputs.py)) the Define handoff gate and the plan review compare the pair with; its best-effort observer (public `pre_llm_call` / `post_compaction` / `post_api_request` hooks) records the run's own primary-loop model-call timings to `observations.db`; at registration it copies the installed package into memory ([agent_tools_revision.py](../src/factonio/entrypoints/agent_tools_revision.py)) and every later Factonio import of the run reads that copy, so an installation updated in place reaches only new workers; when the copy cannot be taken, further imports are refused and the gates fail closed |

### One owner for each decision

Name a decision as the question it answers, such as "may this Unit start another Build now?". Give that question one owner
within its context. Callers that ask it about the same subject, revision and facts use the same rule and get the same reasons.
Similar code is not enough to merge two rules: first check that they answer the same question.

These four questions are easy to confuse. An answer to one does not settle another:

| Question | Evidence that answers it |
| --- | --- |
| What did the reviewer conclude? | The recorded Verdict, for the head and findings it names. It stays true as history after things move on. |
| May the Unit retry now? | The rule applied to current facts: which findings are open, by ID, what was repaired and which Retries are spent. A rejection alone does not decide it. |
| What did the owner authorize? | The recorded choice, for the exact terms it names. It does not show that anything ran. |
| What happened? | The committed effect or its receipt, such as the Card, branch or landing. Permission to start is not a receipt. |

A heading can group promises for the reader. It does not make a Unit responsible for them, so look for an explicit assignment.

A decision rests on declared facts that are checked at runtime. Grammar may delimit data, and exact checks of identity, shape
and safety may reject it. Wording, headings, labels, position, punctuation, display state, guesses about old records and
model judgment never supply or change a decision. Refuse an unknown fact and name what to clarify.

[verification/definition/](../src/factonio/verification/definition/__init__.py) (Pure Core) applies this to a plan. One
`definition.json` declares each criterion's ID, kind, outcome and scope and each Unit's direct dependencies. It is accepted or
refused whole, only `decode.py` builds its records, and `spec.md`, `acceptance.md` and the contract of one Unit are views that
nothing reads back. `TestBoundary` in [tests/test_definition_format.py](../tests/test_definition_format.py) enforces the
imports and the one constructor. Cards, handoffs and plan reviews still read the Markdown pair of
[define_outputs.py](../src/factonio/verification/define_outputs.py). Only the offline author commands use the typed format, plus
the evidence layer below, which no online command, hook or spawn calls yet.

| Question about a typed plan | Pure decision | What stores and reads it |
| --- | --- | --- |
| Which run delivered it, and is it the current one? | `submission.py`: a receipt binds the exact bytes to the board, Repository, Workstream, reserved Trail row, Card, run and the version before it. It counts only when the completion of that same run names it. | [definition_submissions.py](../src/factonio/orchestrator/definition_submissions.py) |
| Which Card and run got which part of it? | `assignment.py`: a receipt binds one role's exact document to one Card, its scope, target and admission, and a second one to the run that received it. | [definition_assignments.py](../src/factonio/orchestrator/definition_assignments.py) |

A result follows the ones before it, and criterion IDs are checked along that chain. A completion is
provably no part of it when it provably named no submission, names another run's receipt or was checked against an older result than was there. It is never
credited and no older result stands in for it, but the next Define run may follow the last proven one. A receipt that is missing, damaged or of an
unclear origin may have been valid, so it blocks until it is restored. The board read returns only the Cards Factonio's worker
is assigned, so `plan_review.unread_producers` compares it with the Define spawns in the Decision Trail. While a recorded
Card is reassigned, deleted or changed, no result is current and none can follow, but history stays readable. The same holds
when the metadata of a completed run was edited or may have been, also for a run that names nothing. The board never shows
what it named before, and a missing or unreadable receipt cannot show that there was none. Such an edit always sets
the Card's result text, so the last completion is known to be unedited while the Card has none, also after Hermes drops old
events. Any other run needs its events to show that. The way out is a backup of the board and the stored files from the same
time, or a new Workstream. A draft counts only if its three files were there together.

The mode of a result is the one its Card was issued in (`plan_review.proven_mode`): the reserved Trail row states it, and for
an amendment the newest start recorded before it. Every mode stamp of the Card must agree, when it is submitted and on each
later read.

`plan_review.current_producer` still decides which Define run is current, and `plan_review` alone decides owner consent, on the
typed version. An equal digest never shows who delivered or received something. Receipts and documents are private, immutable
files, read back from the stores on every use. Older ones stay readable as history, in types that no decision accepts. The
admission is checked when a Card is created. As elsewhere, a later change of the setting does not stop work already created, but
a newer Define result does.

A delivery checks the plan, the assignment and the active run again under the board's write lock, which a completion and a new
Define Card also need, and writes its receipt there. A delivery that is refused or fails leaves no receipt that counts, and a
repeated one never removes the first. A process killed after the receipt counts but before the document reaches the caller leaves
one that shows more than happened.

Evidence can change between a check and the write that relies on it. Ask the same rule again at the write, with the facts as
they are then. An earlier answer can explain or offer an action, but it cannot authorize a write on changed facts.

If a size or layering check leaves no fitting place for a rule, raise the conflict and get it resolved. Do not split the
decision or hide it in unrelated code to pass the check.

### Owner decision trust boundary

Who may propose, authorize and execute an owner decision is one server-side rule set, not a button per channel.
[verification/decision_host.py](../src/factonio/verification/decision_host.py) (Pure Core) derives the public
`decision_support` report that `GET /status` serves for `desktop`, `dashboard`, `cli` and `mobile`. Each surface
reports `state` `supported` / `unavailable` / `unproven`, a safe `reason` and the booleans `owner_input`, `review`,
`edit_in_place` and `driver`. The report describes the installation and is never authority for one caller. Checks
Factonio enforces itself count once their host prerequisites hold: review everywhere, and owner input on the CLI and
the Dashboard's Factonio page (`/factonio?probe=<id>` in the signed-in Dashboard tab). That page reaches the API only
through the host plugin SDK's `authedFetch`, because a browser navigation to an API route carries no host sign-in. Desktop owner input and exact-session continuation depend on how the host
forwards or delivers them. They count only after the owner demonstrates them on a real configuration and the evidence
is recorded in `DEMONSTRATED`. A simulated channel never does. One exception lets the owner witness a first
Desktop choice without enabling real ones: a Desktop caller may answer a Desktop test before that demonstration. The
owner CLI opens it (`decision-host open --desktop`) from a fixed, sessionless template whose purpose is part of the
digested terms. Every other prerequisite and caller check still applies, no other surface can answer it,
and its receipt changes no support: `surface: desktop` names the audience, not a verified sender. Mobile is deferred to
[#675](https://github.com/omnim-ai/factonio/issues/675) pending upstream Hermes support: it reports `unavailable`
with every capability false, and Factonio registers no chat command and posts no chat message.

The same core decides whether one caller may record a choice. It refuses a worker, any agent, agent-terminal or
known automation marker (process-chain environment, HTTP client User-Agent, a request another page made) and a
non-interactive caller before any target is read. It then requires an explicit choice bound to the exact request,
generation, terms digest, choice, inputs and surface. A self-declared actor, flag, prompt, link, typed value or agent
approval mode grants nothing. [runtime/decision_host.py](../src/factonio/runtime/decision_host.py) gathers these facts
and runs the disposable probe end to end. `hermes factonio decision-host` and `/v2/decision-host/probes/*` are thin
adapters. The reserved `decision_host_probe`, `decision_host_reservation`, `decision_host_choice` and
`decision_host_continuation` rows
([trail/decision_host.py](../src/factonio/trail/decision_host.py)) hold at most one choice per probe. A new choice
makes one attempt to queue a fixed notice for the session key the owner named when opening the probe, through the
host's keyed `inject_message`, never to another session. A classic CLI host routes to its own REPL, so it gets no
attempt. A replay sends nothing. A Desktop test makes no notice attempt.
One click in Settings → Plugins → Factonio ([desktopTest.ts](../src/desktop/api/desktopTest.ts)) makes two writes.
`POST …/reservations` commits the test's one choice-neutral reservation. The click may then send its choice once, but
only if its own acknowledgement arrives while that view still waits. Each write checks the caller, the opening, the terms and
the expiry again inside its transaction. A reservation is never released or acknowledged twice, so an interruption
leaves the test read-only until it expires. The Trail holds that lock, not Desktop storage. An unreadable reservation is a
`503`, never an unreserved test. HTTP owner input checks the process chain
that started the server, not the gateway's own environment, which gains agent session keys as it runs turns. A
committed choice whose outcome was lost to a store failure reads `unknown` on every read, never resent. Host acceptance is
recorded as accepted, never as proof that the session acted. Scope and limits: [THREAT_MODEL.md](THREAT_MODEL.md).

The same Dashboard page and caller rules record the owner's dismissal of one rejected round and its undo.
[projections/rejection_dismissal.py](../src/factonio/projections/rejection_dismissal.py) (pure) decides, after every
retirement, whether a rejection is dismissed and which choice is open, for the `/v2` reads and for
`POST /v2/inbox/{item_id}/rejection` alike. That write re-reads the Inbox under the Trail write lock and appends one
reserved row ([trail/rejection_dismissals.py](../src/factonio/trail/rejection_dismissals.py)). The rows move the owner's
prompt only. No gate reads them.

A Workstream may deliver through an integration branch on the owner's fork. Its newest governing Trail row
([trail/integration.py](../src/factonio/trail/integration.py)) is the start entry or an owner's reserved
`integration_binding` row, and [verification/delivery_target.py](../src/factonio/verification/delivery_target.py) (pure)
decides what it means. An `integration_sighting` row binds nothing: it keeps that the fork had the branch. An
`integration_lookup` row precedes the lookup that may see it, and without an answer of the same `lookup_id` it counts as a
sighting. A reserved `publish_intent` row precedes the writes to the fork, and another one the request for the Change. The
`publish_change` row with their `attempt_id` is the outcome.
[`repos/land_fork.py`](../src/factonio/repos/land_fork.py) gates and lands a published Unit there. Its `land_change` row names the
fork, and it settles the Unit by its local branch (`landed_as`), because a Change number of the fork can equal one upstream.
Gate snapshots add the fork to their key for the same reason.
The same two modules deliver the combined release: one upstream Change from the fork's integration branch, with nothing
pushed. [`repos/bound_proof.py`](../src/factonio/repos/bound_proof.py) reads its proof. The combined local round counts only
through the `publish_change` row that opened the Change, and any later round of the Change replaces it.
[orchestrator/integration_change.py](../src/factonio/orchestrator/integration_change.py) admits both
changes, and [orchestrator/integration.py](../src/factonio/orchestrator/integration.py) gives a bound Build its local base.
[`repos/integration_mirror.py`](../src/factonio/repos/integration_mirror.py) only ever creates the local branch, under
Git's own locks. When the Trail row was not committed, it takes back what was just created for it, a quick start's seed
branch too, only while the branch's reflog still holds nothing but that one creation. It never moves an existing branch
and never writes to a remote. A binding that cannot be established blocks
Build and delivery. Every publish, landing, restack and base-only update judges the binding again under the locks a change
takes, board then registry, and holds them through its forge calls ([`repos/pause_gate.py`](../src/factonio/repos/pause_gate.py)).

Verify of such a Workstream is one of two local stages ([`repos/verify_stage.py`](../src/factonio/repos/verify_stage.py)): a Unit
branch against the local integration branch, or that branch against the default branch at the live upstream tip. Any other
pair of branches is refused. Each round and its Mechanical Verification receipt record the stage, base commit and binding
decision they proved, and a local landing counts a round only while all three are still current. Both stages keep the
Repository's rigor. Only the Unit stage owes no specialist review.

### Direct owner decisions in Desktop

Every new owner decision or approval ships with a direct Desktop `ActionV2` control through this boundary, unless the feature
documents an exception ([the product rule](PRODUCT.md#goals)). Retry-limit decisions, landing, Plan, Promise and Merge-only
decisions use it. It is separate from the decision-host protocol above, whose `decision_support` report neither enables nor
disables it: the host authenticates the plugin route, and the server refuses a worker before it reads the body.

[dashboard/owner_gates.py](../dashboard/owner_gates.py) mounts `POST /v2/plan-decision`, `/v2/promise-approval` and
`/v2/merge-only-limit`. A body is exactly the served pins, the declared inputs and `confirmed: true`. The CLI and Desktop
each prove the owner in their own way, then share one locked write per gate, recorded as actor `cli` or `human`:

| Gate | Served from | Shared write |
| --- | --- | --- |
| Plan | [plan_source.py](../src/factonio/projections/plan_source.py), [plan_pins.py](../src/factonio/verification/plan_pins.py) | `plan_choice.commit_choice`, then `plan_revision.deliver_recorded` |
| Promise | [promise_wait.py](../src/factonio/verification/promise_wait.py) | `retry_limit.record_promise_approval` |
| Merge-only | `verification/merge_only.py` `open_questions` | `orchestrator/merge_only.py` `_commit_choice` |

`POST /retry-decision` has two strict bodies. Without `terms_digest` it keeps its one `why`, which in a `quick` Workstream is
also the direction. With it, the decision is *reviewed*:
[promise_wait.py](../src/factonio/verification/promise_wait.py) `retry_terms` (pure) digests what the choice rests on:
the assessed run and Build, the delivered Change and head, the round's built-in reviews, budget, mode and `spec.md`. It also
digests every Trail row that states the Change's base (`BASE_DECISIONS`), so a recorded move retires the terms. Evidence of the round that names another target makes the terms unprovable.
Specialist rulings are not part of them: they keep their own gate and no Retry choice accepts one.
`retry_review.record_reviewed_decision` reads all of it again in the append transaction. The row keeps the owner's reason in
`why` and the direction in `evidence.instructions`, and only the latter reaches the amendment or the quick Build.
[foundation/retry_decision.py](../src/factonio/foundation/retry_decision.py) owns that stored shape (schema 2). A process that
predates it sees no valid decision and waits, so it cannot take a reason for a direction. A damaged schema-2 row authorizes
nothing. The Build and the served Unit both read the run the decision pins, never a later one.

[owner_gate_reads.py](../src/factonio/projections/owner_gate_reads.py) reads the facts in the `/v2` snapshot and
[owner_gates.py](../src/factonio/projections/owner_gates.py) (pure) turns them into actions. A served action is never a permission.

To add a decision:

1. Put its rule and its pins in `verification/`: every identity the owner reviews, in full.
2. Give it one write in `orchestrator/` that reads the pins again under the locks, and in the append transaction. A repeat returns the original.
3. Serve it: an `ActionV2` builder in `actions.py`, one waiting item in `inbox.py`, the same action on the Workstream or Unit, its count, its taxonomy entry and everything it reads in the memo key.
4. Add the literal route, its strict models, its capability and the Harness route inventory. Regenerate the TypeScript types.
5. Render it with `ActionControl` in the Inbox, Sidebar and Inspector. TypeScript decides nothing.
6. Test the mounted route: a worker with a malformed body, stale pins, a replay, a concurrent repeat, and the CLI before and after Desktop (`tests/test_v2_owner_gates.py`). Test each surface (`v2-owner-gates.test.tsx`) and look at it in a capture scene (`?scene=direct-gates`).

### Specialist reruns

[orchestrator/specialist_rerun.py](../src/factonio/orchestrator/specialist_rerun.py) admits one replacement attempt under the
board's `kanban_spawn_lock`, the lock Build, Verify, publication and landing write under. The Card and its reserved
`rerun_specialist` row live in two stores. So the Card is created held (`blocked`), the row is appended, then the Card is
released. An interruption leaves an unrecorded Card that cannot run, or a recorded attempt that blocks the review until the
request repeats. [rerun_target.py](../src/factonio/orchestrator/rerun_target.py) proves the live target.
Then the settings and registry locks are held until the row is appended, so no edit of the policy, models or Retry limit lands
in between.
[verification/specialist_rerun.py](../src/factonio/verification/specialist_rerun.py) (Pure Core) owns the request, the unchanged
inputs and the allowance. [verification/rerun_proof.py](../src/factonio/verification/rerun_proof.py) (Pure Core) says what the
recorded receipt, landing and publication rows prove. [verification/retry_charges.py](../src/factonio/verification/retry_charges.py) (Pure Core) is the one
fold of Builds and reruns into a Unit's Retries. Every reader of a Unit's budget goes through it. [retry_explanation.py](../src/factonio/metrics/retry_explanation.py)
(Pure Core) renders the decisions of that same fold for `factonio status --workstream`. Nothing reads it back as authority.

`GET /v2/workstreams/{workstream}` offers a rerun per current reviewer. The pure
[specialist_reruns.py](../src/factonio/projections/specialist_reruns.py) asks the same core rules of what
[rerun_evidence.py](../src/factonio/repos/rerun_evidence.py) read from the lent snapshots. An offer is never a permission.
`POST /specialists/rerun` ([dashboard/specialist_actions.py](../dashboard/specialist_actions.py)) passes the confirmed pins to
the one admission above, which proves them again, live.

### First action of a Retry decision

Both recorders (`retry_limit.record_retry_decision` and `retry_review.record_reviewed_decision`) commit a `retry_limit_decision`
together with one `retry_continuations` row. Its immutable pins are the evidence the owner decided on. The assessment, its Build,
the round and the round's reports must name one delivery, by the proof a reviewed decision needs (`promise_wait.retry_terms`).
After merge-only Builds, the repair Build gives the scope and the newest reviewed head is the delivery. A decision whose proof is
missing or contradicted, or whose Specification cannot be read as text, starts nothing, by hand either, and no later repair
completes it. Hermes's public `on_kanban_dispatch_tick` runs one indexed lookup, and only a due row starts the board's one drain
thread ([orchestrator/retry_continuation.py](../src/factonio/orchestrator/retry_continuation.py)), never in a worker.

[retry_pins.py](../src/factonio/orchestrator/retry_pins.py) keeps two questions apart for the drain, a request by hand, a replayed
key and a later Build, under the same locks. The rules are those of
[verification/retry_wake_notice.py](../src/factonio/verification/retry_wake_notice.py) (Pure Core).

- **What was started?** `settled_action` reads one exact first action, proven absence or a conflict. The Card commits in one board
  transaction with a comment on the assessment Card that names it. A rollback leaves neither, and a deleted Card leaves the
  comment, so only an attempt without that comment may be made again. The Trail's record of an attempt proves no commit. A Card
  whose text or recorded admission does not prove the decision, delivery, scope and obligations is a conflict.
- **May it start now?** `admit_first_action` allows the first action only after proven absence and on unchanged evidence, and a
  later Build only after the proven first action of a decision that allows several. A decision recorded before schedules existed
  keeps the manual rules. A reviewed decision outlives a later run of its assessment, for a request by hand only.

The last step of the Card's board transaction (`store_kanban.create_workstream_task`) is the action's `fence`. The Repository
registration and the settings stay locked from before that transaction until it ends, in the order spawn lock, plan lock,
settings, registry, board. The fence reads every pin again and then, last, the live delivery. A change rolls the Card back, and so
does a Trail row, setting or Specification written during that last read. What was observed is stored on the schedule row
(`admitted`) before the Card commits. Board writes wait for its one read of the forge
(`forge.inspect_forge_change_identity`), which is stopped after 10 seconds. The Build's branch is created at the reviewed commit,
also for a hosted Change. Git, the forge and the board share no transaction, so either can still move between that read and the
commit. The Card then stays on the reviewed delivery, and its first check reports the `drift`, unless a worker already ran.

A stale, unproven or conflicting outcome ends the automatic start. A first action by hand is still observed after it, without
credit. A hold counts only when every other check would have let the action start. Each changed outcome is one reserved
`retry_continuation` row on the assessment Card, and the first that meets the target counts. `hermes factonio trail --json` adds
the schedule's `current_check`. Only the check that holds the claim starts work or settles the row.

An assessment Card is decided once. `retry_decision.governing_rows` ends an unproven decision, and an unpinned (schema 1) one
whose assessment ran again, for the guards and the read model alike. No older decision or raised budget stands in for it. Both
name the way on: archive the Card, then request the Build again. An archived Build is completed work, so it stays archived: the
refusal names it and the missing evidence. The PM reconciles the delivery it already made, before a new assessment can be
eligible and the owner can decide again. Neither starts by itself.

### Merge-only builds

`factonio_spawn_merge_only_build` integrates a moved base into a published Change on its existing Unit. It is a separate tool
because Hermes and provider APIs drop or reject top-level schema alternatives, so each tool's schema states its own required fields.
[verification/merge_only.py](../src/factonio/verification/merge_only.py) (Pure Core) owns the closed request, the cap of 2 per
Change, the owner grant, the Retry exemption and the fresh-Verify rule.
[orchestrator/merge_only.py](../src/factonio/orchestrator/merge_only.py) admits one: `store_kanban.board_txn` holds the
Card in Hermes's own `kanban.db` transaction while the reserved `spawn_build` row commits to the separate Decision Trail, so a
failed append leaves no Card. The count is checked again inside the Trail's write transaction, so boards cannot race.
Past the cap, one reserved `merge_only_request` asks the owner. `hermes factonio merge-only-limit` or Desktop records the one
`merge_only_choice` through the owner boundaries above, and the admission that uses a grant names it.
Retry accounting reads Cards through `merge_only.repair_cards`, which drops only Cards the Decision Trail admitted.
[merge_freshness.py](../src/factonio/repos/merge_freshness.py) gives the Verify gate the facts to refuse a round from
before the admission. It judges the round that `round_scope` selected and never selects one itself. Verify reuse
([verify_identity.py](../src/factonio/orchestrator/verify_identity.py)) refuses such a round too.

### Storage write ownership

| Store | Location | Writer | Readers |
| --- | --- | --- | --- |
| `kanban.db` | Hermes home | Hermes Agent (Factonio only through public Kanban APIs) | Factonio, read-only `mode=ro` via [store_kanban.py](../src/factonio/foundation/store_kanban.py), or a `query_only` snapshot (`projections/watermark.py`) |
| `trail.db` (Decision Trail) | `<HERMES_HOME>/plugin-data/factonio/` | [trail/store.py](../src/factonio/trail/store.py), append-only (a parent's `land_change` may append one absorbed `land_change` per proven stacked child, linked by `parent_land_decision_id`); only the schedule and `admitted` columns of `retry_continuations` ([trail/retry_continuations.py](../src/factonio/trail/retry_continuations.py)) are updated | CLI, Dashboard, Orchestrator |
| `summaries.db` | `<HERMES_HOME>/plugin-data/factonio/` | [summaries/store.py](../src/factonio/summaries/store.py) (queue + cache) | Dashboard, Desktop UI via API |
| `observations.db` (worker model-call measurements) | `<root HERMES_HOME>/plugin-data/factonio/` (file `0600`, never through a symlink) | [metrics/worker_observation.py](../src/factonio/metrics/worker_observation.py): the observer hooks of a `factonio` Kanban worker apply turn / compaction markers in memory and hand whitelisted timing / output-token scalars to one bounded, non-blocking writer thread, which proves board generation / Card / run / admitted primary-loop attribution read-only and stores them through [metrics/observation_store.py](../src/factonio/metrics/observation_store.py) (rules in [metrics/observation.py](../src/factonio/metrics/observation.py)); per-call rows expire after 30 days, compact per-run summaries stay | `card_repos.observation_run_keys` scopes board-proven runs by explicit registered Repository evidence before `observation_store.read_run_summaries` / `read_run_calls`, read-only. Complete means no detected gap, not a census: a hard exit or shutdown timeout can lose in-flight evidence. |
| `repos.json` and `config.yaml` | Plugin data / root Hermes home | [config/config/](../src/factonio/config/config/) atomic writes | Every layer through `config` |
| `runs/` | `<HERMES_HOME>/plugin-data/factonio/runs/<workstream>/` | Orchestrator and Define/Design workers (`spec.md`, `acceptance.md`, `holdout/`, `design/`, `designs/<key>/`) | Workers within their Information Barrier |
| `runs/<workstream>/acceptance-versions/` (assigned Acceptance Contracts) | `<root HERMES_HOME>/plugin-data/factonio/runs/<workstream>/acceptance-versions/<sha256>.md` (`0700`, files `0400`, one link, never through a symlink) | [orchestrator/run_documents.py](../src/factonio/orchestrator/run_documents.py) under the board's spawn lock, before any Card of a new round with a Behavior Check: the whole eligible `acceptance.md`, else only the Goals of `spec.md`, as the pure [verification/use_cases.py](../src/factonio/verification/use_cases.py) selects. Never overwritten or repaired, and kept as long as the run's documents | The round's Behavior Check, through its Card's one contract link. Trail reads only check that the bytes are intact ([projections/assignments.py](../src/factonio/projections/assignments.py)) |
| `runs/<workstream>/amendment-records/` (amendment contracts) | `<root HERMES_HOME>/plugin-data/factonio/runs/<workstream>/amendment-records/` (`0700`, files `0400`): `<card_id>.record` commits with the amendment Card, `<submission>.record` is written for each checked handoff and holds only until a completed run's metadata names it (`define_submission`). They hold identities and digests. The bytes are in `acceptance-versions/` | [orchestrator/run_documents.py](../src/factonio/orchestrator/run_documents.py) writes them and [orchestrator/amendment_history.py](../src/factonio/orchestrator/amendment_history.py) reads them back with the board, read-only. `judge_amendment` in [define_outputs.py](../src/factonio/verification/define_outputs.py) decides what they prove |
| `pr-gates/` | `<HERMES_HOME>/plugin-data/factonio/pr-gates/` | [trail/gate_snapshots.py](../src/factonio/trail/gate_snapshots.py) atomic per-Change files, captured by every remote Merge Gate inspection and [`repos/gate_refresh.py`](../src/factonio/repos/gate_refresh.py) | `GET /cards` (`change_gates`), read-only; `GET /v2/events` `os.stat` fingerprints only |
| `publish-bases/` | `<HERMES_HOME>/plugin-data/factonio/publish-bases/` | [trail/remote_bases.py](../src/factonio/trail/remote_bases.py) atomic per-target observations of a remote base branch, written by the live Publish check and [`repos/base_refresh.py`](../src/factonio/repos/base_refresh.py) | `/v2` Workstream reads (Publish availability), read-only; `GET /v2/events` `os.stat` fingerprints only |
| `previews/` (publish preview reviews) | `<root HERMES_HOME>/plugin-data/factonio/previews/` (`0700`, files `0600`, never through a symlink) | [config/preview_store.py](../src/factonio/config/preview_store.py): one strict-JSON record per Repository, Workstream and Unit, replaced atomically under one short `flock`; every change is a transition of the pure [verification/preview.py](../src/factonio/verification/preview.py), which owns the record's schema and is passed in as its codec. It stores pins, never a command or a host path | The same store, lock-free; an unreadable record is an error, never an empty review |
| `traces/factory-traces.jsonl` (live OTLP file sink, opt-in) | `<root HERMES_HOME>/plugin-data/factonio/traces/` (`0700`, file `0600`) or the owner's `otlp_file_path` | [runtime/otlp_sinks.py](../src/factonio/runtime/otlp_sinks.py): one `flock`ed `O_APPEND` JSON line per written decision / Card run event, only when `otlp_export` is `file` or `both`; never written through a symlink | The owner's OTLP tooling |
| Repository checkouts and Worktrees | `<repos_root>/<owner>/<name>` and its Worktrees | [`repos/`](../src/factonio/repos/__init__.py) operations and Build workers | Mechanical Verification copies at `head_sha` |
| `work/` (throwaway checkouts) | `<root HERMES_HOME>/plugin-data/factonio/work/` (`0700`; system temp fallback unless it and `plugin-data/factonio/` are both owned, writable, real directories, `work/` with no group/other bits and `plugin-data/factonio/` with no group/other write bits) | [harness/work_root.py](../src/factonio/harness/work_root.py): one owner-`flock`ed `prove-*` run dir per `prove-red` run (and `mv-*` when no slot is usable), removed when it ends; dead owners' dirs swept on the next run; Mechanical Verification reuses a `flock`-held `mv-slots/<sha256(approval_key)[:16]>/slot-<n>/` (lowest free of 8), emptied before use and before its lock is released, never swept; [harness/storage.py](../src/factonio/harness/storage.py) `harness check` diagnostics only `lstat` it and clone one `.factonio-cow-probe-*` file into it, removed at once | That run's setup, hooks and read-only probes only; `harness check` `storage` |
| `work/preview/` (publish preview hosts) | `<root HERMES_HOME>/plugin-data/factonio/work/preview/` (`0700`, no temp fallback; never swept by `work_root` nor listed by `cache prune`) | [`repos/preview_space.py`](../src/factonio/repos/preview_space.py): one `<preview_id>/` per attempt (self-contained checkout `wt/`, `data/`, `result.json`), port reservations and one `flock`ed lock per run. [`repos/preview_host.py`](../src/factonio/repos/preview_host.py) stores a transition and spawns a detached process ([`entrypoints/commands_preview_job.py`](../src/factonio/entrypoints/commands_preview_job.py)) that runs [`repos/preview_run.py`](../src/factonio/repos/preview_run.py): checkout, setup and start, or cleanup. A free run lock is the only proof that a run died. Removed after a successful cleanup or Clear | Its own runs; the preview readers in [`repos/preview_files.py`](../src/factonio/repos/preview_files.py) |
| `host-locks/` | `<root HERMES_HOME>/plugin-data/factonio/host-locks/` (`0700`, files `0600`, never through a symlink) | [harness/runtime_parts/host_lock.py](../src/factonio/harness/runtime_parts/host_lock.py): `hooks.lock` (`flock` exclusive for an `exclusive` hook, else shared) behind the `hooks.turnstile`, held around scheduled hooks; never swept | Scheduled runs on the host. The owner can exclude non-exclusive Repositories via [host policy](configuration.md#exclusive-hooks). |
| `resources.json` (host resource policy) | `<root HERMES_HOME>/plugin-data/factonio/resources.json` (one link, no group/other write bits, never through a symlink) | The host owner: `{"<pool>": <slots>}`. `PUT /v2/resources` replaces the whole list (`replace_policy` in [harness/runtime_parts/resource_slots.py](../src/factonio/harness/runtime_parts/resource_slots.py) over the pure [harness/resource_policy.py](../src/factonio/harness/resource_policy.py)): refused in any worker origin, previewed first, then saved by an atomic `0600` replace under the `resource-queue/` lock, and never lowering or removing a pool with live requests. When editing the file by hand, let running jobs finish before lowering a capacity or removing a pool. Until then requests to that pool are refused. | [harness/runtime_parts/resource_slots.py](../src/factonio/harness/runtime_parts/resource_slots.py), re-read under the queue lock at every enqueue and admission; `GET /v2/resources` |
| `resource-queue/` | `<root HERMES_HOME>/plugin-data/factonio/resource-queue/` (`0700`, files `0600`, never through a symlink) | [harness/runtime_parts/resource_slots.py](../src/factonio/harness/runtime_parts/resource_slots.py) over the pure [harness/resource_queue.py](../src/factonio/harness/resource_queue.py): one `<pool>.<seq>` ticket per live request, `flock`ed by its owner; changes are serialized by an `flock` on the directory; unlocked tickets are removed by the next change to that pool. Never delete it while jobs run. A managed command ([managed_job.py](../src/factonio/harness/runtime_parts/managed_job.py), Linux only, refused elsewhere) runs under [job_guardian.py](../src/factonio/harness/runtime_parts/job_guardian.py): two nested child subreapers that keep the ticket locked until the kernel reports no process of the job left, even after the worker dies. Processes an outside service starts for the job (`systemd-run`, a container daemon) are not tracked, and killing both supervisors at once frees the slots early. | Every process on the host sharing the root; `hermes factonio resources` and `GET /v2/resources` (read-only). [hook_slots.py](../src/factonio/harness/runtime_parts/hook_slots.py) requests them for every hook that declares `resource`, before the host lock. |
| `caches/<id>/` (persistent Repository caches) | `<root HERMES_HOME>/plugin-data/factonio/caches/<sha256(approval_key)[:16]>/` (`{cache_dir}`; `harness check` `storage` compares its filesystem with the checkout's and `work/`'s and may clone one probe file from it) | [harness/runtime.py](../src/factonio/harness/runtime.py): `cache_root_scope` holds a shared `flock` on `.inuse.lock` while setup, hooks and read-only probes use the `cache_env` tool caches and `slot-<n>.lock` slots; [`repos/cache_gc.py`](../src/factonio/repos/cache_gc.py): read-only `cache status` and owner-only `cache prune` (exclusive non-blocking locks, busy entries kept, rename to `caches/.trash-*` / `work/.trash-*`, symlink-safe removal; refuses a symlinked or foreign `caches/` / `work/`) | Runs of the same approval key; `cache status` |
| `caches/<id>/deps/` (dependency snapshots) | `{cache_dir}/deps/` (`0700`) | [harness/dep_snapshot.py](../src/factonio/harness/dep_snapshot.py): lockfile-keyed copy-on-write snapshots sealed by setup (`<key>/` `0500` with `meta.json` + `tree/`, `<key>.lock`/`.store.lock` `flock`s, `<key>.used` LRU stamp); keys, entry and eviction policy are pure in [harness/dep_policy.py](../src/factonio/harness/dep_policy.py); `cache prune --deps` evicts unlocked entries | Setup of the same approved Repository only, through clones; `cache status` |

Inside the plugin process only SQLite opens `kanban.db`, `trail.db` and their sidecars. Closing any other descriptor of those files drops SQLite's POSIX record locks. So `store_kanban.store_health` inspects them by `lstat` / `access` and probes only through SQLite.

## Enforced layering & placement rules

### Python layers

A module imports only from its own layer or a layer below. Cycles (including lazy imports) fail the build.
`MODULE_LAYERS` in [tests/test_architecture_invariants.py](../tests/test_architecture_invariants.py) assigns every
production component, and an unmapped component fails closed.

| Layer | Holds | Placement rule |
| --- | --- | --- |
| Foundation | Vocabularies, validators, subprocess and Kanban seams, ports and registries | Stdlib-first, no upward imports, zero policy duplication |
| Config & Storage | Settings, `trail.db` and `summaries.db` stores | Owns persistence; fails closed on corrupt or unreadable stores |
| Pure Core | Verification, Formal Check, Harness, Arena, metrics | Decisions and state transitions; I/O imports only under the shrink-only `PURE_CORE_RATCHET` |
| Domain Operations | Repositories, Orchestrator, issues, watchdog, summary hooks, `/v2` read-model projections | Compose core decisions with forge and storage effects (`projections/` composes them read-only) |
| Adapters | CLI, agent tools, Dashboard router, forge adapters, Env Runners, Report Parsers, Formal Backends, Stack Packs, root `__init__` | Gather inputs, call the core, render; no shadow policy |

[agent_tools_sdk.py](../src/factonio/entrypoints/agent_tools_sdk.py) declares `factonio_status`, alone and beside
`factonio_evaluate_panel` and `factonio_evaluate_arena`, through the public Hermes Python SDK. They reuse the native
handlers and evaluators but can only read: no recording, no judge, no Arena notification.
[agent_tools_sdk_observers.py](../src/factonio/entrypoints/agent_tools_sdk_observers.py) adds passive turn, compaction and
completed-request hooks that feed corroborated events to the native observation rules, and informational reasoning
discovery. Only the offline suites `tests/sdk_*.py` and the opt-in `tests/check_sdk_host.py`, in disposable homes, load these two
modules. Native `register(ctx)` stays the one live registration. [hermes-dependencies.md](hermes-dependencies.md) accounts for every native dependency that remains.

Forge adapters ([adapters/](../src/factonio/adapters/__init__.py)) are registered explicitly in code, before the
first access to any adapter registry (`registries.defer_adapters`).
They are reached only through `registries.FORGE_REGISTRY` and the `ports.ForgeAdapter` protocol, never imported by
core modules. The built-in Env Runners ([adapters/runners/](../src/factonio/adapters/runners/__init__.py): `host`,
`mise`, `devcontainer`) are registered the same way into `registries.ENV_RUNNER_REGISTRY`, behind the
`ports.EnvRunner` / `ports.EnvSession` protocols. A [Harness](https://factonio.omnim.ai/docs/reference/glossary/#term-harness)
`runtime` object becomes an immutable `ports.EnvRunnerConfig` only through `registries.validate_runtime_config`.
Every runner spawns its commands through `git_cli.run_process_captured`, never `subprocess` directly. The runner is
opt-in per Repository (`host` by default) and only ever runs deterministic Harness commands. Git probes,
gate-loosening, owner approval, hidden scenario isolation and LLM worker sessions stay on the host. A
`devcontainer.json` declaring `initializeCommand` is refused before anything spawns.
`src/factonio/orchestrator/contracts.py` (`contract_runtime_lines`) renders the matching wrapper instructions into
Build and [Behavior Check](https://factonio.omnim.ai/docs/reference/glossary/#term-behavior-check) Cards for
non-`host` runners only.

Report Parsers ([adapters/reports/](../src/factonio/adapters/reports/__init__.py)) and Formal Backends
([adapters/formal/](../src/factonio/adapters/formal/__init__.py)) are registered the same way into
`registries.REPORT_PARSER_REGISTRY` and `registries.FORMAL_BACKEND_REGISTRY`, behind the `ports.ReportParser` and
`ports.FormalBackend` protocols. The built-in parsers are `sarif`, `mutation_v2`, `code_health`, `junit`, `lcov`,
`coverage_py`, `flag_audit`, `otel_traces`, `cobertura`, `jacoco` and `journey_perf`. `journey_perf` reads raw
per-sample journey latency evidence and gates it against the hook's owner-declared `report.journeys` contracts. Those
are immutable `journey_contract.JourneyContract` values in a dependency-free Foundation leaf that `ports.ReportConfig`
holds. A parser is pure and zero-I/O: bytes in, an immutable `ports.ReportSummary` out, and `ports.ReportParseError`
on any malformed, oversized or non-finite input. For the coverage parsers, the summary's read-only `line_coverage`
maps each file to its `ports.FileLineCoverage` covered / missed line sets. For `otel_traces`, its read-only
`attribute_presence` counts the spans carrying each attribute key. Its `event_presence` maps each span event name to
its `ports.EventPresence` (occurrences, own-attribute counts). A hook `report` object becomes an immutable
`ports.ReportConfig`, with every published threshold default filled in, only through
`registries.validate_report_config`. A backend stages its files in a throwaway temp dir and spawns argv lists only
through `git_cli.run_process_captured`. A formal trace config becomes a `ports.FormalBackendConfig` only through
`registries.validate_formal_config`, which defaults its `backend` key to `quint`. `adapters/formal` is the only
adapter package allowed one non-Foundation import, `verification.formal`, on an explicit allowlist in the
architecture test.

Report parsing is opt-in per hook and host-only. The
[Pure Core](https://factonio.omnim.ai/docs/reference/glossary/#term-pure-core) `src/factonio/harness/reports.py`
evaluates thresholds (`evaluate_report`), canonical gate loosening (`report_loosening`) and changed-line coverage
(`report_rel_path`, `hunk_added_lines`, `apply_changed_line_coverage`). Its thin shell reads the report confined to
the Repository root without following symlinks, at most the parser's 16 MiB cap, and never inside a runner session.
Only for a bounded `min_changed_line_coverage` does it diff the checkout against the PR base, with read-only `git`
(`changed_lines`). Owner approval digests every hook `report`. A `junit` report's owner-approved
`ports.QuarantinedTest` entries (`quarantined_tests`) are judged on one host UTC day per run (`run_harness_hooks`).
The Pure Core picks the active ids (`active_quarantined_tests`), which reach the hook as
`FACTONIO_QUARANTINED_TESTS`. It fails expired or over-90-day entries and flags new or extended quarantines as
loosening. The exit code stays authoritative. The `quint` backend is the default. `tlc` is opt-in and runs `java`
with `$FACTONIO_TLA2TOOLS_JAR`, rejecting a replay whose distinct-states count is below its record count.

Landing never asks a remote forge to delete the source branch, because that can close the open Changes based on it.
The pure [child_protection.py](../src/factonio/repos/child_protection.py) decides which open children may move
to the branch their parent merged into, and builds the `child_protection` report shared by the land result and its
`land_change` row. Its thin shell [land_children.py](../src/factonio/repos/land_children.py) lists the children
through the Forge Adapter. Changes based on a long-lived branch (default or protected on the forge) never move. After a confirmed GitHub merge with `delete_branch` it retargets each eligible one and reads
it back. GitLab children are reported, not moved. A `local` landing releases only its own local branch.

The declarative [Stack Packs](https://factonio.omnim.ai/docs/reference/glossary/#term-stack-pack)
([adapters/stacks/](../src/factonio/adapters/stacks/__init__.py)) are the checked-in `*.yaml` files named in its
`BUILTIN_STACK_PACK_FILES` tuple, never a directory glob. They are decoded by a safe YAML loader or its strict stdlib
fallback, validated by `registries.validate_stack_pack` and registered once into `registries.STACK_PACK_REGISTRY` as
immutable `ports.StackPack` records. Each pack's `toolkit` is a tuple of `ports.StackToolkitEntry`: a capability
`tool` matching `validators.TOOLKIT_TOOL_RE`, a non-reserved hook `kind` and an optional starter `hook`.
`validate_stack_pack` checks the toolkit for repeated hooks and (tool, kind) pairs.
[harness/profiles.py](../src/factonio/harness/profiles.py) derives stack profiles, fallback hooks, mutation
templates, `cache_env`, `slotted_cache_env`, `regenerable_dirs` and the schema-v4 manifest `toolkit` from that
registry with zero I/O. It reaches Foundation through `registries` alone, so it stays at one efferent component under
the Stable Dependencies check. Each pack declares which of its own `cache_env` names are `slotted_cache_env`, and
`validate_stack_pack` enforces the subset. `harness/runtime.py` gives setup and every hook the lowest free `flock`ed
`slot-<n>` (of `CACHE_SLOTS`) for exactly the effective slotted names: the matched packs' union minus manifest
`null` opt-outs. When every slot is busy or unlockable, it falls back to an unlocked throwaway scratch directory, so
no pack-specific key is hard-coded there.

### `/v2` read-model seam

[projections/](../src/factonio/projections/__init__.py) (Domain Operations) is the server side of the thin-client
contract: every label, state, eligibility and change notification a `/v2` client renders is computed there once.

- `taxonomy.py` and `actions.py` are pure. They hold the canonical decision registry (legacy codes are aliases of one
  canonical entry, plus the recordable `phases[]`) and the `ActionV2` builders. A builder's endpoint, pins and inputs
  post unchanged to an existing mutation route, and `accepts_idempotency_key` marks the endpoints that replay an
  `idempotency_key`.
- `watermark.py` reads `kanban.db` / `trail.db` `mode=ro` plus `os.stat` fingerprints of `pr-gates/` with `publish-bases/`, `repos.json`,
  `harness_approvals.json` and the root `config.yaml`. The long scope read of `workstreams.load_scope` and the
  target read of `intervention_reads.load_recheck` hold one `query_only` WAL snapshot per store instead (`pin_kanban`,
  `pin_trail`), so commits neither tear them nor wait for them.
  SQLite removes its sidecars when it closes, which the last of this process's overlapping reads does
  (`foundation/shared_reads.py`). A read-only connection of another process that joined that WAL and closes last leaves
  them until the store's next quiet writer or scope read closes.
  The watermark binds each database's lineage (file identity plus the row at the cursor's maximum), so a same-path
  recreation resets. Its opaque base64url cursor is the stateless, restart-safe
  key of `events.py` (`GET /v2/events`, ETag / `304` / long-poll) and of the bounded in-process `memo.py`.
- `store.py` (thin shell) and `store_codec.py` (pure) persist memoized Workstream views, the open audit rows and the
  `GET /status` shares as strict-JSON files outside the Hermes home (`docs/configuration.md`, Local storage). The first
  read of a home in a process seeds `memo.py` with each entry valid for this exact source, Python, store files and home.
  Each enters under its stored version, so the normal read hits or misses as if the writer had stayed alive and the
  store adds no freshness rule. Nothing is loaded at import, and `memo.clear()` never reloads.
- `ledger.py` serves `GET /v2/trail`: a pure opaque `(ts, id)` keyset cursor, presets, taxonomy-driven search and
  facets over one `trail.db` read snapshot (count, facets and page agree). `POST /v2/trail/decisions` records the
  kind in `evidence.decision_kind`. `trail/audit.py` treats a matching `note` / `correction` row as non-enacting.
- `assignments.py` adds the `state` of `evidence.behavior_assignment` to each `spawn_verify` row that the CLI Trail,
  `GET /trail*` and `GET /v2/trail` return. The pure `verification/use_cases.py` judges the stored receipt, and
  `foundation/run_files.py` checks each distinct version once per read. It changes no stored row, filter or count.
- `insights.py` (`GET /v2/insights`) dates loaded cards into facts with the `metrics.kpi` rules, buckets them per UTC
  day (hourly for `24h`) and folds every KPI tile from that one bucket list. Its loader reads the stores once per
  watermark (memoized). Opt-in `performance=1` adds `performance.py` (pure) series over the same buckets: finished
  worker runs from `task_runs` with their scoped `observations.db` summaries (read per request) and successful
  Mechanical Verification receipts from `trail.db`. The quality inputs share their one transaction per store, retried
  boundedly while the watermark moves. No other read model opens `observations.db`.
  `GET /v2/insights/detail` re-derives that selection from the same paired read at the snapshot's time cut (`409`
  when it changed, `503` while the stores keep moving) and pages one point's contributors and breakdowns. Only one
  selected run's call rows are read.
- `workstreams.py` (`GET /v2/workstreams`, `GET /v2/workstreams/{workstream}`) folds the `metrics.workstream_summary`
  unit facts into the 5-state status, titles, vendors, integer timers and unit `actions[]`. `done` comes only from
  `metrics.workstream_closure`. An all-merged Workstream it does not close is `waiting` with `status_reason`
  `between_units` ("Between units"). The list summary is a
  slice of the memoized detail (keyed by each
  [Workstream](https://factonio.omnim.ai/docs/reference/glossary/#term-workstream)'s watermark version), so list and
  detail always agree.
- `work.py` (`GET /v2/work/active`) groups every Workstream of that read, once, for the Work tab: needs you, in progress,
  finished but not Done, idle for 14 days, maintenance. It joins the global inbox items by Workstream, and a pending item
  wins over every other fact. `work_facts.py` keeps the typed evidence (live Cards, confirmed Change states, how the plan
  was read) beside the memoized detail. It also decides `latest_activity_ms` for both reads: the newest Card, run, block,
  receipt, landing or decision time that read holds. Quiet work folds as idle only when nothing undated can be newer.
  Anything unread stays in progress with the doubt named. A plan that
  only does not match the started Units is named too, but quiet work still folds as idle. `dashboard/work.py` mounts the
  route and reads pause states and the clock per request. The list and the detail serve `finished` by the same rule
  (`work_facts.is_finished`) from their own read, so no label rests on another read. `work.work_view` adds the optional
  `work_view` to the detail from the facts, inbox items and pause state of the row. It lists open Units, planned entries
  and settled Units by served key, with the inbox items of each. An item of no served Unit stays with the Workstream.
- `work_all.py` (`GET /v2/work/all`) filters, searches and pages the entries of the same index, with the row `work.py` serves
  in Active, so a Workstream reads the same in both. The search reads only what a response serves. It matches before it
  pages, weeks start on Monday in the reader's time zone, and counts cover the whole result. A cursor holds a digest of its
  filters and one of the matching rows, so a page never follows other filters (`422`) or changed rows (`409`).
- `work_done.py` (`GET /v2/work/done-review`, `POST /v2/work/done`) is the owner's review of the whole finished group. Each
  entry's `pin` digests its row and its Workstream's own evidence, so a peer's change or closure leaves it as it is. The
  served `review` is a keyed digest of the exact entries, the Repository filter and the stores, and `409` answers any
  other. [workstream_done.py](../src/factonio/orchestrator/workstream_done.py) then marks each entry Done in a write
  transaction of its own. There the entry is read again and compared with its pin, after
  `manual_done_decision` allowed the closure. `dashboard/work_done.py` refuses a worker before the body is read.
- `ci_freshness.py` (pure) serves each Unit's optional `ci_freshness` (`state`, `last_ok_ms`, `refresh_at_ms`) on
  both reads. Clock-free facts (stored Merge Gate snapshot, automatic refresh target, lifecycle) are memoized with the
  view. The router applies the clock per request, outside every memo, so a warm view still expires at its deadline.
  Age and eligibility come from `trail.gate_snapshot_ttl_s`, the refresher's own policy. It is display only, never a
  gate verdict, landing or refresh.
- `sidebar.py` (pure) serves each Unit's optional `sidebar`, one object on both reads: its current round's stages and
  reviewers, the round strip, the pull request status and the lines changed. The newest Build governs from the moment
  it is recorded, and an amendment waits for the Build stamped with its decision. A newer Mechanical Verification
  replaces Checks only. AI and reviewer results stay until newer ones, a new Build or an amendment replace them,
  whether the pull request is open, merged or closed. A past round shows only that it happened. The last round of a merged Unit
  keeps its result when no specialist review applied or the landing recorded a usable one, else it is `unknown`. A retry
  that names no pull request keeps its own entry, with the required reviewers of its Unit's pull request. The full
  review stays there. The lines changed are measured between the exact commits the forge names when the Merge Gate or a
  local branch's Mechanical Verification is read (`repos/change_diff.py`) and stored beside it, never during a
  Dashboard read. It is display only.
- A retry that keeps its commit can start its Verify on the receipt an earlier Build passed with. The opened Unit and its
  `sidebar` both read it from `evidence.attribute`, by the receipt id that round's own `spawn_verify` row names
  (`trail/reserved_rows.py` `round_links_on`), within one Workstream, Unit, Repository, target and commit. It only fills a
  missing receipt with one that holds nothing, so it never adds, drops or replaces a hold on landing.
- `stack_parent.py` explains a Queued Unit whose passed Build is stacked on an unlanded PR or MR of its own
  Workstream (`queue_reason` `stack_parent`). The view memoizes clock-free candidates. The router decides per request
  which still hold, by the stored Merge Gate snapshot's own deadline and one Decision Trail read of recorded landings.
  Unclear evidence keeps the ordinary reason. It is display only.
- `workstream_pause.py` serves `paused` on both reads, `null` when the pause state cannot be established. It is read
  per request, outside every memo. The list reads only its page's rows, in one batch (`orchestrator.listed_paused`).
  After owner status's store checks, one chunked Trail query and one hold Card query feed
  `verification.pause.settled_state`. The Card creation gate and the owner's pause and resume read the same rule. The
  detail reads the same batch for its row. Only when paused does it read owner status's `pause_fields`, for its
  host-path-redacted `pause` summary. A Trail that cannot be read leaves both reads `200` with `paused: null`. A paused
  Workstream shows `Paused` in the status label slot.
- `inbox.py` (`GET /v2/inbox`, `GET /status` `attention`) turns those same memoized Workstream views, the `repos.py`
  harness snapshot and the `trail --audit` flagged rows into attention items. A Workstream's `needs_you_count` is its
  needs-you item count and `/status.attention` is the global inbox `summary`.
- `interventions.py` (pure) gives every inbox item its `intervention`. It binds an `intervention_request` or
  `role_drift` Trail row to a needs-input Card's newest block event only when both carry the same run id, so a request
  from an earlier run never resurfaces. Each `intervention` carries a `request_key` (an opaque digest, the same for every
  read of one request), and its draft-only `responses[]` mark the one draft naming the Card `generic`.
  `intervention_reads.py` loads those facts with three card-id-indexed queries
  per read, whatever the number of Cards, and replaces every reported checkout path with its registered slug.
  The producer side is `entrypoints/agent_tools_intervention.py`: the worker tool `factonio_request_intervention`
  appends a validated, run-bound `intervention_request` row, and the `pre_tool_call` handoff check refuses a
  `needs_input` `kanban_block` without one (at most twice per process). Both decide in `interventions.py`.
  Only `GET /v2/inbox/{item_id}` calls `intervention_reads.load_detail`. It reads one Card's events, comments, runs
  and Trail rows with a fixed number of card-id-indexed queries, inside one snapshot per store. The read is redone
  unless the watermark is unchanged since the inbox item was read. `interventions.detail` serves the whole worker
  message through `served.served_lines`, the line policy the investigation report viewer also uses.
  Only `POST /v2/inbox/{item_id}/recheck` re-checks a guard-reported blocker (`dashboard/control_actions.py`). Each
  reported checkout must literally be the registered root the item names or a worktree its git lists, with no
  symlink in any component (`intervention_reads.repo_of`). Before any git process starts,
  `git_storage.prove_storage` proves the root's `.git` self-contained by allowlist: every entry a real directory or
  regular file, no outward pointer, within an entry budget. `git_cli.inert_status_paths` then reads it pinned to that
  storage with checkout-configured code, locks and lazy fetches off. A gitlink in the index or `HEAD` makes it `unavailable`. One `blocker_recheck` Trail row records the verdict (`interventions.recheck_verdict`), and the throttle
  check shares its write transaction. The list brief projects the newest row into `condition.check`.
- `guarded_resume.py` (pure) decides whether a saved answer still addresses the exact worker wait it was given for.
  `orchestrator/guarded_resume.py` releases that wait at most once through Hermes's `unblock_task`, on a single-use
  connection whose TEMP trigger vetoes any update the decision does not prove inside the same transaction. It supports
  only the complete Hermes source sets and the board schema it pins. Only `orchestrator/worker_answer.py` calls it.
- `worker_answers.py` (pure) decides whether the owner can answer a worker's question from its inbox item, serves one
  action per option (or, once an answer is saved, only its resume) and words every refusal. `POST
  /v2/inbox/{item_id}/answer` (`dashboard/worker_answer.py`, mounted by `dashboard/plugin_api.py`) refuses a worker
  before it reads anything. `orchestrator/worker_answer.py` holds the board's spawn lock, so no pause slips past the
  release. It writes the comment and its reserved `worker_answer` Trail row inside one Hermes board transaction. The
  Trail commits first, and a row counts only while the exact comment it names is on the Card. Without it, `GET
  /v2/trail` serves the row as an unconfirmed attempt. The row stores the wait that `guarded_resume` releases, so a
  retry never rebuilds it. A lost outcome is read back, never sent again. A refused release is read again too: the Card
  is reported as not resumed only while that question still waits. In the Desktop every Inbox read goes through
  `api/workerAnswer.ts:readInbox`, so the newest read, not the list drawn last, says what an answered Card shows.
- `specialists.py` serves a Unit's `specialist_review`, the `specialist_rejection` inbox item and the Repository
  policy view. It never decides a review. Its shell calls `repos/specialist_gate.specialist_reviews`, the reader the
  publication and landing gates use, over the Workstream read's lent `trail.db` / `kanban.db` snapshots. One batch
  covers every projected Workstream, so each Repository's history is read and indexed once. A failed Card read
  is repeated per Workstream, so it blocks only the Workstreams whose rounds need the unreadable Card. It reads
  only for a Unit whose Repository stores a policy or whose exact target any Workstream recorded a roster for (one
  roster index per `trail.db` revision). Its pure core adds served labels,
  tones and the pinned `countersign_specialists` / `revoke_countersign` actions. `GET /status` advertises
  `specialist_reviewers`. Which attempt of a reviewer counts is folded once, in the pure
  `verification/rounds.py`. `repos/specialist_gate.py` applies it to every roster it reads.
- `/v2` routes in `dashboard/plugin_api.py` parse the raw query (errors are `{"detail": {"code", "message"}}`, never
  FastAPI's list-shaped 422), validate through `dashboard/schemas.py` (the source of `api.generated.ts`, with its by-path Insights part
  `schemas_insights.py`) and scrub.
- `repos.py` serves `GET /v2/repos*` and `GET /v2/policy`. It computes pure Repository > global > default inheritance
  with an explicit `source` per setting, and approval policies fail closed to `ask`. It derives harness trust from
  direct `.factonio/` and approval store reads, and builds a Doctor summary that spawns nothing. A corrupt
  `config.yaml` / `repos.json` is a `503`. Its `telemetry` block is `metrics.otlp.telemetry_view` plus an env
  auth-header count (never a path, invalid endpoint or header name / value). It creates no `traces/` file and opens no
  socket.
- `GET /v2/resources` and `PUT /v2/resources` ([dashboard/resources.py](../dashboard/resources.py)) are not projections:
  the harness queue core and shell decide both. The read is one uncached snapshot under the queue's shared lock and
  works while the registry is corrupt. The write is host configuration, not a workflow decision, so it logs no Trail
  row. It refuses a worker origin (`403`) before the query, body or pools are read. Both steps need readable root
  settings and registry. A preview's proof is signed with a key held only in the Dashboard process, so a restart or a
  later save means reviewing again.
- `POST /v2/refresh` (capability `v2_refresh`) is the one `/v2` kick. It runs the summary drainer and, for a
  `workstream`, the TTL-throttled Merge Gate refresher over the memoized view's `gate_targets` (v1
  `GET /cards?workstream=` semantics). It returns `202` without waiting on the forge.
- `/v2` GETs never write, spawn or start a background refresh / drain: `TestV2ReadModelsHaveNoSideEffects` in
  [tests/test_architecture_invariants.py](../tests/test_architecture_invariants.py) enforces it on the AST.

### Desktop layers

```text
index.tsx -> views/ -> components/ -> api/ -> pure/ | styles/ | types/
```

- `src/desktop/` is a Thin Presentation Adapter over [dashboard/plugin_api.py](../dashboard/plugin_api.py) projections.
  It reads only `GET /status` and the `/v2/*` routes (plus, at most, the `GET /workstreams/{ws}/report` document). No
  v1 read route (`/cards`, `/trail`, `/metrics`, `/models`, `/repos`, `/doctor`, the `/workstreams` list) is requested,
  as [src/desktop/test/v2-cutover.test.ts](../src/desktop/test/v2-cutover.test.ts) enforces.
- `api/v2.ts` is the typed `/v2` client (shapes from the generated `types/api.generated.ts`), with capability gating
  from `GET /status.capabilities`. `api/live.ts` runs one long-poll change feed per plugin instance
  (`GET /v2/events?since=…&wait=20`). The feed invalidates only the query families its events name and backs off on
  errors. `api/actions.ts` executes a server-served `ActionV2` (`endpoint`, `pins`, `inputs`, confirmation, idempotency key).
  The only other writes are explicit owner controls: `POST /v2/trail/decisions`, `PATCH /repos/{slug}`,
  `POST /repos/{slug}/harness/audit`, `POST /workstreams/{ws}/archive`, `POST /workstreams/{ws}/done` (Mark Done,
  offered only while the served status is not `done` and `GET /status` advertises `workstream_done`, eligibility
  decided by the server) and `POST /v2/refresh`. `api/ciRefresh.ts` is the one visible-only CI refresh seam. An
  expanded rail Unit and an open Inspector share one schedule per plugin context and Workstream. It wakes at the
  served `refresh_at_ms`, posts the Workstream-scoped refresh under the 60 s throttle of `api/v2.ts` and re-reads
  while evidence stays due. Deadlines only schedule: a rejected request qualifies the observations it was about (by
  Unit, Change, revision and observation) until a newer one replaces them, and a 202 is never an observation. A hidden
  document, the last subscriber leaving or disposal stops it. It also picks the one
  pane that announces a Change's CI evidence. `api/locks.ts` keeps one context-wide single-flight lock and the last
  server refusal per target and mutation kind, so a row remounted by the refetch a `409` triggers keeps both.
- The rail's open/closed choices are one `ctx.storage` store by identity (`rail.disclosure`, `api/host.ts`
  `useDisclosure`). Active Workstreams start open. Units, stages and `Done` start closed. No served status opens,
  closes or forgets one.
- Pending questions are the `needs_you` items of the scoped `/v2/inbox`, each shown once: `pure/cards.ts` places it
  under its Unit, stage or Workstream, else in a labelled Workstream, Repository or unlinked group.
  `views/rail/usePending.ts` keeps the one open review and what `Next` visited per scope, in memory. Only a press or a
  reveal opens, focuses or scrolls. Asks recorded by the shared action executor leave the count and `Next`.
- `views/work/` is the Work tab: Active (`ActiveList.tsx`) renders the served groups and only takes out decisions recorded
  here. All is the Workstream list. `panes.ts` owns where focus and scroll go between list and detail, and
  from a Unit back to its Workstream. While Work is on screen, `api/carried.ts` keeps a page form that goes out of view.
- `views/` holds one directory per surface (`page/` shell, `work/`, `inbox/`, `workstreams/`, `ledger/`, `insights/`,
  `repos/`, `rail/`, `ambient/` Beacon, `directives/` `::your-turn`, `settings/`). Each renders loading, error, empty
  and content states from server-projected status, labels, tones and actions.
- `views/inbox/InterventionCard.tsx` is the one card of an inbox item in the Work tab, the Inspector and the
  sidebar. It renders the served `intervention` and `actions[]` and reads `GET /v2/inbox/{item_id}` only while the card
  is shown, keeping that detail only while its `request_key` matches the listed item's. A draft button places the
  served `draft` in the chat composer (else the clipboard) and sends nothing.
- `pure/` holds Pure Presentation Helpers only (durations, relative time, plurals, sparkline geometry, route query
  params), never mirrored domain logic. [.factonio/frontend_mirror_baseline.json](../.factonio/frontend_mirror_baseline.json)
  pins zero mirror violations and its exact production LOC, so it can only shrink.
- Strictly downward and acyclic, enforced by [.dependency-cruiser.cjs](../.dependency-cruiser.cjs) (`bun run desktop:arch`).
- `pure/` is I/O-, React-, DOM- and SDK-free. Host externals (`react`, `@hermes/plugin-sdk`) enter as runtime values
  only through `api/`, which [tools/desktop/desktop-sdk-imports.ts](../tools/desktop/desktop-sdk-imports.ts) enforces
  on the AST.
- `desktop/plugin.js` is generated: edit `src/desktop/` and run `bun run build:desktop`.

### Single-source seams

| Seam | Owns | Never |
| --- | --- | --- |
| [platform_support.py](../src/factonio/foundation/platform_support.py) | Supported-OS policy and the unsupported-platform message (`posix_support_error`) | Restate the supported-OS policy or message elsewhere |
| [vocabulary.py](../src/factonio/foundation/vocabulary.py) | Canonical Phase, policy, Verdict and Workstream vocabularies and barrier text helpers | Redefine a vocabulary elsewhere |
| [hook_accounting.py](../src/factonio/foundation/hook_accounting.py) | Required hook totals, Formal outcome and public hook labels, shared by the runner, the receipt and every read (`tally_hooks`, `formal_outcome`, `hook_label`) | Count hooks by their public name |
| [validators.py](../src/factonio/foundation/validators.py) | Boundary validation and identifier normalization (`FULL_SHA_RE`, `cache_env`, `regenerable_dirs`, runner paths, `mise` tool specs and `TOOLKIT_TOOL_RE` toolkit tool ids) | Coerce invalid input in an adapter |
| [git_cli.py](../src/factonio/foundation/git_cli.py) | Every `git` / `gh` / `glab` subprocess call, the captured target-command runner (`run_process_captured`: process-group timeouts, raw-byte output digests) and Git location env scrubbing (`clean_git_env`) | Shell strings or ad hoc `subprocess` calls |
| [confined_fs.py](../src/factonio/foundation/confined_fs.py) | Symlink-confined reads: the no-follow directory walk from a trusted root (`open_parent`) and the bounded regular-file read (`read_confined`) shared by hook reports and Workstream `spec.md` input | Open a confined input path that follows a symlinked component |
| [store_kanban.py](../src/factonio/foundation/store_kanban.py) | Locating and opening `kanban.db` read-only; `tenant` -> `workstream` translation; Hermes's write transaction (`board_txn`, or `require_board_txn` ahead of earlier side effects); the one lazy host import behind `unblock_task_lookup` and `archive_task_lookup` (specialist rerun) and `host_add_comment` (worker answer), whose callers keep their own connection, checks and transaction | Raw Kanban DML from Factonio, Hermes's `write_txn` anywhere else, or a Hermes import in those callers |
| [kanban_subscribe.py](../src/factonio/foundation/kanban_subscribe.py) | Hermes's session context, notifier profile and Card subscriptions as routing facts: who a new Card notifies (`auto_subscribe_task`), who is calling (`resolve_calling_session_id`, `calling_session_identity`), and the read-back for the post-decision wake (`subscription_reads`) | Decide who may be woken (`retry_wake_notice.wake_session_key`), treat a fact as consent or delivery, or read these host calls elsewhere, except the reviewed readers in `tests/test_native_boundaries.py` |
| [panel.py](../src/factonio/config/config/panel.py) `active_config_reader` | The one import of Hermes's active-configuration reader, for settings, model slots, the Verification Panel and the approval gate. It is imported per call, holds no value and lets a missing reader or a failed read raise | Answer for its caller: settings fall back to the root file, unreadable approvals refuse. `kanban_subscribe`, below `config`, keeps its own import; `SETTINGS_READERS` in `tests/test_native_boundaries.py` lists every reader and the consent facts only the approval gate may read |
| [ports.py](../src/factonio/foundation/ports.py) + [registries.py](../src/factonio/foundation/registries.py) | Forge Adapter (Change source and target repositories: [change_identity.py](../src/factonio/foundation/change_identity.py); including `inspect_merge`, the forge-attested `ChangeMerge` that [absorbed_stack.py](../src/factonio/repos/absorbed_stack.py) reads when a verified parent lands to settle a stacked child already merged into its branch, `inspect_change_base`, the live base a Change's `review_key` binds, `source_branch_exists`, which [land_children.py](../src/factonio/repos/land_children.py) reads after a confirmed landing only to report whether the source branch is still there: true, false or not known, and `source_branch_protected`, which it reads before a GitHub merge: children move only on a definite no), Env Runner, Report Parser and Formal Backend protocols, `StackPack` (with its `StackToolkitEntry` toolkit) / `EnvRunnerConfig` / `ReportConfig` (with its `RequiredEvent` and `QuarantinedTest` entries) / `ReportSummary` (with its `EventPresence` tallies) / `FileLineCoverage` / `FormalBackendConfig` records, normalized shapes and explicit registries (`FORGE_REGISTRY`, `ENV_RUNNER_REGISTRY`, `REPORT_PARSER_REGISTRY`, `FORMAL_BACKEND_REGISTRY`, `STACK_PACK_REGISTRY`) | Runtime plugin discovery or core imports of concrete adapters |
| [workstream_closure.py](../src/factonio/metrics/workstream_closure.py) | The one Workstream closure rule: done only when the planned unit count (quick: 1) is merged or a standing manual Done (`close_workstream` Trail row) holds, shared by the `/v2` status and the spawn guard (`orchestrator/guards.py`); manual Done over one snapshot (`manual_done_decision`: eligibility, where a recorded duplicate side Build owes no Change (`duplicate_side_units`), then this rule as is and with the candidate Done row), recorded only by [orchestrator/workstream_done.py](../src/factonio/orchestrator/workstream_done.py) for CLI `done`, `POST /workstreams/{ws}/done` and the owner / orchestrator tool `factonio_mark_done` | Infer `done` from merged Changes elsewhere or write a Done row outside `workstream_done.py` |
| `registries.validate_report_config` / `validate_formal_config` | Turning a hook `report` object or a formal trace config into its immutable, registry-validated config | Validate report or formal configs anywhere else |
| `registries.forge_repo_identity` | Reading a Repository path or URL as one comparable `RepoIdentity` (forge, host, path) with the registration parser, e.g. the Repository claims of a selected Retry's completions | Compare Repository names or URLs without their forge and host |

## Component map (on-demand C4 level 3)

`tools/generate_arch_map.py` derives the component map from the code itself. It reads `LAYER_ORDER`,
`MODULE_LAYERS` and `PURE_CORE_RATCHET` from the invariants test via AST without importing it, scans production
imports, and fails closed on unmapped components, cycles or upward edges.

```bash
python3 tools/generate_arch_map.py                         # Markdown: backbone spine, wiring, hubs, inventory
python3 tools/generate_arch_map.py --focus orchestrator    # one component: internal DAG, callers, callees
python3 tools/generate_arch_map.py --json                  # deterministic machine-readable report
python3 -S tools/generate_arch_map.py --no-desktop --json  # stdlib-only, skip the Desktop scan
python3 tools/generate_arch_map.py --require-desktop       # fail unless depcruise scans src/desktop/
python3 tools/generate_arch_map.py --out docs/architecture-map.md  # write atomically (gitignored)
python3 tools/generate_arch_map.py --repo <path>           # map another checkout
```

The Level 3 map is generated rather than committed, because it changes with nearly every pull request. A
committed copy would go stale or cause merge churn between parallel
[Units](https://factonio.omnim.ai/docs/reference/glossary/#term-unit). The generator is always exact for the
checkout it runs on. CI runs it on every pull request, so a layering violation fails there first.
