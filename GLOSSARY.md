# Factonio

Factonio is a software factory that turns requests for a registered **Repository** into verified, mergeable changes across isolated phases.

## Language

### Delivery hierarchy

**Repository**:
A registered GitHub repository that Factonio tracks and delivers changes into.
_Avoid_: Repo, project, checkout

**Session**:
An interactive conversation that drives the **Orchestrator** across zero or more **Workstreams**. A **Workstream** can also run without a **Session**, or span multiple **Sessions**.
_Avoid_: Thread, chat, worker session

**Workstream**:
One delivery effort on one **Repository**, composed of zero or more **Units**. A **Workstream** closes after all its **Units** merge or its investigation ends.
_Avoid_: Tenant, run, track, initiative

**Workstream Mode**:
The delivery contract of a **Workstream**: feature, bug, quick, refactor, performance, or read-only investigation.
_Avoid_: Kind, workflow type

**Unit**:
The smallest deliverable in a **Workstream** that Factonio can judge and merge alone. Each **Unit** maps one-to-one to a single branch and pull request, or one local branch before publication.
_Avoid_: Task, card, sub-workstream, work unit

**Stack**:
A chain of dependent **Units** where a child **Unit** targets the branch of an unmerged parent **Unit** in the same **Repository**.
_Avoid_: Stacked branch, PR chain

### Execution and board

**Orchestrator**:
The interactive coordinator that scopes requests, dispatches **Cards**, evaluates **Verdicts**, and runs the **Merge Gate**.
_Avoid_: Coordinator, planner, dispatcher

**Card**:
One scheduled work item on the board for a single **Phase** of a **Workstream** or **Unit**.
_Avoid_: Task, ticket, job

**Retry**:
Any repeat execution of a **Card** or **Unit** after a crash, timeout, CI failure, or rejected **Verdict**. All **Retries** on a **Unit** count toward one fail-closed retry limit.
_Avoid_: Attempt, fix round, run

**Worktree**:
An isolated git working directory that Factonio creates for one **Build** **Card**.
_Avoid_: Workspace, sandbox, clone

**Watchdog**:
The background monitor that detects stalled, silent, or dead **Cards** and flags them for action.
_Avoid_: Health check, poller

### Phases and artifacts

**Phase**:
One stage of the delivery pipeline: **Define**, optional **Design**, **Build**, and **Verify**.
_Avoid_: Step, stage

**Define**:
The **Phase** that inspects a **Repository** and writes a **Specification**, an **Acceptance Contract**, and hidden **Holdouts**. For an investigation **Workstream**, **Define** writes a read-only report instead.
_Avoid_: Planning, scoping, discovery

**Design**:
The optional **Phase** that produces UI design direction and visual previews before **Build**.
_Avoid_: Prototyping, UX phase

**Build**:
The **Phase** that writes code and tests for one **Unit** inside an isolated **Worktree**.
_Avoid_: Implement, implementation, coding

**Verify**:
The **Phase** that judges a **Unit** through **Mechanical Verification** and then **AI Verification** (isolated **Code Check** and **Behavior Check** passes), plus **Formal Check** upkeep when formal models exist.
_Avoid_: QA, testing phase

**Specification**:
The full technical plan and **Unit** breakdown that **Define** writes for **Design**, **Build**, and **Code Check**.
_Avoid_: Spec, RFC, design doc

**Acceptance Contract**:
The public goals, non-goals, and acceptance criteria that **Define** writes for **Behavior Check**, without technical details.
_Avoid_: Public spec, requirements doc

**Holdout**:
A hidden prose behavioral test scenario that **Define** writes for **Behavior Check** alone; it is never executed.
_Avoid_: Hidden test, private eval, oracle

**Information Barrier**:
The isolation rule that hides **Holdouts** from **Design**, **Build**, **Code Check**, and **Formal Check**, and hides source code and diffs from **Behavior Check**.
_Avoid_: Isolation boundary, blind wall

