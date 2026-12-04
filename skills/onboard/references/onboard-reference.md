# Onboard Reference

Lookup tables for `factonio:onboard`. The Ground Rules in `SKILL.md` win over anything here.

## 1. Source -> Hook Mapping

| Repository source | Typical command to wrap verbatim | Hook kind | Default |
| --- | --- | --- | --- |
| `Makefile` / `justfile` / `Taskfile.yml` `test` target | `make test`, `just test`, `task test` | `custom` | required |
| `lint` / `fmt-check` target, CI lint step | `make lint`, `npm run lint`, `ruff check .` | `static_check` | required |
| Type check step | `npm run typecheck`, `mypy`, `cargo check` | `static_check` | required |
| Architecture / dependency rules | `npx depcruise src`, `go vet ./...`, import-linter | `architecture` | required |
| Property tests | `pytest -m property`, `cargo test --features proptest` | `property_test` | required |
| Coverage / complexity gate already in CI | the CI step's command | `code_health` | optional unless CI gates on it |
| Mutation testing already configured | `npx stryker run`, `mutmut run` | `mutation` | optional |
| Screenshot or snapshot suite with committed baselines | the suite's command | `visual_diff` | optional |

- Prefer the task runner target over the raw tool command when both exist: the Repository owns the flags.
- CI steps that only install, cache, upload artifacts, deploy or publish are never hooks; install steps become `setup_steps`.
- A CI matrix collapses to the single host-compatible cell; record the others as gaps.

## 2. v3 Field Shapes

```json
{
  "schema_version": 3,
  "runtime": {"runner": "host"},
  "setup_steps": [{"cwd": ".", "argv": ["npm", "ci"]}],
  "watched_files": [".github/workflows/*.yml", "eslint.config.js", "pyproject.toml"],
  "cache_env": {"NPM_CONFIG_CACHE": "{cache_dir}/npm", "UV_CACHE_DIR": "{cache_dir}/uv"},
  "regenerable_dirs": ["dist", "node_modules", "target"]
}
```

- `runtime`: only `{"runner": "host"}`; any other runner fails closed.
- `setup_steps`: replaces v2 `setup_command`; `cwd` is a normalized relative directory inside the checkout (or `"."`), `argv` a non-empty list of strings. No shell strings, pipes or `&&`.
- `watched_files`: normalized relative globs; edits are a non-blocking review warning, and removing a committed pattern counts as gate loosening.
- `cache_env`: uppercase tool cache variables mapped to `{cache_dir}` or `{cache_dir}/<relpath>`; `PATH`, `HOME`, `LD_*`, `PYTHONPATH`, `*_TOKEN`, `*_OPTS`, `*_FLAGS` and similar are rejected.
- `regenerable_dirs`: normalized relative build/output directories; `.git` and `.factonio` are rejected. Tracked files under them are still checked.

## 3. `clarify` Templates

Batch independent questions into one call; put the recommended choice first.

- "Which install steps should run before every check?" choices: the CI install step argv, the task runner bootstrap target, none.
- "Which checks must pass before a Change can land?" multi-select over the candidate hooks (CI-gating first).
- "Which files define your gates and should flag reviewers when edited?" multi-select over CI workflows and lint/type/coverage configs.
- "Which caches and build outputs should stay out of the checkout?" multi-select over detected tool caches and output directories.

## 4. Failing Hook Triage After `harness check`

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Command not found / wrong tool version | environment gap | add a `setup_steps` entry or pin via the Repository's environment manager |
| Writes outside the checkout or a dirty worktree | tool cache or build output | add `cache_env` or `regenerable_dirs` |
| Same failure on the default branch in CI | real Repository failure | ask the owner via `clarify`; optional with a recorded reason, or fix upstream first |
| Needs a service, network or secret | not a hermetic check | drop it and report it as a gap |
| Passes locally, fails only here | hidden CI env or matrix flag | copy the exact CI env/flags into the hook command |

After every fix to an executable field, the owner re-runs `hermes factonio harness approve <repo>` before the next `check`.
