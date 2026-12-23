// DELIBERATELY BROKEN variant (mutation_proof: every lane's vendor counts and no role is checked) of the formal model of `verification.aggregate_panel_verdicts` (fail-closed high-rigor panel consensus).
//
// Bounds: <= 4 lanes (a new 2 + 1 or 3 + 1 panel, a historical 2 + 2 one, and every prefix), roles {verify-code,
// verify-behavior, other}, vendors {openai, anthropic, google, unknown}; a lane is either complete
// (`status: "done"` with a pass / reject / inconclusive verdict) or pending (`status: "running"`,
// no verdict) and a pending lane may later resolve. Checked with
// `npx --yes @informalsystems/quint@0.35.0 run --backend typescript --invariant safety_inv`.
module panel_consensus_broken {
  pure val MAX_LANES = 4
  pure val VENDORS = Set("openai", "anthropic", "google", "unknown")
  pure val ROLES = Set("verify-code", "verify-behavior", "other")
  pure val DECIDED = Set("pass", "reject", "inconclusive")

  var lane_count: int
  var completed_count: int
  var pass_count: int
  var reject_count: int
  var inconclusive_count: int
  var pending_count: int
  var known_vendors: Set[str]
  var distinct_vendor_count: int
  var code_count: int
  var behavior_count: int
  var code_vendors: Set[str]
  var consensus: str
  var merge_allowed: bool
  var has_disagreement: bool

  // Rules in code order: reject > inconclusive > pending > pass, which needs Code Checks (`cc`) over >= 2 known vendors
  // (`cvc`), a Behavior Check (`bc`, of any vendor) and no lane of another role.
  pure def consensus_of(r: int, i: int, pend: int, lc: int, cc: int, bc: int, cvc: int): str =
    if (r > 0) "reject"
    else if (i > 0) "inconclusive"
    else if (pend > 0) "pending"
    else if (lc >= 2 and cvc >= 2) "pass"
    else "inconclusive"

  pure def decided_kinds(p: int, r: int, i: int): int =
    (if (p > 0) 1 else 0) + (if (r > 0) 1 else 0) + (if (i > 0) 1 else 0)

  action settle(lc: int, done: int, p: int, r: int, i: int, pend: int, vs: Set[str], cc: int, bc: int, cvs: Set[str]): bool = {
    val c = consensus_of(r, i, pend, lc, cc, bc, vs.size())
    all {
      lane_count' = lc,
      completed_count' = done,
      pass_count' = p,
      reject_count' = r,
      inconclusive_count' = i,
      pending_count' = pend,
      known_vendors' = vs,
      distinct_vendor_count' = vs.size(),
      code_count' = cc,
      behavior_count' = bc,
      code_vendors' = cvs,
      consensus' = c,
      merge_allowed' = (c == "pass"),
      has_disagreement' = decided_kinds(p, r, i) > 1,
    }
  }

  // An empty panel is a degenerate (inconclusive) panel, never a pass.
  action init = settle(0, 0, 0, 0, 0, 0, Set(), 0, 0, Set())

  action add_lane(role: str, vendor: str, status: str, bucket: str): bool = all {
    lane_count < MAX_LANES,
    ROLES.contains(role),
    VENDORS.contains(vendor),
    (status == "done" and DECIDED.contains(bucket)) or (status == "running" and bucket == "pending"),
    val family = if (vendor == "unknown") Set() else Set(vendor)
    val done = if (status == "done") 1 else 0
    settle(
      lane_count + 1,
      completed_count + done,
      pass_count + (if (bucket == "pass") 1 else 0),
      reject_count + (if (bucket == "reject") 1 else 0),
      inconclusive_count + (if (bucket == "inconclusive") 1 else 0),
      pending_count + (if (bucket == "pending") 1 else 0),
      known_vendors.union(family),
      code_count + (if (role == "verify-code") 1 else 0),
      behavior_count + (if (role == "verify-behavior") 1 else 0),
      if (role == "verify-code") code_vendors.union(family) else code_vendors,
    ),
  }

  action resolve_pending_lane(bucket: str): bool = all {
    pending_count > 0,
    DECIDED.contains(bucket),
    settle(
      lane_count,
      completed_count + 1,
      pass_count + (if (bucket == "pass") 1 else 0),
      reject_count + (if (bucket == "reject") 1 else 0),
      inconclusive_count + (if (bucket == "inconclusive") 1 else 0),
      pending_count - 1,
      known_vendors,
      code_count,
      behavior_count,
      code_vendors,
    ),
  }

  action stutter = all {
    lane_count' = lane_count,
    completed_count' = completed_count,
    pass_count' = pass_count,
    reject_count' = reject_count,
    inconclusive_count' = inconclusive_count,
    pending_count' = pending_count,
    known_vendors' = known_vendors,
    distinct_vendor_count' = distinct_vendor_count,
    code_count' = code_count,
    behavior_count' = behavior_count,
    code_vendors' = code_vendors,
    consensus' = consensus,
    merge_allowed' = merge_allowed,
    has_disagreement' = has_disagreement,
  }

  action step = any {
    nondet role = ROLES.oneOf()
    nondet vendor = VENDORS.oneOf()
    nondet verdict = DECIDED.oneOf()
    any {
      add_lane(role, vendor, "done", verdict),
      add_lane(role, vendor, "running", "pending"),
      resolve_pending_lane(verdict),
    },
    stutter,
  }

  val inv_merge_iff_pass = merge_allowed == (consensus == "pass")
  // Behavior is required but never supplies diversity: only the Code Checks' own families count.
  val inv_pass_requires_code_diversity_and_behavior =
    consensus == "pass" implies all {
      code_vendors.size() >= 2,
      behavior_count >= 1,
      code_count + behavior_count == lane_count,
      pass_count == lane_count,
      completed_count == lane_count,
    }
  // The converse: a whole, all-passing panel of either shape does pass, so the rule above is never vacuous.
  val inv_eligible_panel_passes =
    (lane_count > 0 and pass_count == lane_count and code_vendors.size() >= 2 and behavior_count >= 1
      and code_count + behavior_count == lane_count) implies merge_allowed
  val inv_reject_dominates = reject_count > 0 implies consensus == "reject"
  val inv_inconclusive_blocks_merge = inconclusive_count > 0 implies not(merge_allowed)
  val inv_pending_blocks_merge = pending_count > 0 implies not(merge_allowed)
  val inv_counts = all {
    lane_count == pass_count + reject_count + inconclusive_count + pending_count,
    completed_count == pass_count + reject_count + inconclusive_count,
    distinct_vendor_count == known_vendors.size(),
    distinct_vendor_count <= lane_count,
    code_count + behavior_count <= lane_count,
    code_vendors.subseteq(known_vendors),
    code_vendors.size() <= code_count,
  }
  val inv_disagreement_blocks_pass = has_disagreement implies consensus != "pass"

  val safety_inv = all {
    inv_merge_iff_pass,
    inv_pass_requires_code_diversity_and_behavior,
    inv_eligible_panel_passes,
    inv_reject_dominates,
    inv_inconclusive_blocks_merge,
    inv_pending_blocks_merge,
    inv_counts,
    inv_disagreement_blocks_pass,
  }
}
