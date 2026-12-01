# Contributing to Factonio

Thanks for helping make Factonio better. Bug reports, skill improvements, orchestrator and watchdog fixes, Desktop UI polish, tests, and documentation are all welcome.

## Reporting a bug

Open an [issue](https://github.com/omnim-ai/factonio/issues/new/choose) and include:

- Your Hermes Agent version (`hermes --version`)
- The output of `hermes factonio doctor --json` (redact any local paths you'd rather not share)
- Your phase model matrix (`hermes factonio --json models`) if the issue involves model selection or verification
- What you did, what happened, and what you expected instead

Report security vulnerabilities privately through [SECURITY.md](SECURITY.md), not in a public issue.

Problems inside Hermes Agent itself (the core runtime, Kanban dispatcher, Desktop host, or `@hermes/plugin-sdk`) belong in [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/issues).

## Setting up a development environment

Factonio is a pure-Python + zero-build-ESM Hermes plugin. To develop against your local Hermes installation:

```bash
git clone git@github.com:omnim-ai/factonio.git
cd factonio
```

Link your checkout into your Hermes plugins directory (and into the dedicated `factonio` worker profile via `init`):

```bash
ln -sfn "$PWD" "${HERMES_HOME:-$HOME/.hermes}/plugins/factonio"
hermes plugins enable factonio
hermes factonio init --apply-config
hermes factonio doctor
hermes skills trust   # optional: auto-loads Repository contributor skills in .agents/skills/
```

Run the test suite and static checks:

```bash
# Full clean-room test suite (parallel; always runs in a temporary HERMES_HOME; never touches ~/.hermes)
PYTHONPATH=/path/to/hermes-agent python3 tools/run_tests.py -v

# Static checks (no Hermes checkout needed)
python3 -W error -m compileall -q .
uvx ruff check .
uvx mypy
node --check desktop/plugin.js
python3 tools/check_repo_integrity.py
```

Desktop UI work happens in the strictly typed TypeScript sources under `desktop-src/`, never in the generated `desktop/plugin.js`. Install the pinned dev-only toolchain once with [Bun](https://bun.sh) 1.4+ (end users never need it), rebuild, and run the Desktop gates:

```bash
bun install --frozen-lockfile        # devDependencies only; node_modules/ is git-ignored
bun run build:desktop                # regenerate desktop/plugin.js from desktop-src/ (deterministic)
bun run build:desktop -- --check     # read-only: fails if desktop/plugin.js is stale
bun run desktop:typecheck            # tsrs --noEmit, strict tsconfig.json
bun run desktop:lint                 # oxlint: complexity <= 10, React hooks rules, no explicit any
bun run desktop:arch                 # dependency-cruiser + SDK import AST check: acyclic layers, isolated pure core
bun run desktop:test                 # seeded fast-check + bun test over desktop-src/pure/, desktop-src/test/ and scripts/
bun run desktop:health               # jscpd: <= 5% duplicated code
bun run desktop:mutation             # Stryker on changed desktop-src/pure/*.ts (>= 80% killed); -- --all for every module
```

See [docs/development.md](docs/development.md) for full environment details, running against a pinned `hermes-agent` checkout, and regenerating README screenshots and animations.

## Core invariants

Every contribution must preserve these invariants:

1. **The `holdout/` Information Barrier.** Build workers (`factonio:build`), Design workers (`factonio:design`), and Code Check (`factonio:verify-code`) must never receive or read `holdout/` paths or contents. Behavior Check (`factonio:verify-behavior`) must never inspect source files or `git diff`.
2. **Exact-HEAD Verify and Merge Gate.** Pull requests are only merged when live GitHub CI is green, both isolated Verify passes (Code Check and Behavior Check) passed, and the live PR `head_sha` matches the verified commit SHA.
3. **Zero-build Desktop UI on public SDK surfaces.** `desktop/plugin.js` must remain a standalone ES module importing only `@hermes/plugin-sdk`, `react`, and `react/jsx-runtime`, using host CSS theme tokens only (no private host imports, no install or build step for end users, no hardcoded light/dark palette surfaces).
4. **Isolated tests.** Every test must use `tests._env.isolated_hermes_home()` and never read or mutate the operator's real `~/.hermes` or `kanban.db`.
5. **`desktop/plugin.js` is generated: never hand-edit or hand-resolve it.** It is committed and marked `linguist-generated=true` in `.gitattributes` (collapsed in GitHub reviews). Edit `desktop-src/**`, then run `bun run build:desktop`; on a merge or rebase conflict in `desktop/plugin.js`, resolve the conflicting `desktop-src/**` files and regenerate the bundle instead of editing it. CI and the `desktop-bundle-freshness` hook fail on a stale bundle.

## Pull requests

- **Keep each PR to one focused change.** Use a clear, descriptive title such as `feat(desktop): add phase filter persistence` or `fix(repos): reject branch names containing '..'`.
- **Say why, then what, then how you know it works.** Include the exact commands you ran and their outcomes, plus anything you could not check. For bugs, describe the failing behavior before the fix and the verified behavior afterward.
- **CI must pass before merging.** `main` is protected and requires the `CI passed` check (lint, manifest/link integrity, README media freshness, and full test suite against the pinned Hermes Agent commit). Draft PRs skip CI until marked ready for review.
- **Keep README screenshots and GIFs fresh on UI PRs.** Any PR that changes `desktop/plugin.js`, `desktop-src/` or `tools/capture_readme_media.py` must regenerate and visually verify the affected assets in `docs/images/` using the project skill [`.agents/skills/update-readme-media/SKILL.md`](.agents/skills/update-readme-media/SKILL.md) (`python3 tools/capture_readme_media.py --capture`), **or** carry the `no-visual-change` label when the change has no visible effect. CI enforces this automatically in the **README media freshness** job, and code reviewers verify the rendered diffs. If you use Hermes, Codex, or Claude Code, trust/load `.agents/skills/` so your agent runs this workflow for you automatically.
- **Update relevant docs.** Keep [README.md](README.md) and `docs/` in sync when behavior, CLI flags, APIs, or workflows change.
- **Test observable behavior.** Prefer tests that exercise real state transitions, API responses, CLI exit codes, and DOM interactions rather than asserting that an internal helper was merely called.
- **Preserve authorship.** Keep contributor authorship and attribution intact when rebasing, fixing, or building on someone else's PR.

### Choose the relevant documentation and checks

| Change area | Documentation to review | Required verification |
|---|---|---|
| Orchestrator, Define, Design, Arena, Build | [docs/architecture/workflow.md](docs/architecture/workflow.md), [README.md](README.md) | Full `unittest` suite (`test_orchestrator_and_repos.py`, `test_arena.py`, `test_profile_and_models.py`), including `holdout/` barrier tests |
| Verify, Harness, Formal Check | [docs/architecture/verification-harness.md](docs/architecture/verification-harness.md) | `tests/test_verify_harness.py`, `tests/test_harness_gates_and_baselines.py`, `tests/test_deterministic_verify_gate.py`, `tests/test_verify_panel.py`, `tests/test_code_health_and_profiles.py`, `tests/test_mutation_and_sensitivity.py`, `tests/test_formal_verification.py` |
| Merge Gate, merge, publish, close/archive, Repositories | [docs/architecture/pr-gate-and-Repositories.md](docs/architecture/pr-gate-and-repos.md), [README.md](README.md) | `tests/test_pr_gate_and_git.py`, `tests/test_publish_pr.py`, `tests/test_close_archive.py` |
| Layering, quality floor, config & model resolution | [docs/architecture/layering-and-models.md](docs/architecture/layering-and-models.md) | `tests/test_architecture_invariants.py`, `tests/test_profile_and_models.py` |
| Watchdog, metrics, Decision Trail, issues, Dashboard API | [docs/architecture/observability-and-dashboard.md](docs/architecture/observability-and-dashboard.md), [README.md](README.md) | `tests/test_watchdog_metrics_api.py`, `tests/test_trail.py`, `tests/test_issue_intake.py` |
| Bundled phase skills & eval (`skills/`, `eval_skills.py`) | [docs/architecture/eval.md](docs/architecture/eval.md) | `tools/check_repo_integrity.py`, `tests/test_plugin_registration.py`, `tests/test_eval_skills.py` |
| CLI commands, agent tools, `plugin.yaml` | [README.md](README.md) + the matching topic under [docs/architecture/](docs/architecture.md) | `tests/test_cli_and_tools.py`, `tests/test_plugin_registration.py`, `tools/check_repo_integrity.py` |
| Dashboard API & Desktop UI (`dashboard/`, `desktop-src/`, generated `desktop/plugin.js`) | [README.md](README.md), [docs/development.md](docs/development.md); follow [`.agents/skills/update-readme-media/SKILL.md`](.agents/skills/update-readme-media/SKILL.md) to refresh `docs/images/` | `bun run build:desktop -- --check`, all `bun run desktop:*` gates, `node --check desktop/plugin.js`, `tests/test_desktop_plugin.py` (including Desktop SDK surface lint), `tests/test_watchdog_metrics_api.py`, and `python3 tools/capture_readme_media.py --capture` (or `no-visual-change` label if non-visual) |
| Docs, templates, or CI workflows | [docs/development.md](docs/development.md), [CONTRIBUTING.md](CONTRIBUTING.md) | `python3 tools/check_repo_integrity.py` |

Keep `README.md` concise and scannable; document contracts and invariants (not per-PR micro-diffs) in the matching topic file under `docs/architecture/`.

## Licensing

By contributing to Factonio, you agree that your contributions will be licensed under the [MIT License](LICENSE). Do not copy third-party code without a compatible license and explicit attribution.
