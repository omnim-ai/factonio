// Factonio formal starter: a three-phase job state machine (idle -> running -> done).
// Rename the vars and actions to your system's boundary events, keep `stutter` (trace replay pads with it) and
// mirror every change in factonio_starter_trace.json (`state_vars`, `event_actions`).
// Model check: npx --yes @informalsystems/quint@0.35.0 run --backend typescript --max-samples 500 --max-steps 8 \
//   --seed 42 --invariant safety_inv .factonio/formal/factonio_starter.qnt
module factonio_starter {
  var phase: str
  var started: int
  var completed: int

  action init = all { phase' = "idle", started' = 0, completed' = 0 }

  action start = all {
    phase == "idle",
    phase' = "running", started' = started + 1, completed' = completed,
  }

  action finish(ok: bool): bool = all {
    phase == "running",
    phase' = if (ok) "done" else "idle", started' = started,
    completed' = if (ok) completed + 1 else completed,
  }

  action reset = all { phase == "done", phase' = "idle", started' = started, completed' = completed }

  action stutter = all { phase' = phase, started' = started, completed' = completed }

  action step = {
    nondet ok = Set(true, false).oneOf()
    any { start, finish(ok), reset }
  }

  val safety_inv = all {
    Set("idle", "running", "done").contains(phase),
    completed <= started,
    phase == "running" implies started > completed,
  }
}
