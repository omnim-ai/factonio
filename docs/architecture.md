# Factonio Architecture

Factonio is a pure-Hermes software factory plugin that turns any GitHub repository into a structured, multi-phase delivery pipeline using only Hermes Agent, `git`, and `gh`. For canonical domain terminology see [GLOSSARY.md](../GLOSSARY.md).

![Factonio Software Factory Pipeline](images/architecture.svg)

## Execution model: Orchestrator + dedicated headless worker

Factonio cleanly separates interactive coordination from autonomous execution:

- **Interactive Orchestrator (your default Hermes profile):** Loads a compact prompt section (`factonio-routing`) and the `factonio:orchestrator` skill. It handles intake, clarifies ambiguity with the user, registers/configures repositories, fans out Kanban cards, monitors verification verdicts, and executes the merge gate.
- **Dedicated Headless Worker (`factonio` profile):** Created by `hermes factonio init` with `approvals.mode: off` and linked directly to the Factonio plugin so workers resolve every `factonio:*` skill. The link guard (`_is_ephemeral_path` / `_is_isolated_profile_dir`) refuses to create or repoint a persistent profile's `plugins/factonio` at a Kanban workspace, `.worktrees/`, `HERMES_SCRATCH_DIR`, or `cache/scratch/` path (`skipped_ephemeral_guard` / `preserved_ephemeral_guard`) unless `--force-link` or the Hermes home is temporary, and `doctor` warns when an existing link already points into one. The orchestrator prompt section is automatically suppressed inside worker sessions (`HERMES_KANBAN_TASK` set or active profile equals `factonio`).

Every card spawned by Factonio automatically subscribes the calling chat session (`notify+wake`) so the orchestrator can end its turn immediately after dispatching cards and wake automatically when a card completes or blocks.

## Topic guides

Architecture reference material is split by subsystem to keep changes scoped and avoid cross-PR merge conflicts:

- **[Workflow: Define, Design, Arena & Implementation](architecture/workflow.md)** — Phase 1 (`factonio:define`), Phase 1b (`factonio:design`), Arena mode (`arena.py`), Phase 2 (`factonio:implement`), `publish_policy`, stacked units, and tri-state verification verdicts.
- **[Verification & Repo Verification Harness](architecture/verification-harness.md)** — Phase 3 isolated Diff/Black-Box checks, Gate-Integrity Audit, `.factonio/` harness (`harness/`), Verification Stack Phases 1–4, formal specs, high-rigor panels, and local-target verification.
- **[PR Gate, Publish, Close/Archive & Repository Storage](architecture/pr-gate-and-repos.md)** — Remote PR publish gate (`publish_pr`), atomic `close_pr` / `archive_workstream`, exact-HEAD merge gate, restacking, stack-wide gate, and durable `repos.json` locking.
- **[Module Layering, Quality Floor & Model Resolution](architecture/layering-and-models.md)** — 5-layer acyclic import DAG, Pure Core & SDP invariants, Ruff/mypy/CRAP/mutation quality floor, and per-phase model precedence.
- **[Observability, Issues Intake, Trail & Dashboard API](architecture/observability-and-dashboard.md)** — Watchdog ticks, metrics snapshots, Dashboard HTTP API (`dashboard/plugin_api.py`), GitHub Issues intake (`issues.py`), and the append-only decision trail (`trail.db`).
- **[Blind Skill & Model Evaluation](architecture/eval.md)** — Blinded A/B evaluation packets, barrier-leak auditing (`eval_skills.py`), skill bloat budgets, and rubric scoring.
