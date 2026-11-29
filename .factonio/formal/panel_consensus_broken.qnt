// DELIBERATELY BROKEN variant (mutation_proof) of the formal model of `verification.aggregate_panel_verdicts` (fail-closed high-rigor panel consensus).
//
// Bounds: <= 4 lanes, vendors {openai, anthropic, google, unknown}; a lane is either complete
// (`status: "done"` with a pass / reject / inconclusive verdict) or pending (`status: "running"`,
// no verdict) and a pending lane may later resolve. Checked with
// `npx --yes @informalsystems/quint@0.35.0 run --backend typescript --invariant safety_inv`.
module panel_consensus_broken {
  pure val MAX_LANES = 4
  pure val VENDORS = Set("openai", "anthropic", "google", "unknown")
  pure val DECIDED = Set("pass", "reject", "inconclusive")

  var lane_count: int
  var completed_count: int
  var pass_count: int
  var reject_count: int
  var inconclusive_count: int
  var pending_count: int
  var known_vendors: Set[str]
  var distinct_vendor_count: int
  var consensus: str
  var merge_allowed: bool
  var has_disagreement: bool

  // Rules in code order: reject > inconclusive > pending > (>= 2 lanes over >= 2 known vendors) pass.
  pure def consensus_of(p: int, r: int, i: int, pend: int, lc: int, vc: int): str =
    if (r > 0) "reject"
    else if (i > 0) "inconclusive"
    else if (pend > 0) "pending"
    else if (lc >= 1 and vc >= 1) "pass"
    else "inconclusive"

  pure def decided_kinds(p: int, r: int, i: int): int =
    (if (p > 0) 1 else 0) + (if (r > 0) 1 else 0) + (if (i > 0) 1 else 0)

  action settle(lc: int, cc: int, p: int, r: int, i: int, pend: int, vs: Set[str]): bool = {
    val c = consensus_of(p, r, i, pend, lc, vs.size())
    all {
      lane_count' = lc,
      completed_count' = cc,
      pass_count' = p,
      reject_count' = r,
      inconclusive_count' = i,
      pending_count' = pend,
      known_vendors' = vs,
      distinct_vendor_count' = vs.size(),
      consensus' = c,
      merge_allowed' = (c == "pass"),
      has_disagreement' = decided_kinds(p, r, i) > 1,
    }
  }

  // An empty panel is a degenerate (inconclusive) panel, never a pass.
  action init = settle(0, 0, 0, 0, 0, 0, Set())

  action add_lane(vendor: str, status: str, bucket: str): bool = all {
    lane_count < MAX_LANES,
    VENDORS.contains(vendor),
    (status == "done" and DECIDED.contains(bucket)) or (status == "running" and bucket == "pending"),
    val vs = if (vendor == "unknown") known_vendors else known_vendors.union(Set(vendor))
    val done = if (status == "done") 1 else 0
    settle(
      lane_count + 1,
      completed_count + done,
      pass_count + (if (bucket == "pass") 1 else 0),
      reject_count + (if (bucket == "reject") 1 else 0),
      inconclusive_count + (if (bucket == "inconclusive") 1 else 0),
      pending_count + (if (bucket == "pending") 1 else 0),
      vs,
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
    consensus' = consensus,
    merge_allowed' = merge_allowed,
    has_disagreement' = has_disagreement,
  }

  action step = any {
    nondet vendor = VENDORS.oneOf()
    nondet verdict = DECIDED.oneOf()
    any {
      add_lane(vendor, "done", verdict),
      add_lane(vendor, "running", "pending"),
      resolve_pending_lane(verdict),
    },
    stutter,
  }

  val inv_merge_iff_pass = merge_allowed == (consensus == "pass")
  val inv_pass_requires_diversity =
    consensus == "pass" implies (lane_count >= 2 and distinct_vendor_count >= 2 and completed_count == lane_count)
  val inv_reject_dominates = reject_count > 0 implies consensus == "reject"
  val inv_inconclusive_blocks_merge = inconclusive_count > 0 implies not(merge_allowed)
  val inv_pending_blocks_merge = pending_count > 0 implies not(merge_allowed)
  val inv_counts = all {
    lane_count == pass_count + reject_count + inconclusive_count + pending_count,
    completed_count == pass_count + reject_count + inconclusive_count,
    distinct_vendor_count == known_vendors.size(),
    distinct_vendor_count <= lane_count,
  }
  val inv_disagreement_blocks_pass = has_disagreement implies consensus != "pass"

  val safety_inv = all {
    inv_merge_iff_pass,
    inv_pass_requires_diversity,
    inv_reject_dominates,
    inv_inconclusive_blocks_merge,
    inv_pending_blocks_merge,
    inv_counts,
    inv_disagreement_blocks_pass,
  }
}
