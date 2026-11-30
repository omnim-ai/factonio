// DELIBERATELY BROKEN variant (mutation_proof) of the formal model of `formal_verification.evaluate_verification_fast_path` (earned fast path, fail-closed escalation).
//
// Bounds: <= 4 recorded hooks of kinds architecture / property_test / mutation / formal_spec / static_check with
// outcomes pass / fail / missing / duplicate; rigor standard / high / bogus (unknown); changed files none /
// pure_core / uncovered / high_risk (glob-covered but high-risk); Black-Box Layer A not_run / not_clean /
// subflag_bad / passed; holdouts unclassified / has_prose / all_executable. Checked with
// `npx --yes @informalsystems/quint@0.35.0 run --backend typescript --invariant safety_inv`.
module fast_path_broken {
  pure val MAX_HOOKS = 4
  pure val RIGORS = Set("standard", "high", "bogus")
  pure val FILE_SCOPES = Set("none", "pure_core", "uncovered", "high_risk")
  pure val HOOK_KINDS = Set("architecture", "property_test", "mutation", "formal_spec", "static_check")
  pure val FAST_PATH_RUNGS = Set("property_test", "mutation", "formal_spec")
  pure val HOOK_OUTCOMES = Set("pass", "fail", "missing", "duplicate")
  pure val LAYER_A_STATES = Set("not_run", "not_clean", "subflag_bad", "passed")
  pure val HOLDOUT_STATES = Set("unclassified", "has_prose", "all_executable")

  // Inputs (as the trace emitter feeds them to the real code).
  var gate_enabled: bool
  var rigor: str
  var has_ui: bool
  var formal_sync: bool
  var file_scope: str
  var hook_count: int
  var passed_rungs: Set[str]
  var hook_evidence_ok: bool
  var missing_required_hook_count: int
  var layer_a_status: str
  var holdout_status: str
  // Outputs of `evaluate_verification_fast_path`.
  var active_rungs: Set[str]
  var fast_path_enabled: bool
  var diff_mode: str
  var blackbox_layer_a_required: bool
  var blackbox_layer_b_required: bool

  // Malformed, failing or duplicate hook evidence reports no rungs at all (a failing result is never outvoted).
  pure def rungs_of(ok: bool, pr: Set[str]): Set[str] = if (ok) pr else Set()

  // Every Diff escalation reason in code order: gate, files, hooks, Black-Box Layer A.
  pure def diff_earned(ge: bool, rg: str, ui: bool, sync: bool, fs: str, ok: bool, miss: int, rungs: Set[str],
                       la: str): bool = and {
    ge, rg == "standard", not(ui), sync, fs == "pure_core", ok, miss == 0, rungs.contains("architecture"),
    rungs.intersect(FAST_PATH_RUNGS).size() > 0, Set("passed", "subflag_bad").contains(la),
  }

  action settle(ge: bool, rg: str, ui: bool, sync: bool, fs: str, hc: int, pr: Set[str], ok: bool, miss: int,
                la: str, ho: str): bool = {
    val rungs = rungs_of(ok, pr)
    val earned = diff_earned(ge, rg, ui, sync, fs, ok, miss, rungs, la)
    all {
      gate_enabled' = ge,
      rigor' = rg,
      has_ui' = ui,
      formal_sync' = sync,
      file_scope' = fs,
      hook_count' = hc,
      passed_rungs' = pr,
      hook_evidence_ok' = ok,
      missing_required_hook_count' = miss,
      layer_a_status' = la,
      holdout_status' = ho,
      active_rungs' = rungs,
      fast_path_enabled' = ge,
      diff_mode' = if (earned) "fast_path" else "full",
      blackbox_layer_a_required' = true,
      blackbox_layer_b_required' = (not(earned) or ho != "all_executable"),
    }
  }

  // The code defaults: disabled gate, standard rigor, no changed files, no hooks, Layer A not run.
  action init = settle(false, "standard", false, true, "none", 0, Set(), true, 0, "not_run", "unclassified")

  action set_gate(enable: bool, level: str, ui_change: bool, specs_in_sync: bool): bool = all {
    RIGORS.contains(level),
    settle(enable, level, ui_change, specs_in_sync, file_scope, hook_count, passed_rungs, hook_evidence_ok,
           missing_required_hook_count, layer_a_status, holdout_status),
  }

  action set_files(scope: str): bool = all {
    FILE_SCOPES.contains(scope),
    settle(gate_enabled, rigor, has_ui, formal_sync, scope, hook_count, passed_rungs, hook_evidence_ok,
           missing_required_hook_count, layer_a_status, holdout_status),
  }

