# AGENTS.md

- Before proposing or scoping features, read [goals and non-goals](docs/PRODUCT.md).
- Before adding or changing guidance (skills, prompts, Cards, worker SOUL, rubrics), apply [outcomes over methods](docs/PRODUCT.md#outcomes-over-methods).
- Keep scope narrow. Prefer small fail-closed contracts to complex parsers. Never weaken assertions.
- Generate `desktop/plugin.js` by editing `src/desktop/**` and running `bun run build:desktop`.
- Do not edit `.factonio/harness.json` or `.factonio/verify.md` on routine changes.
- Architecture: read `docs/ARCHITECTURE.md` (C4 L1/L2) first; run `python3 tools/generate_arch_map.py [--focus <component> | --json]` before planning or making cross-module/layer changes (never commit `--out` files).
- One Domain Core: `src/factonio/` and `dashboard/` own domain logic, policy and validation. `src/desktop/pure/` is presentation only. Add server projections, never mirror Python logic in TypeScript.
- Authors and repairers: read [testing defaults](docs/testing.md) first.

## Checks

```bash
python3 tools/run_tests.py tests.<module>  # CI runs the suite
python3 -W error -m compileall -q .
uvx ruff check .
uvx mypy
node --check desktop/plugin.js
bun run build:desktop -- --check
bun run desktop:typecheck && bun run desktop:lint && bun run desktop:arch && bun run desktop:test && bun run desktop:health && bun run desktop:mutation
python3 tools/check_repo_integrity.py
python3 -S tools/generate_arch_map.py --no-desktop --json >/dev/null
```
