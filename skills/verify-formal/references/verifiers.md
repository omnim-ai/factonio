# Exit-Code-Only Formal Verifiers: Kani, CBMC, Lean 4

A dedicated verifier can gate a `formal_spec` hook by its exit code alone: `0` passes, anything else fails closed. No `trace_config` is needed (the hook falls back to the stricter `sync_commit` contract); the hook still declares `covers`, `sync_commit`, `bounds` and a `mutation_proof`, plus `covered_sha256` (set it to `live_covered_sha256` from `hermes factonio harness check . --json`).

`hermes factonio harness init --dry-run --json` detects these tools adopt-first under `profile.capabilities.formal_verifiers` (`kani`, `lean4`, `cbmc`): `configured` only from Repository evidence (Kani: a root `Cargo.toml` `[package.metadata.kani]` / `[workspace.metadata.kani]` table, a `kani` / `kani-verifier` dependency, or `cfg(kani)` in `[lints.rust]` / `[workspace.lints.rust]` `unexpected_cfgs` `check-cfg`; Lean 4: a root `lakefile.lean`, `lakefile.toml` or `lean-toolchain`; CBMC: a root `.cbmc.json` / `cbmc.json` or a `cbmc/` / `proofs/cbmc/` tree). A binary that is only on `PATH` is `installed: true, configured: false`. Detection never scaffolds or registers a hook: the owner adds and approves it.

Every recipe below was run against the stated tool version; the exit codes are observed, not assumed.

## Kani (Rust, `kani-verifier` 0.68.0, bundled CBMC 6.11.0)

```json
{"name": "<name>-kani", "kind": "formal_spec", "optional": false,
 "command": "env RUSTC_WRAPPER= cargo kani --exact --harness proofs::clamp_add_bounded --default-unwind 4",
 "covers": ["src/lib.rs"], "sync_commit": "<full sha>", "covered_sha256": "<live_covered_sha256>",
 "bounds": "u8 inputs exhaustive; loops unwound 4 (harness #[kani::unwind] overrides)",
 "mutation_proof": {"command": "env RUSTC_WRAPPER= cargo kani --exact --harness proofs::clamp_add_bounded_broken --default-unwind 4"}}
```

- **`env RUSTC_WRAPPER=` is mandatory** whenever a wrapper such as `sccache` is configured (`build.rustc-wrapper` in `.cargo/config.toml`, or `RUSTC_WRAPPER` in the environment). Kani drives its own `kani-compiler` through Cargo; a wrapper intercepts those calls (`cargo kani` with `rustc-wrapper = "sccache"` and no `sccache` installed exits `1` at `cargo metadata`). An empty `RUSTC_WRAPPER` overrides the config value for this command only, so the rest of the build keeps its cache.
- **`--exact`:** `--harness` is a substring match by default. `--harness proofs::clamp_add_bounded` also runs `proofs::clamp_add_bounded_broken` (`2 total`), and `--harness proofs::clamp_add` silently runs both; with `--exact` an unmatched name exits `1` (`Failed to match the following harness(es)`) instead of verifying something else. Name the harness by its module path (`proofs::<fn>` for a `#[cfg(kani)] mod proofs`).
- **`--default-unwind <n>`** bounds every loop without its own `#[kani::unwind(n)]`; Kani reports an unwinding-assertion failure (nonzero) when a loop needs more, so record `n` in `bounds`.
- **`mutation_proof`:** commit a deliberately broken harness beside the real one that weakens exactly one promise (e.g. `assert!(clamp_add(a, b) < 200)` where the real one asserts `<= 200`). It must exit nonzero (observed `1`, `0 successfully verified harnesses, 1 failures`); a broken harness that passes means the proof is vacuous (over-constrained `kani::assume`).
- **Setup:** approved `setup_steps` install a pinned Kani once per machine (`cargo kani setup` downloads its toolchain and CBMC into `$KANI_HOME`, default `~/.kani`):
  ```json
  "setup_steps": [{"cwd": ".", "argv": ["cargo", "install", "--locked", "kani-verifier", "--version", "0.68.0"]},
                  {"cwd": ".", "argv": ["cargo", "kani", "setup"]}]
  ```
  Declare `unexpected_cfgs = { level = "warn", check-cfg = ["cfg(kani)"] }` under `[lints.rust]` so `#[cfg(kani)]` proof modules build warning-free under plain `cargo` (it is also detection evidence).

## CBMC (C/C++, CBMC 6.8.0)

```json
{"name": "<name>-cbmc", "kind": "formal_spec", "optional": false,
 "command": "cbmc src/sum.c proofs/cbmc/sum_harness.c --function proof_sum --unwind 5 --unwinding-assertions",
 "covers": ["src/sum.c"], "sync_commit": "<full sha>", "covered_sha256": "<live_covered_sha256>",
 "bounds": "n <= 4; loops unwound 5 with unwinding assertions",
 "mutation_proof": {"command": "cbmc src/sum.c proofs/cbmc/sum_harness.c --function proof_broken --unwind 5 --unwinding-assertions"}}
```

