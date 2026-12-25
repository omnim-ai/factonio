# Factonio goals and non-goals

Factonio is a software factory for Hermes Agent. It turns a request into a code change, gathers independent evidence about the result and applies the owner's rules for publication and landing.

Use these principles to decide whether a feature belongs in Factonio. The [pipeline guide](pipeline.md) describes what ships today.

## Goals

- **Make the result reviewable.** Show what the user asked for, what changed and which checks ran. When work stops, explain what needs a decision and who can make it.
- **Keep verification independent.** The agent that wrote the code cannot certify its own work. Preserve the Information Barrier: Build and Code Check cannot see hidden scenarios, and Behavior Check judges the running software without reading the diff or source.
- **Give owners control over autonomy.** The owner sets delivery policy for the Repository. Publishing pushes a branch and opens a pull or merge request. Landing merges the Change into its target branch. Let the owner require approval for one and automate the other. An owner decision needs an explicit choice on a supported surface, bound to the exact terms shown; an agent's request is a proposal, never consent, and each surface reports what it supports today (`decision_support`).
- **Decide where you work.** Every new owner decision or approval ships with a direct Desktop control: a served `ActionV2` posted through the shared owner write boundary. A terminal command, copied link or Dashboard page may exist beside it, never instead of it. An exception needs its reason documented with the feature. `decision_support` reports the decision-host protocol and never excuses a missing control. [How to add one](ARCHITECTURE.md#direct-owner-decisions-in-desktop).
- **Fit the Repository.** Use its tools and conventions. Prefer a small extension to an existing Phase over a new workflow that every project must learn.
- **Make decisions traceable.** Tie evidence to the Change and revision it covers. Keep the original result visible after a rerun. Only the owner can [countersign](cli-and-tools.md) a rejected or inconclusive AI review for a specific revision. That decision leaves Mechanical Verification, CI and other Merge Gate requirements in force.

## Non-goals

- **A general workflow editor.** Support useful choices within software delivery. Leave arbitrary graphs of agents, commands and conditions to general automation tools.
- **A replacement for project infrastructure.** The Repository decides how to run its tests or start its application. Factonio needs the result and the revision it describes. The forge still enforces its own branch protections.
- **A shortcut around required checks.** An extension can add a requirement or supply evidence. It cannot waive another requirement, grant itself approval or turn a missing result into a pass.

## Outcomes over methods

The factory owns guarantees. Agents choose methods. The Repository owns its conventions. The owner makes decisions. A mandated method is justified only when it protects a named guarantee.

Test any proposal, skill, prompt, Card or review rubric with three questions:

1. Would an equally valid alternative pass?
2. Would following every step while missing the outcome fail?
3. What does each mandated method protect?

Sound guidance answers yes, yes, and names the guarantee. Otherwise, state the outcome, make the method optional or remove it.

After a failure, prefer stronger acceptance evidence plus a regression example over a new universal instruction.

## Evaluate a proposal

Start with the decision the feature helps someone make. Identify what varies between projects and what Factonio must still guarantee if the extension fails.

For example, consider a request to start a web server before the owner approves publication. The owner of a library might need an API comparison at the same point. Both need to inspect the proposed revision. A way to present review material would serve both. A built-in rule for allocating a database per branch would belong in the web project.

If the proposal changes who can publish or land a Change, explain how the [Merge Gate](pipeline.md#retries-and-the-merge-gate) and [trust boundaries](THREAT_MODEL.md#trust-boundaries) still hold.
