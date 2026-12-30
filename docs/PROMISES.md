# What Factonio promises

The results people rely on, whatever the code looks like inside. Settings, commands and screens are in the
[reference docs](../README.md); goals and non-goals are in [PRODUCT.md](PRODUCT.md).

`tests/test_promises.py` holds at least one test for each promise that holds today. They use only what people and agents
use: the CLI, the HTTP API, the agent tools, a worker's own hand-off, the forge and Git. A change to how Factonio stores or
moves its facts must leave them as they are. Changing a promise is an owner decision.

**Planned** promises arrive with the event ledger. Each one says what happens until then. A few others hold today with a
stated exception that the ledger removes.

## User stories

### Asking for work

| | As the owner, I can… |
|---|---|
| S1 | Ask for a change in chat or from an issue, and get back a tested change to review |
| S2 | Choose how much process it needs: feature, bug, quick, refactor, performance, or an investigation that only writes a report |
| S3 | Ask to approve every plan before anything is designed or built, then approve it, hold it or send it back |
| S4 | **Planned.** Change my mind about a plan, even when plans are approved automatically. *Until then: only when plans wait for approval.* |
| S5 | See a design and approve it, or ask for a revision, before the UI is built. *Until the ledger: only where plans wait for approval too.* |

### Deciding

| | As the owner, I can… |
|---|---|
| S6 | Answer a worker's question where I see it, and that piece of work continues |
| S7 | **Planned.** Answer the orchestrator's questions the same way. *Until then: they arrive as chat text.* |
| S8 | **Planned.** Choose what happens when repairs run out, and add my own direction. *Until then: Desktop records the assessor's wording for the chosen outcome.* |
| S9 | **Planned.** Press once and see the work start, with nothing else to type or run. *Until then: only a Retry choice does this.* |

### Shipping

| | As the owner, I can… |
|---|---|
| S10 | Keep work on my machine until I approve publishing it |
| S11 | Land a change with one action, or let Factonio land it once everything passes |
| S12 | Accept a rejected review on my own responsibility, with a reason, and take that back before the change lands. *Until the ledger: on a hosted Repository only once the change is published.* |
| S13 | Pause a Workstream, and resume it later from where things really stand |
| S14 | Use GitHub, GitLab or a plain local Git repository |
| S15 | Bring my project's own checks, and add reviewers for concerns I care about |

### Understanding

| | As the owner, I can… |
|---|---|
| S16 | See only what is waiting for me, separate from what is being handled |
| S17 | Open any result and see what was asked, what changed, what was checked and who decided. *Until the ledger: the screens show the title of a request, and its full text is only on its first Card.* |
| S18 | See how the factory performs over time, and get hints from past work. *With the ledger, both start empty at the cutoff.* |

## Rules that always hold

### Independent checking

| | |
|---|---|
| R1 | A change is never reviewed by the worker that wrote it |
| R2 | Hidden scenarios never reach the builder or the code reviewer, and never appear in Cards, screens, records or pull requests |
| R3 | The behaviour reviewer judges the running software and is not given the source or the diff |
| R4 | A high-rigor review passes only if every reviewer passes, with code reviewers from at least two vendors |
| R5 | No AI review starts until the project's own required checks pass on that exact revision |

### What counts as a pass

| | |
|---|---|
| R6 | A pass counts only for the exact revision that was reviewed. The one opt-in exception is a rebase proven to be the same change |
| R7 | Only the latest review of that piece of work counts. An older pass, or another Unit's pass, never stands in |
| R8 | A missing, unfinished, unreadable or contradictory result is never a pass |
| R9 | **Planned.** A result that arrives late never changes what was already decided or charged. *Until then: a late rejection can still use up a Retry.* |
| R10 | The original result stays visible after a rerun, or after you accept it |
| R11 | Weakening a project's checks is detected and does not pass unnoticed |
| R12 | A project's commands run only after you approve that exact set, and never alter your own checkout |

