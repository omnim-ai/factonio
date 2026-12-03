# Factonio Architecture

Factonio is a pure-Hermes software factory plugin that turns any GitHub repository into a structured, multi-Phase delivery pipeline using only Hermes Agent, `git`, and `gh`. For canonical domain terminology see [GLOSSARY.md](../GLOSSARY.md).

![Factonio Software Factory Pipeline](images/architecture.svg)

## Execution model: Orchestrator + dedicated headless worker

Factonio cleanly separates interactive coordination from autonomous execution:

- **Interactive Orchestrator (your default Hermes profile):** Loads a compact prompt section (`factonio-routing`) and the `factonio:orchestrator` skill. It handles intake, clarifies ambiguity with the user, registers/configures Repositories, fans out Kanban Cards, monitors Verify Verdicts, and runs the Merge Gate.
- **Dedicated Headless Worker (`factonio` profile):** Created by `hermes factonio init` with `approvals.mode: off` and linked directly to the Factonio plugin so workers resolve every `factonio:*` skill. The link guard (`_is_ephemeral_path` / `_is_isolated_profile_dir`) refuses to create or repoint a persistent profile's `plugins/factonio` at a Kanban workspace, `.worktrees/`, `HERMES_SCRATCH_DIR`, or `cache/scratch/` path (`skipped_ephemeral_guard` / `preserved_ephemeral_guard`) unless `--force-link` or the Hermes home is temporary, and `doctor` warns when an existing link already points into one. The orchestrator prompt section is automatically suppressed inside worker sessions (`HERMES_KANBAN_TASK` set or active profile equals `factonio`).

Every card spawned by Factonio automatically subscribes the calling chat session (`notify+wake`) so the orchestrator can end its turn immediately after dispatching cards and wake automatically when a card completes or blocks.

## Bundled skills

Each `factonio:*` skill lives in one directory under `skills/`: `factonio:orchestrator` ([`skills/orchestrator/`](../skills/orchestrator/SKILL.md)), `factonio:define` ([`skills/define/`](../skills/define/SKILL.md)), `factonio:design` ([`skills/design/`](../skills/design/SKILL.md)), `factonio:build` ([`skills/build/`](../skills/build/SKILL.md)), `factonio:verify-code` ([`skills/verify-code/`](../skills/verify-code/SKILL.md)), `factonio:verify-behavior` ([`skills/verify-behavior/`](../skills/verify-behavior/SKILL.md)) and `factonio:verify-formal` ([`skills/verify-formal/`](../skills/verify-formal/SKILL.md)).

## Topic guides

Architecture reference material is split by subsystem to keep changes scoped and avoid cross-PR merge conflicts:

- **[Workflow: Define, Design, Arena & Build](architecture/workflow.md)** — Define (`factonio:define`), optional Design (`factonio:design`), Arena mode (`arena.py`), parallel Build (`factonio:build`), `publish_policy`, stacked Units, and tri-state Verify Verdicts.
- **[Verify & Repository Harness](architecture/verification-harness.md)** — isolated parallel Verify (Code Check / Behavior Check passes), Gate-Integrity Audit, the `.factonio/` Harness (`harness/`), the schema v2 harness contract, stack-agnostic scaffolding, mutation and probe-sensitivity gates, Formal Check models, high-Rigor Verification Panels, and local-target Verify.
- **[Merge Gate, Publish, Close/Archive & Repository Storage](architecture/pr-gate-and-repos.md)** — Remote PR publish gate (`publish_pr`), atomic `close_pr` / `archive_workstream`, exact-HEAD Merge Gate, restacking, stack-wide gate, and durable `repos.json` locking.
- **[Module Layering, Quality Floor & Model Resolution](architecture/layering-and-models.md)** — 5-layer acyclic import DAG (Foundation, Config & Storage, Pure Core, Domain Operations, Adapters), Pure Core & SDP invariants, Ruff/mypy/CRAP/mutation quality floor, and per-phase model precedence.
- **[Observability, Issues Intake, Trail & Dashboard API](architecture/observability-and-dashboard.md)** — Watchdog ticks, metrics snapshots, Dashboard HTTP API (`dashboard/plugin_api.py`), GitHub Issues intake (`issues.py`), and the append-only Decision Trail (`trail.db`).
- **[Blind Skill & Model Evaluation](architecture/eval.md)** — Blinded A/B evaluation packets, barrier-leak auditing (`eval_skills.py`), skill bloat budgets, and rubric scoring.
