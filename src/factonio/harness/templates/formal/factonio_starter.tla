---- MODULE factonio_starter ----
\* Factonio formal starter: a three-phase job state machine (idle -> running -> done), the TLA+ twin of the Quint
\* starter. Rename the variables and actions to your system's boundary events and mirror every change in
\* factonio_starter_tla_trace.json (`state_vars`, `event_actions`): trace replay applies `Init`, then each event's
\* action (`start`, `finish(ok)`, `reset`) with its recorded args, and matches the recorded state.
\* Model check (exhaustive, `Spec` with `safety_inv` and `Progress`) and replay the demo trace:
\*   hermes factonio harness verify-model . --config .factonio/formal/factonio_starter_tla_trace.json
\*   hermes factonio harness verify-trace . --config .factonio/formal/factonio_starter_tla_trace.json \
\*     --trace .factonio/formal/factonio_starter_demo.jsonl
\* Both need `java` on PATH and FACTONIO_TLA2TOOLS_JAR set to the absolute path of tla2tools.jar.
EXTENDS Naturals

VARIABLES phase, started, completed

vars == <<phase, started, completed>>

\* Exploration bound of the exhaustive check only (`Next`); replayed traces may start any number of times.
MaxStarts == 3

Init == phase = "idle" /\ started = 0 /\ completed = 0

start ==
    /\ phase = "idle"
    /\ phase' = "running" /\ started' = started + 1 /\ UNCHANGED completed

finish(ok) ==
    /\ phase = "running"
    /\ phase' = IF ok THEN "done" ELSE "idle"
    /\ completed' = IF ok THEN completed + 1 ELSE completed
    /\ UNCHANGED started

reset == phase = "done" /\ phase' = "idle" /\ UNCHANGED <<started, completed>>

\* Once the bound is reached and the job is idle again, the model idles forever (an explicit end, not a deadlock).
bounded == phase = "idle" /\ started >= MaxStarts /\ UNCHANGED vars

Next ==
    \/ started < MaxStarts /\ start
    \/ \E ok \in BOOLEAN : finish(ok)
    \/ reset
    \/ bounded

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

safety_inv ==
    /\ phase \in {"idle", "running", "done"}
    /\ completed <= started
    /\ phase = "running" => started > completed

\* Liveness: every started run eventually finishes.
Progress == phase = "running" ~> phase /= "running"
====