- **Exit codes** (`src/util/exit_codes.h`): `0` `VERIFICATION SUCCESSFUL`, `10` `VERIFICATION FAILED` (a property or unwinding assertion is violated), `5` inconclusive; other nonzero codes are errors (observed `1` for an unknown `--function`, `6` for a parse error). The hook fails closed on every nonzero code, so an inconclusive or broken run never passes.
- **`--unwinding-assertions`** turns "the loop needed more iterations than `--unwind`" into a failed property. Without it the extra iterations are silently cut off and the proof is unsound: `--unwind 3` on a 4-iteration loop exits `10` with the flag but `0` with `--no-unwinding-assertions`. CBMC 6 enables it by default and 5.x does not, so always pass it explicitly.
- **`mutation_proof` guards against vacuity:** a harness whose `__CPROVER_assume` constraints are unsatisfiable (e.g. `__CPROVER_assume(0)`) proves every assertion; such a harness with a false `assert` still exits `0`. Commit a broken harness that asserts a promise the code does not keep (e.g. `sum_to(n) <= 5` for `n <= 4`) and reuses the real harness's assumptions: it must exit `10`.
- **Setup:** install CBMC from the [releases](https://github.com/diffblue/cbmc/releases) or a distribution package (e.g. Fedora `cbmc`, which pulls `minisat2-libs`) in approved `setup_steps`; it has no Repository-local install.

## Lean 4 (Lean 4.36.0, Lake 5.0.0)

```json
{"name": "<name>-lean", "kind": "formal_spec", "optional": false,
 "command": "lake build && lake env lean Audit.lean",
 "covers": ["Demo.lean", "Demo/Basic.lean"], "sync_commit": "<full sha>", "covered_sha256": "<live_covered_sha256>",
 "bounds": "unbounded proofs of every Demo theorem; axioms limited to propext, Classical.choice, Quot.sound",
 "mutation_proof": {"command": "lake build Demo.Broken && lake env lean AuditBroken.lean"}}
```

`lake build` alone is not a gate: a `sorry` (or any `axiom`) only warns and exits `0`. Check in `Audit.lean` at the package root (replace `Demo` with the library's root module) so every exported theorem is audited:

```lean
import Lean
import Demo
open Lean Elab Command

/-- Axioms a proof in `Demo` may depend on (Lean's standard classical foundations). -/
def allowedAxioms : List Name := [``propext, ``Classical.choice, ``Quot.sound]

#eval show CommandElabM Unit from do
  let env ← getEnv
  let mut checked := 0
  for (name, info) in env.constants.map₁.toList do
    let some idx := env.getModuleIdxFor? name | continue
    unless (`Demo).isPrefixOf env.header.moduleNames[idx.toNat]! do continue
    unless info matches .thmInfo _ do continue
    if name.isInternal then continue
    let bad := (← liftCoreM (collectAxioms name)).filter (!allowedAxioms.contains ·)
    unless bad.isEmpty do throwError "{name} depends on disallowed axioms {bad}"
    checked := checked + 1
  if checked == 0 then throwError "Audit.lean checked no Demo theorems"
  logInfo m!"Audit.lean: {checked} Demo theorems use only {allowedAxioms}"
```

- Observed: a clean library exits `0`; a `sorry` exits `1` (`depends on disallowed axioms [sorryAx]`), a custom `axiom cheat : False` exits `1` (`[cheat]`), and `native_decide` exits `1` (its auxiliary `..._native.native_decide.ax_*` axiom on 4.36; `Lean.ofReduceBool` / `Lean.trustCompiler` on older toolchains). An audit that matches no theorem (a wrong module prefix) fails instead of passing vacuously.
- **`mutation_proof`:** keep a broken theorem in a module the root `Demo.lean` does not import (e.g. `Demo/Broken.lean` with `theorem double_broken (n : Nat) : double n = n := by sorry`), so `lake build` skips it, plus `AuditBroken.lean`: `Audit.lean` with one more `import Demo.Broken`. The command above builds the module and must exit nonzero (observed `1`, `double_broken depends on disallowed axioms [sorryAx]`).
- **Setup and caches:** add `".lake"` to `regenerable_dirs` in `.factonio/harness.json` (Lake's build and package cache), pin the toolchain in `lean-toolchain` (`elan` installs it on first use), and for Mathlib projects add `{"cwd": ".", "argv": ["lake", "exe", "cache", "get"]}` to `setup_steps` so CI downloads prebuilt Mathlib `.olean`s instead of rebuilding them.
