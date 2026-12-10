---
name: onboard
description: "Use in an interactive Hermes session to onboard a Repository onto Factonio Adopt-First: confirm registration and forge, inspect its own task runners, CI and gap audit, confirm the plan and gap upgrades with the owner via clarify, write a thin schema v4 `.factonio/` Harness wrapping existing commands, and guide owner approval and check. Never read Holdouts."
license: MIT
---

# Factonio Onboard

Give a Repository a thin, owner-approved `.factonio/` Harness running the commands it already trusts, so Mechanical Verification gates Changes as its maintainers and CI do.

## When to Use

- The owner asks to onboard a Repository, `hermes factonio harness show <repo>` finds no Harness, or it is too thin to gate real Changes.
- Interactive sessions only: every decision goes through `clarify`; a headless worker Card blocks with `needs_input`.
- Existing schema v2 or v3 Harness: the owner runs `hermes factonio harness migrate <repo>` (`--dry-run` first) instead of a rewrite; continue from step 2.
- Details: [references/onboard-reference.md](references/onboard-reference.md) (`skill_view(name="factonio:onboard", file_path="references/onboard-reference.md")`).

## Information Barrier

- Read Repository files, CI configs and `.factonio/` only. Never search for, open, or reference any `holdout/` directory or other Holdouts.

## Ground Rules

- **Adopt first:** wrap the Repository's own commands (task runner targets, CI job steps, environment manager tasks) as hooks verbatim; never write new parsers, override its workflows, or invent commands it does not already run.
- **Owner approval before execution:** never run Doctor, hooks or read-only probes before the owner runs `hermes factonio harness approve <repo>`; an agent never approves on the owner's behalf.
- **Thin over clever:** one hook per existing command; no output-grepping pipelines or generated wrapper scripts. A check the Repository lacks stays a reported gap; scaffold a starter only on the owner's `clarify` choice.
- **No gate loosening:** keep every required hook, baseline, `formal_spec`, `gap_waivers` and `sensitivity_probes` entry of an existing Harness.

## Procedure

### 1. Register or Confirm the Repository

- `factonio_status` shows whether the Repository is registered and its `forge` (`github`, `gitlab` or `local`).
- Unregistered: confirm slug or URL, host and `forge` with `clarify`, then `factonio_add_repo` (self-hosted hosts need an explicit `forge`).

### 2. Inspect What the Repository Already Runs

Read, never execute:

- Task runners: `Makefile`, `justfile`, `Taskfile.yml`, `package.json` scripts, `pyproject.toml`, `tox.ini`, `noxfile.py`.
- CI: `.github/workflows/*.yml`, `.gitlab-ci.yml`; required job steps define green.
- Environment managers: `mise.toml`, `.tool-versions`, `.devcontainer/`, `.nvmrc`; guides: `AGENTS.md`, `CONTRIBUTING.md`.
- Read-only `hermes factonio harness audit <repo> --json` and `factonio_bootstrap_verify(action="init", repo=<repo>, dry_run=true)` to review detected stack, starters, storage advisories and `gap_report`; a Repository command beats a Stack Pack starter.

Record each candidate's command, source `file:line`, hook kind, and network/secret/service needs.

### 3. Confirm the Plan with `clarify`

Ask independent questions in one `clarify` call, recommended choice first:

1. `setup_steps`: argv install steps with `cwd` (e.g. `["npm", "ci"]`).
2. Required (CI-gating) vs optional (slow, flaky, networked) hooks.
3. `watched_files`: gate-defining configs (CI workflows, lint/type/coverage configs).
4. `cache_env` and `regenerable_dirs`: tool caches to `{cache_dir}/<name>`; build output to ignore.
5. `runtime.runner`: `host` (default); `mise` or `devcontainer` only if the Repository already uses it (a host-side `initializeCommand` is blocked).
6. Storage: `dep_cache` opt-in and each `storage_advisories` code (reference §5).

Drop commands that deploy, publish or need secrets; they never become hooks.

### 3b. Upgrade Gaps with `clarify`

Present each `gap` / `optional_only` category and each toolkit opportunity in `gap_report` through one batched `clarify` call whose choices follow its `actions` order (recommended first): adopt the existing Repository tool, scaffold the Factonio default starter, migrate to the recommended Top-4 toolkit, or record a schema-v4 `gap_waiver` with the owner's rationale; nothing in the Repository is edited without that answer. Details: reference §6.

### 4. Write the Thin v4 Harness

- `factonio_bootstrap_verify(action="init", repo=<repo>, hooks=[...])` with the confirmed hooks writes `.factonio/harness.json` and the `.factonio/verify.md` playbook.
- Add the confirmed fields to `harness.json` (`schema_version: 4`): `runtime`, `setup_steps`, `watched_files`, `cache_env`, `regenerable_dirs`, `gap_waivers` (shapes in the reference).
- Hooks run the Repository's commands verbatim (`make test`); `setup_steps` are argv lists, never shell strings; opt-in `report` gates: reference §2.
- Validate without running anything: `factonio_bootstrap_verify(action="check", repo=<repo>)`; fix every schema error.
- The Harness lands through owner review like any gate change.

### 5. Hand Off Owner Approval and Check

The owner runs:

```bash
hermes factonio harness approve <repo>
hermes factonio harness check <repo> --run-doctor --run-hooks --json
```

- Triage failing hooks with reference §4; make a hook optional only when the owner confirms via `clarify` that the default branch already fails it.
- Any edit to executable fields invalidates approval; the owner re-runs `approve`.
- Done when `check` is `ok` with every required hook passing and the audit is clean. Report adopted hooks with sources, gaps, waivers and pending owner commands.

## Error Handling

- **Schema v4 rejected** (older Factonio): stop and report; never silently drop fields or downgrade.
- **Approval mismatch:** never edit approval state; ask the owner to re-approve.
