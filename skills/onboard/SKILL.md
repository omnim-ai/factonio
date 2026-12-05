---
name: onboard
description: "Use in an interactive Hermes session to onboard a Repository onto Factonio Adopt-First: confirm its registration and forge, inspect its own task runners, CI and environment managers, confirm the plan with the owner via clarify, write a thin schema v3 `.factonio/` Harness that wraps existing commands, and guide owner approval and check. Never read Holdouts."
license: MIT
---

# Factonio Onboard

Give a Repository a thin, owner-approved `.factonio/` Harness that runs the commands the Repository already trusts, so Mechanical Verification gates Changes the way its maintainers and CI already do.

## When to Use

- The owner asks to onboard or adopt a Repository, `hermes factonio harness show <repo>` finds no Harness, or the Harness is too thin to gate real Changes.
- Interactive sessions only: every decision goes through `clarify`. A headless `factonio` worker Card never runs this skill; it blocks with `needs_input`.
- Existing schema v2 Harness: the owner runs `hermes factonio harness migrate <repo> --dry-run`, then without `--dry-run`, instead of a rewrite; then fill the v3 fields with steps 2-3.
- Details: [references/onboard-reference.md](references/onboard-reference.md) (`skill_view(name="factonio:onboard", file_path="references/onboard-reference.md")`).

## Information Barrier

- Read Repository files, CI configs and `.factonio/` only. Never search for, open, or reference any `holdout/` directory or other Holdouts.

## Ground Rules

- **Adopt first:** wrap the Repository's own commands (task runner targets, CI job steps, environment manager tasks) as hooks verbatim; never write new parsers, override its workflows, or invent commands it does not already run.
- **Owner approval before execution:** never run Doctor, hooks or read-only probes before the owner runs `hermes factonio harness approve <repo>`; an agent never approves on the owner's behalf.
- **Thin over clever:** one hook per existing command; no output-grepping pipelines or generated wrapper scripts. A check the Repository lacks is a reported gap, not a new hook.
- **No gate loosening:** keep every required hook, baseline, `formal_spec` and `sensitivity_probes` entry of an existing Harness.

## Procedure

### 1. Register or Confirm the Repository

- `factonio_status` shows whether the Repository is registered and its `forge` (`github`, `gitlab` or `local`).
- Unregistered: confirm slug or URL, host and `forge` with `clarify`, then `factonio_add_repo` (self-hosted hosts need an explicit `forge`).

### 2. Inspect What the Repository Already Runs

Read, never execute:

- Task runners: `Makefile`, `justfile`, `Taskfile.yml`, `package.json` scripts, `pyproject.toml`, `tox.ini`, `noxfile.py`.
- CI: `.github/workflows/*.yml`, `.gitlab-ci.yml`; the steps of required jobs define what green means.
- Environment managers: `mise.toml`, `.tool-versions`, `.devcontainer/`, `.nvmrc`, `.python-version`.
- Contributor guides: `AGENTS.md`, `CONTRIBUTING.md`.
- `factonio_bootstrap_verify(action="init", repo=<repo>, dry_run=true)` previews the detected stack, Stack Pack fallback hooks, `cache_env`, `regenerable_dirs` and the playbook; a Repository command always beats a Stack Pack fallback.

Record each candidate as command, source `file:line`, hook kind, and whether it needs network, secrets or services.

### 3. Confirm the Plan with `clarify`

Ask independent questions in one `clarify` call, recommended choice first:

1. `setup_steps`: argv install steps with `cwd` (e.g. `["npm", "ci"]`).
2. Required vs optional hooks: CI-gating commands are required; slow, flaky or networked ones optional.
3. `watched_files`: gate-defining configs whose edits deserve review (CI workflows, lint/type/coverage configs).
4. `cache_env`: tool caches redirected to `{cache_dir}/<name>`.
5. `regenerable_dirs`: build output to ignore (`dist`, `target`, `node_modules`).
6. `runtime.runner`: `host` (default); `mise` or `devcontainer` only if the Repository already uses it (a host-side `initializeCommand` is blocked).

Drop commands that deploy, publish or need secrets; they never become hooks.

### 4. Write the Thin v3 Harness

- Render both files with `factonio_bootstrap_verify(action="init", repo=<repo>, hooks=[...])` using the confirmed hooks; it writes `.factonio/harness.json` and the `.factonio/verify.md` playbook. If it wrote `schema_version: 2`, migrate it as in When to Use.
- Add the confirmed v3 fields to `harness.json` (`schema_version: 3`): the confirmed `runtime`, `setup_steps`, `watched_files`, `cache_env`, `regenerable_dirs` (shapes in the reference).
- Hook commands are the Repository's commands verbatim (`make test`, `npm run lint`); `setup_steps` are argv lists, never shell strings.
- Opt-in hook `report` gates: reference §2.
- Validate without running anything: `factonio_bootstrap_verify(action="check", repo=<repo>)`; fix every schema error.
- Show the owner the diff; the Harness lands through review like any gate change.

### 5. Hand Off Owner Approval and Check

The owner runs:

```bash
hermes factonio harness approve <repo>
hermes factonio harness check <repo> --run-doctor --run-hooks --json
```

- Triage each failing hook (reference): fix `setup_steps` / `cache_env` for environment gaps, re-read the source for a wrong command, and mark a hook optional only when the owner confirms via `clarify` that the default branch already fails it.
- Any edit to executable fields invalidates approval; the owner re-runs `approve`.
- Done when `check` is `ok` with every required hook passing and `hermes factonio harness audit <repo> --json` is clean. Report adopted hooks with sources, gaps, and owner commands still pending.

## Error Handling

- **Schema v3 rejected** (older Factonio): stop and report; never silently drop fields or downgrade.
- **Approval mismatch:** never edit approval state; ask the owner to re-approve.
- **No CI and no task runner:** offer Stack Pack fallback hooks via `clarify`, labeled as inferred.