  // pass: required hook + passing result; fail: failing result; missing: no result; duplicate: two results.
  action record_hook(kind: str, outcome: str): bool = all {
    hook_count < MAX_HOOKS,
    HOOK_KINDS.contains(kind),
    HOOK_OUTCOMES.contains(outcome),
    settle(
      gate_enabled, rigor, has_ui, formal_sync, file_scope, hook_count + 1,
      if (outcome == "pass") passed_rungs.union(Set(kind)) else passed_rungs,
      hook_evidence_ok and (outcome == "pass" or outcome == "missing"),
      missing_required_hook_count + (if (outcome == "missing") 1 else 0),
      layer_a_status, holdout_status,
    ),
  }

  action set_layer_a(status: str): bool = all {
    LAYER_A_STATES.contains(status),
    settle(gate_enabled, rigor, has_ui, formal_sync, file_scope, hook_count, passed_rungs, hook_evidence_ok,
           missing_required_hook_count, status, holdout_status),
  }

  action set_holdouts(status: str): bool = all {
    HOLDOUT_STATES.contains(status),
    settle(gate_enabled, rigor, has_ui, formal_sync, file_scope, hook_count, passed_rungs, hook_evidence_ok,
           missing_required_hook_count, layer_a_status, status),
  }

  action stutter = all {
    gate_enabled' = gate_enabled,
    rigor' = rigor,
    has_ui' = has_ui,
    formal_sync' = formal_sync,
    file_scope' = file_scope,
    hook_count' = hook_count,
    passed_rungs' = passed_rungs,
    hook_evidence_ok' = hook_evidence_ok,
    missing_required_hook_count' = missing_required_hook_count,
    layer_a_status' = layer_a_status,
    holdout_status' = holdout_status,
    active_rungs' = active_rungs,
    fast_path_enabled' = fast_path_enabled,
    diff_mode' = diff_mode,
    blackbox_layer_a_required' = blackbox_layer_a_required,
    blackbox_layer_b_required' = blackbox_layer_b_required,
  }

  // Clean branches steer the simulation into the earned fast path; fault branches explore every escalation.
  action clean_step = any {
    set_gate(true, "standard", false, true),
    set_files("pure_core"),
    record_hook("architecture", "pass"),
    nondet rung = FAST_PATH_RUNGS.oneOf()
    record_hook(rung, "pass"),
    set_layer_a("passed"),
    set_holdouts("all_executable"),
  }

  action fault_step = {
    nondet enable = Set(true, false).oneOf()
    nondet level = RIGORS.oneOf()
    nondet ui_change = Set(true, false).oneOf()
    nondet specs_in_sync = Set(true, false).oneOf()
    nondet scope = FILE_SCOPES.oneOf()
    nondet kind = HOOK_KINDS.oneOf()
    nondet outcome = HOOK_OUTCOMES.oneOf()
    nondet la = LAYER_A_STATES.oneOf()
    nondet ho = HOLDOUT_STATES.oneOf()
    any {
      set_gate(enable, level, ui_change, specs_in_sync),
      set_files(scope),
      record_hook(kind, outcome),
      set_layer_a(la),
      set_holdouts(ho),
    }
  }

  action step = any { clean_step, clean_step, fault_step, stutter }

  val inv_layer_a_always_required = blackbox_layer_a_required
  val inv_valid_diff_mode = Set("fast_path", "full").contains(diff_mode)
  val inv_enabled_mirrors_gate = fast_path_enabled == gate_enabled
  // Spelled out independently of `diff_earned` so a broken `diff_earned` is caught.
  val inv_diff_fast_path_preconditions = diff_mode == "fast_path" implies and {
    gate_enabled, rigor == "standard", not(has_ui), formal_sync, file_scope == "pure_core", hook_evidence_ok,
    missing_required_hook_count == 0, active_rungs.contains("architecture"),
    active_rungs.intersect(FAST_PATH_RUNGS).size() > 0, layer_a_status == "passed",
  }
  val inv_full_forces_layer_b = diff_mode == "full" implies blackbox_layer_b_required
  val inv_skip_layer_b_requires_fast_path_and_executable_holdouts =
    not(blackbox_layer_b_required) implies (diff_mode == "fast_path" and holdout_status == "all_executable")
  val inv_bad_hook_evidence_clears_rungs = not(hook_evidence_ok) implies active_rungs == Set()
  val inv_nonstandard_rigor_full = rigor != "standard" implies (diff_mode == "full" and blackbox_layer_b_required)
  val inv_bad_layer_a_always_full =
    layer_a_status != "passed" implies (diff_mode == "full" and blackbox_layer_b_required)

  val safety_inv = and {
    inv_layer_a_always_required,
    inv_valid_diff_mode,
    inv_enabled_mirrors_gate,
    inv_diff_fast_path_preconditions,
    inv_full_forces_layer_b,
    inv_skip_layer_b_requires_fast_path_and_executable_holdouts,
    inv_bad_hook_evidence_clears_rungs,
    inv_nonstandard_rigor_full,
    inv_bad_layer_a_always_full,
  }

  // Non-vacuity probe (expected to be violated): the simulation really reaches an earned Layer-B skip.
  val never_skips_layer_b = blackbox_layer_b_required
}