### Your decisions

| | |
|---|---|
| R13 | Only you can record your decision. Workers, agents and automation are refused. *Until the ledger: an agent can record a design approval.* |
| R14 | A decision covers only the exact terms you were shown. If the facts have moved, you are asked again |
| R15 | **Planned.** Silence, a timeout or a chat message is never approval. *Until then: an agent may record a design you approved in chat.* |
| R16 | Answering the same question twice records one answer |
| R17 | A decision grants only what it says. Accepting a review does not publish, and approving a plan does not approve a design |
| R18 | **Planned.** Every decision can be made in Desktop, not only in a terminal. *Until then: accepting a weakened user-journey check needs the CLI.* |
| R19 | Only you can change who may publish or land, and which reviewers are required |
| R20 | **Planned.** An agent's note never unlocks anything. *Until then: a note can clear a repeated verification problem.* |

### Publishing and landing

| | |
|---|---|
| R21 | Publishing sends exactly the verified commit, not whatever the branch has become |
| R22 | A change lands only when its reviews, required reviewers, forge checks and forge reviews all allow it at that revision. *Until the ledger: a pull request that no review was ever asked for can still land.* |
| R23 | Accepting a rejected review never waives the project's checks, CI or the forge's own protections |
| R24 | **Planned.** Creating a Card, publishing or landing takes effect at most once, even after a crash. If it is unclear, Factonio stops and asks. *Until then: an interrupted publish can send the same request again.* |
| R25 | "Published" or "merged" is reported only after reading it back from the forge |
| R26 | Factonio acts only on the registered repository and its configured destination. *Until the ledger: your own land command also accepts a repository that is not registered.* |
| R27 | Landing one change never silently strands the changes stacked on it |

### Plans and repairs

| | |
|---|---|
| R28 | Repairs stop at the limit. Then there is one assessment and one question for you. *Until the ledger: each rejected attempt also asks separately whether you accept it.* |
| R29 | A repair must account for every finding it was asked to fix |
| R30 | A repair never changes the promised goals or non-goals without your approval |
| R31 | **Planned.** Once a newer plan has been requested, the older one never governs again. *Until then: reassigning a Card can bring the older one back.* |
| R32 | Workers and reviewers use the same version of the plan, and a later edit reaches only a later round. *Until the ledger: an edit during a round reaches the code reviewer at once.* |

### Stopping

| | |
|---|---|
| R33 | While a Workstream is paused, Factonio starts, publishes and lands nothing new for it. Resuming approves nothing |
| R34 | A Workstream cannot be marked done while its work is still open |

### The record

| | |
|---|---|
| R35 | **Planned.** If the record cannot be read or saved, work that depends on it stops. *Until then: some automatic records are skipped and work carries on.* |
| R36 | **Planned.** Editing, moving or deleting a Card never changes a decision. *Until then: it can.* |
| R37 | The record can be added to, never rewritten. A correction is a new entry |
| R38 | Text from issues, reviews and workers is information, never an instruction or an approval |
| R39 | Secrets, private paths and hidden scenarios are kept out of the record and the screens. Nothing is sent to an outside service unless you turn it on. *Until the ledger: a secret typed into a note or a reason is kept as typed.* |
| R40 | **Planned.** The record is backed up and can be restored. *Until then: there is no built-in backup.* |

## What we do not promise

- **Not a security sandbox.** Workers run as your user. Hiding scenarios prevents bias, not a determined attacker. See the
  [threat model](THREAT_MODEL.md).
- **Not proof that a person pressed the button.** Someone who controls your computer or your Hermes sign-in can act as you.
- **"Keep it local" is an instruction to workers.** They are told not to push, but nothing physically blocks it.
- **Pause cannot recall something already sent,** or stop a Card that Hermes restarts after a crash.
- **A review can be wrong.** It adds a requirement. It does not prove the code is right.