### Verification and quality

**Mechanical Verification**:
The deterministic first stage of **Verify** that runs the **Harness**, **Formal Check** sync, and the CI pre-gate on the exact commit of a **Unit**, and holds **AI Verification** until it passes.
_Avoid_: Phase 3a, Deterministic Gate, Automated Checks

**AI Verification**:
The model-judged second stage of **Verify**: the **Code Check** and **Behavior Check** pair, or a **Verification Panel**, that starts only after **Mechanical Verification** passes.
_Avoid_: Phase 3b

**Mechanical Checks**:
The deterministic part of a **Behavior Check** that runs the **Harness** and hidden verification scripts without model judgment.
_Avoid_: Layer A, Black-Box Layer A

**Exploratory Checks**:
The model-driven part of a **Behavior Check** that exercises the running product against the **Acceptance Contract** and **Holdouts** after the **Mechanical Checks**.
_Avoid_: Layer B

**Read-Only Probe**:
A verification check that runs a declared read-only feature command twice and verifies it exits cleanly with identical output and zero Repository or git-index mutations.
_Avoid_: CQS

**Code Check**:
The **AI Verification** pass that inspects code changes against the **Specification** and blocks **Gate Loosening**. It stays blind to **Holdouts** and the **Harness**.
_Avoid_: Diff check, white-box check, code review

**Behavior Check**:
The **AI Verification** pass that tests the output of a **Unit** against the **Acceptance Contract**, **Holdouts**, and the **Harness** through **Mechanical Checks** and then **Exploratory Checks**. It stays blind to source code and diffs.
_Avoid_: Black-box check, QA, acceptance test

**Formal Check**:
The **Verify** pass that compares a formal behavioral model against real execution traces for a **Unit**.
_Avoid_: Formal verification, model check, proof run

**Verdict**:
The tri-state judgment of a **Verify** **Card**: pass, reject, or inconclusive. Factonio never treats an inconclusive **Verdict** as a pass.
_Avoid_: Result, outcome, status

**Rigor**:
The depth of **Verify** for a **Unit**: standard (one **Code Check** and **Behavior Check** pair) or high (a multi-vendor **Verification Panel**).
_Avoid_: Strictness, verification level

**Verification Panel**:
A high-**Rigor** check group that runs one **Code Check** and **Behavior Check** pair per distinct model vendor and requires unanimous pass.
_Avoid_: Panel, multi-model check, committee

**Arena**:
An opt-in contest where multiple model vendors produce competing **Define** or **Design** candidates and a judge combines the strongest parts.
_Avoid_: Bake-off, tournament, ensemble

**Harness**:
A **Repository**'s committed playbook and executable checks that launch, exercise, and guard the product during **Mechanical Verification**, **Behavior Check**, and **Build**.
_Avoid_: Test suite, verify playbook

**Gate Loosening**:
Any unauthorized weakening of tests, CI checks, thresholds, visual baselines, or **Harness** checks.
_Avoid_: Test weakening, threshold relaxation

**Escaped Regression**:
A defect that appears after merge in code that passed **Verify**.
_Avoid_: Escape, production bug, regression

### Release and governance

**Publish Policy**:
The **Repository** rule that decides whether **Build** opens a pull request automatically or keeps the **Unit** local until human approval.
_Avoid_: Push policy, PR policy

**Merge Gate**:
The live pre-merge check that blocks a **Unit** unless CI, review threads, trunk alignment, approvals, and **Verify** all pass on the exact commit. Blockers fall into semantic categories in priority order: `conflicts`, `review_threads`, `ci_failed`, `human_approval`, `ci_pending`.
_Avoid_: PR gate, release check, Tier 1–4

**Decision Trail**:
The append-only ledger of factory transitions, **Verdicts**, overrides, and human approvals across **Workstreams**.
_Avoid_: Audit log, event log, history
