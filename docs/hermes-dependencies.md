# Native Hermes dependencies

Scope: what Factonio still takes from Hermes outside the public Python SDK, why, how each part fails, and what evidence would let it go. This page records a state. It approves nothing and activates nothing.

**[← Compatibility](compatibility.md)** · [Architecture](ARCHITECTURE.md) · [Migration #770](https://github.com/omnim-ai/factonio/issues/770)

## How the count works

Factonio loads through native `register(ctx)` and is **not SDK compliant**. Hermes's validator, run with `--require-sdk` on Hermes 1.1.0 (`064c0c9d`), reports 98 findings after [#854](https://github.com/omnim-ai/factonio/pull/854): 2 for registration, 56 for runtime imports and 40 for tooling imports.

- [tools/sdk_advisory_baseline.json](../tools/sdk_advisory_baseline.json) is the only reviewed list. It holds each finding and how often it occurs. The tables below only group its files.
- A finding is an import statement, not a call. One `kanban_db` import can serve many calls, so the number does not measure how much of Hermes is used.
- `python3 -m unittest tests.test_native_boundaries -k accounting` compares the source with that list by identity and count, on any host. A removed, repeated or moved import fails, also when the total stays the same. It also checks the tables.
- `HERMES_SDK_CHECKOUT=<checkout> python3 tests/check_kanban_sdk.py`, run with that Hermes's Python, makes the same exact comparison with the validator's own output for the committed package. `tools/sdk_advisory.py` reports that output, but still accepts a reviewed finding that is gone.

When an import goes away, remove its finding from the baseline and correct its row here in the same Change.

## Registration

| Group and files | Findings |
| --- | --- |
| **Native entry point:** `__init__.py` | 2 |

- **Native entry point.** Both findings say one thing: the package exports `register(ctx)`, not an SDK `Plugin`.
  - *Stays because* the SDK trial covers three read tools and three observers, offline. It does not cover hook order and vetoes, the CLI, model slots, skills, the prompt section or automation blueprints. The Hermes that CI pins, `050b618b`, has no SDK.
  - *Fails by* refusing to load when a required registration raises. Model slots, blueprints and the worker observer are optional and are skipped. On an unsupported platform only a CLI that explains the error is registered.
  - *Retired by* one real installation, copied and linked, that keeps the plugin identity, permissions, tools, hook order, vetoes, CLI and stores through discovery, reload, upgrade and rollback. Two live entry points are never an intermediate step.

## Runtime imports

| Group and files | Findings |
| --- | --- |
| **Plugin load:** `src/factonio/__init__.py` | 2 |
| **Board access:** `src/factonio/foundation/store_kanban.py`, `src/factonio/orchestrator/guards.py`, `src/factonio/entrypoints/agent_tools_intervention.py`, `src/factonio/repos/close_archive.py` | 11 |
| **Pause and resume:** `src/factonio/orchestrator/pause.py`, `src/factonio/orchestrator/pause_owner.py`, `src/factonio/orchestrator/pause_resume.py` | 15 |
| **Guarded resume:** `src/factonio/orchestrator/guarded_resume.py` | 2 |
| **Session routing:** `src/factonio/foundation/kanban_subscribe.py` | 4 |
| **Owner consent:** `src/factonio/entrypoints/agent_tools.py` | 6 |
| **Settings and YAML:** `src/factonio/config/config/panel.py`, `src/factonio/config/config/settings.py`, `src/factonio/adapters/stacks/__init__.py` | 5 |
| **Worker identity:** `src/factonio/config/config/workers.py` | 1 |
| **Projects and workspaces:** `src/factonio/repos/registry.py`, `src/factonio/repos/worktree_ownership.py` | 2 |
| **Host facts:** `src/factonio/runtime/decision_host.py` | 1 |
| **Profile setup:** `src/factonio/setup/profile_setup.py` | 7 |

- **Plugin load.** The supported hook names, and the YAML of each skill's header.
  - *Stays because* the observer must know that all three of its hooks exist before it counts anything.
  - *Fails by* leaving the observer off, or registering a skill without its description.
  - *Retired by* the entry point above, together with both [observer gaps](#observer-gaps).
- **Board access.** Finding and opening the board, the write transaction, and creating, editing, commenting on and archiving Cards.
  - *Stays because* a Card and its Decision Trail entry need the original connection, locks and rollback. An SDK event is not a conditional write.
  - *Fails by* raising before the write, or rolling back. A location lookup falls back to Hermes's documented paths. An Archive returns the error with what it had archived. One known limit stays: Hermes can create a board that vanished between the check and the open ([#532](https://github.com/omnim-ai/factonio/issues/532)).
  - *Retired by* the [conditional board write](#conditional-board-writes).
- **Pause and resume.** Holding Cards under a hold Card, releasing them, and naming the board they live on.
  - *Stays because* the hold uses Hermes's own Card links and transitions, on the board the pause recorded.
  - *Fails by* stopping with the Workstream still paused, unless the release had already committed. Later problems are then warnings.
  - *Retired by* the conditional board write, shown for link, unlink, complete, block and unblock with a dispatcher racing them.
- **Guarded resume.** Unblocking exactly the wait that was saved.
  - *Stays because* no public call unblocks a Card only if its board, run and wait are unchanged.
  - *Fails by* refusing any host whose sources differ from a reviewed one (`host_unsupported`), and any replaced board or changed wait.
  - *Retired by* the conditional board write. A new source fingerprint only qualifies another host.
- **Session routing.** Who is calling, which session a new Card notifies, and which session drives it.
  - *Stays because* the SDK trial has shown no durable way to reach the original session.
  - *Fails by* creating the Card without a subscription, or by not waking anyone. The recorded decision stands. An unreadable setting leaves notifications on.
  - *Retired by* the [durable wake](#durable-targeted-wake).
- **Owner consent.** Whether approvals are on, whether the turn is unattended, and whether a human can answer now.
  - *Stays because* these facts decide if an owner tool may ask at all. A session that can be notified is not a human who agreed.
  - *Fails by* refusing. Unreadable approvals, an unknown mode or a failed session read never authorize a call.
  - *Retired by* an [authenticated owner choice](#authenticated-owner-choices).
- **Settings and YAML.** The active configuration, and reading and writing root settings and Stack Packs.
  - *Stays because* settings merge the active profile with the root file, and the panel slot holds a list that Hermes's slot reader drops.
  - *Fails by* using the root file when the active read fails. Without any reader, loading settings raises. Strict readers report an unreadable root file instead of using defaults, and a failed write raises. Stack Packs try two other YAML readers first and then a strict parser of their own.
  - *Retired by* public reads that give both profiles the same precedence, defaults and errors, and a public way to write settings.
- **Worker identity.** The current profile name, as one of several signs of a worker.
  - *Stays because* here an empty name means "not known". Routing asks the same function with another default.
  - *Fails by* leaving the decision to the other signs: the Card, the profile variable, the home directory and the parent processes.
  - *Retired by* a host-provided identity that a worker cannot drop or change, also in a child process.
- **Projects and workspaces.** The Hermes Project of a Repository, and the root of scratch workspaces.
  - *Stays because* worktrees and housekeeping must agree with Hermes about both places.
  - *Fails by* registering the Repository without a Project, or using the documented workspace path.
  - *Retired by* public lookups that return the same Project and root on named boards and after an upgrade.
- **Host facts.** The Hermes version in the decision support report.
  - *Stays because* the report names what this installation supports.
  - *Fails by* reporting no decision support without a version.
  - *Retired by* a public version read on every supported host.
- **Profile setup.** Creating and checking the `factonio` profile.
  - *Stays because* creating a profile is provisioning, not a setting to read.
  - *Fails by* stopping setup with the error.
  - *Retired by* a public provisioning call with the same result on a new, an existing and a partly configured profile.

## Tooling imports

`register(ctx)` loads none of these files. The validator reads them because they ship in the package.

| Group and files | Findings |
| --- | --- |
| **Benchmarks:** `tools/bench_discovery_child.py`, `tools/bench_scope.py`, `tools/bench_scope_seed.py` | 10 |
| **Security and integrity checks:** `tools/check_hermes_security_scan.py`, `tools/check_repo_integrity.py` | 2 |
| **Journey and backend probes:** `tools/journeys/cold_sidebar_probe.py`, `tools/journeys/history_workload.py`, `tools/rail_backend_probe.py` | 22 |
| **Verification fixtures:** `tools/verify_fixture.py`, `tools/verify_fixture_store.py` | 6 |

- **Benchmarks.** They time Hermes's real discovery and load path, and fill a disposable board.
  - *Stays because* a replacement would no longer time what users wait for.
  - *Fails by* recording a failed run, never a timing.
  - *Retired by* public timing of discovery, load and first use that agrees with these numbers on one installation.
- **Security and integrity checks.** Hermes's own install scanner, and a fallback YAML reader.
  - *Stays because* only Hermes decides what its scanner calls safe.
  - *Fails by* exiting with an error when the scanner cannot be loaded or run.
  - *Retired by* a public scanner command with the same verdict on the same committed files.
- **Journey and backend probes.** They write a synthetic history through the board's own functions, in a temporary home.
  - *Stays because* raw rows could describe a board that Hermes never produces.
  - *Fails by* ending the probe without evidence.
  - *Retired by* public test services that produce the same Cards, runs and events on a real board file.
- **Verification fixtures.** A disposable Dashboard with worker authority.
  - *Stays because* it must prove that the real boards stay fenced off.
  - *Fails by* refusing to serve when a store resolves outside its own directory or the fence is missing.
  - *Retired by* a public disposable host that shows the same fence and worker refusals.

## Dependencies outside the count

The validator does not measure these, and they are not part of the 98. Fewer findings do not make them smaller.

| Dependency | Where | How it fails | What would retire it |
| --- | --- | --- | --- |
| Context methods and callbacks: registration, `llm`, `profile_name`, `inject_message`, and the fields of each hook | `src/factonio/__init__.py`, `agent_tools.py`, `summaries/worker.py` | As the entry point. Without `inject_message` nobody is woken | The entry point and the durable wake |
| Host sources read by name: six modules compared with reviewed fingerprints, and a check that `hermes_cli.dashboard_auth` exists | `guarded_resume.py`, `decision_host.py` | Guarded resume refuses. The report names the missing sign-in | The conditional board write, and a public capability read |
| Modules the Dashboard imports early, by name in a loop. The validator also leaves out `dashboard/plugin_api.py` itself | `dashboard/plugin_api.py` | Ignored. Each reader keeps its own fallback | The runtime groups that use them |
| Shared stores: tables and columns of `kanban.db` read directly, `config.yaml`, the profile directories and `plugin-data/` | `foundation/store_kanban.py` and the readers above it | Strict reads report an unreadable store. Guarded resume refuses an unknown schema | The [shared state](#shared-state) proof |
| `HERMES_*` variables that carry the Card, run, board, profile and session | `workers.py`, `store_kanban.py`, `agent_tools.py` | A worker mark alone is enough to refuse owner tools | A host-provided identity, as for worker identity |
| Host sign-in for plugin routes, and `@hermes/plugin-sdk` in the Desktop UI | `dashboard/`, `src/desktop/` | The host refuses the request | Not part of the Python SDK migration |

## Measured on real hosts

`tests/check_sdk_host.py` installs the SDK trial in disposable homes and lets a real Hermes discover, load and call it, once in its own process (`plugins.isolation: in_process`) and once in the plugin host (`host`). It is opt-in and runs in no workflow. The advisory stays on 1.1.0; this check does not change its revision or its result.

| | Hermes 1.1.0 (`064c0c9d`) | Hermes 1.1.1 (`4f198968`) |
| --- | --- | --- |
| The trial runs in Hermes's own process, or in a separate child process of it | shown, by process ID at load and at one hook call | the same |
| Declared by the plugin, and registered by Hermes: three read tools with the reviewed schemas, three hooks, nothing else | both modes | both modes |
| A stale manifest is refused and left as it is; a generated one matches | yes | yes |
| A wrong declaration with a matching manifest of its own | Hermes accepts it, the fixed contract finds it in both modes | the same |
| An added setup callback or redaction pattern | Hermes accepts it and its registrations do not show it; the plugin's own declaration does, in both modes | the same |
| Trial: ordinary and strict validation | 15 checks pass; 1 finding | the same |
| Unmodified package: ordinary and strict validation | 16 checks pass; exactly the 98 reviewed findings | the same |

The switch stays blocked. From this part alone:

- The package registers natively. It has the 98 findings, and `hermes plugins manifest --check` refuses it.
- Hermes's static check does not take `plugin = trial(...)` for an SDK export, although Hermes loads it. That is the trial's one finding.
- The validated trial package holds one Python file, and the strict finding names that file. The Factonio modules it loads from elsewhere still import native Hermes, and the validation reports nothing about them. Hermes does not list what it read, so this is what the package holds and what the result names, not a trace of the validator.

"Declared by the plugin" covers its public properties. For a tool that is the name, toolset, schema, summary, emoji, required environment and default platforms. It leaves out the availability check, which the next part looks at, and the function behind the tool.

### Reads and worker refusals

`--suite reads` puts the trial and then the unmodified package on the same disposable boards and lets Hermes's registry dispatch every call. A second plugin in the same process, `tests/host_witness.py`, reports which domain function a call reached and what it attempted, also when nothing of it remains. Both releases gave the same results.

| | In Hermes's own process | In the plugin host |
| --- | --- | --- |
| Status by session, widening, omitted and explicit `all`, a known and an unknown Verify run | same whole replies as native | the same |
| Panels: split, passed, unfinished, missing. Arenas: open, judged, missing, unreadable | same whole replies as native; nothing recorded, notified or queued | the same |
| Wrong types, extra fields, `record` left out or not `false`, a requested judge or notification | refused before the domain, with no effect; native records, queues or creates a judge for some of them | the same |
| `kanban.db` is not a database | same replies as native: status answers as if the board were empty | the same |
| Worker profile or Kanban run from the start | trial: not offered, and a direct call is refused. Native: not registered | trial: the same. **Native in a Kanban run outside the worker profile: offered and answered** |
| `HERMES_KANBAN_TASK` set after discovery | trial: a direct call is refused at once, but **the tools are still offered** right after the signal. They are gone once the suite has explicitly dropped Hermes's kept results | the same |
| `HERMES_PROFILE=factonio` set after discovery | the same | trial: **still offered and answered** |
| The plugin host is killed | does not apply | a transport failure without effects. Hermes starts another, which answers and refuses as before |

These differences block the switch. None of them is a permission:

- **A late worker profile name is not seen in the plugin host.** Its environment is a copy from when it started. The trial learns of a late Kanban run only because the SDK's `process_role` asks Hermes's own process.
- **Availability lags behind.** Hermes can keep offering a tool for up to 60 seconds after the last successful availability check, even when a new check in that time refuses. An ordinary recheck therefore need not end the offer. The refusal inside the tool does not wait for this, so it must stay.
- **The native package does not see a Kanban run in the plugin host.** Hermes leaves `HERMES_KANBAN_TASK` out of that process, where the package looks for it. This is about the package as it ships, with `plugins.isolation: host`. Factonio's own workers also run in the worker profile, which is seen.

Native restricts workers only when it registers its tools, so a late signal changes nothing for it in either mode. A status read that names a Workstream takes the board's write lock for a moment and rolls back, in the trial as in native. That is Factonio's own health check of the board; nothing is written.

A tool declared without its availability check is offered to a worker, although the call is still refused. The check compares this too.

### Observers, attribution and reasoning

`--suite observers` lets the trial and the unmodified package live through the same events, each with a board and store of its own. The events go through the dispatch that a turn uses. Two more plugins subscribe, one before Factonio and one after it. For each event the report shows separately who was subscribed, whom Hermes called, whether it refused to build the event, what the callback decided, what its observer was offered and what a turn would get back. After each step it shows what the settled store has gained. Both releases gave the same results.

| | In Hermes's own process | In the plugin host |
| --- | --- | --- |
| Turn start with text history | both are called, in order, and return nothing | the same |
| Turn start with `NaN` or bytes in the history | native: called, returns nothing. **Trial: never called, and Hermes blocks the turn** | the same |
| Another plugin refuses the turn, before or after Factonio | the veto stands, and both observers are still called | the same |
| A completed request with a named provider | both count one, with its duration and output | **both are called and count none** |
| The next one with `null` as provider | native counts it. **Trial: never called, counts none, and its run still says complete** | trial: never called. Neither counts |
| No duration, or usage that is no mapping | native counts it, or reports it as lost. **Trial: never called, and neither counted nor lost** | trial: never called. Neither counts |
| Missing, zero or malformed output count | the same: unknown, ambiguous or lost | neither counts |
| Request before its turn start, sent twice, of another run, session, board or Card | the same: no credit, and none twice | neither counts |
| Compaction into a new session, in place, or unexplained | the same: followed, kept or marked as uncertain | neither counts |
| Turn start, compaction or request outside a launch that Hermes labels `kanban` | native counts by the environment. **Trial refuses the event, and does not count what depends on it** | the trial refuses it. Neither counts |
| Delegated child, detached fork, or a process that a child started | no credit. The trial names the reason when Hermes marks them | the trial names the same reasons |

These differences block the switch:

- **The plugin host does not know the worker.** Hermes passes `HERMES_KANBAN_BOARD`, `HERMES_PROFILE` and `HERMES_TENANT` on to it, but not `HERMES_KANBAN_TASK`, `HERMES_KANBAN_RUN_ID` or `HERMES_SESSION_SOURCE`. The SDK still tells the trial the Card, source, session, profile and role. It has no run or board, so it cannot replace the missing evidence. Nothing is attributed, also by the package as it ships, and nothing says that something is missing. This has nothing to do with the events that Hermes refuses to build: those fail in both modes.
- **Hermes refuses events that native takes.** See the [observer gaps](#observer-gaps). A run's own `complete` only covers what reached the observer. The check compares it with the requests that really finished, and that is how the missing one shows.
- **The trial also needs Hermes's launch label.** That is stricter than native on purpose. A switch must first show that every event of a real worker has it.

A plugin without the subscription, an observer that raises and a store that cannot be written each look different in the report. So a missing count is never explained by the wrong one of them. A count belongs to the board, Card and run that the store names, not to a run number. Another Card's run is shown under its own name. If two stored runs cannot be told apart, or one takes the other's place between two looks, that is no evidence.

**Reasoning.** The trial asked Hermes's own model service, offline. For `anthropic/claude-opus-4-6` and `openai-codex/gpt-5.5` it answered with the general list that an invented route gets too. That proves no level. No provider in either release declares levels per model. A disposable provider that does was reported exactly, `low` and `high`, so the way through works in both modes. An empty answer, an unknown level and a failing provider prove nothing, and the same model name on another provider borrows nothing. An unset level stays apart from `none`, which Hermes leaves out of every answer. The questions started no work and changed no file.

**A price lookup.** To price a completed request for an SDK subscriber, Hermes may ask the request's own address for its list of models. With an address in the event it tried to in both releases, before the trial was called. The native observer causes no such attempt. The network was refused, so nothing was sent. The suite therefore leaves the address out of its events. Whether a real turn has made the same lookup by then was not checked.

### Conditional writes

`--suite writes` asks one question: can a saved answer release exactly the wait it was given for, and nothing else? Native runs its own guarded release in the process that Hermes runs plugins in. The SDK is asked what it has for the same. Each side has its own disposable board, filled through public operations. Both releases gave the same results, and both pass Factonio's own check of supported Hermes sources.

The report keeps three things apart: what a call said, what it tried, and what the stores held before and after.

- **The stores.** Before and after each call, a separate process that can only read looks at both stores. It compares every Card, run, event, comment and other table, the ids given out, the schema, the files beside the board and the Decision Trail. An expected change does not hide a second one. Each look must also equal the one before it, from before the first process starts until the last has ended, except for the moves that the fixture itself makes. A case also needs the evidence that was saved for its wait to be there: the block of that run, the run, the answer and the request.
- **During an attempt.** What another client did in the middle of an attempt is read inside the attempt, in the same process, not by the separate reader. If that look fails, the attempt goes on as it would have, and only what needed the look has no evidence.
- **What was tried.** See the second table. A lost reply hides neither this nor a change of the stores.

| Native guarded release | In both modes |
| --- | --- |
| The exact wait | one release and one event, confirmed by that event's number |
| The same evidence again | refused, nothing changes |
| Another Card, run, wait, answer, request or board, one at a time | refused before Hermes opens the board |
| Four attempts at once, all past the checks | one release; the other three find nothing to update |
| Another connection holds the writer for a second, or until the attempt gives up | it waits and releases once; or it is refused, and the next attempt releases |
| After the checks, another client releases the Card, gives it another wait, or it asks again in a newer run | refused. What the other client left stays as it is |
| SQLite refuses the event or the commit after the update | rolled back, and the next attempt releases |
| The reply is lost after the commit | **unknown** to the caller, although the release is stored. A retry is refused and adds nothing |
| The board is missing, or an equal copy takes its place before or after Hermes opens it | refused, and nothing is created |
| The board is removed between the checks and Hermes's open | refused, but **Hermes creates an empty board there** ([#532](https://github.com/omnim-ai/factonio/issues/532)) |

| Public SDK | In both modes |
| --- | --- |
| Services of a running call | no board service. `services.tools.call` can reach Hermes's board tools if the profile has them and the session was given them |
| `kanban_show` on that path | answers, so the path works |
| `kanban_unblock` | takes a Card and the name of a board. A run, a wait, an answer or the identity of the board's file is refused as an unknown parameter |
| `kanban_unblock` without the grant, without the toolset, or in a Kanban run | not available |
| `kanban_unblock` on a Card whose wait was replaced | **releases the later wait.** This Card exists only for that control. Hermes's own release does the same natively |
| An equal copy in the board's place | **releases the Card in the copy** |
| No board at the path, for a release and for a read | **creates an empty board**, then says that it does not know the Card |
| A board name that does not exist | refused, nothing is created |
| Notifications | a reassignment is told, without a wait. **A release is not told at all** |

What a call tried is seen only where the witness runs, in the process of the plugins. There each call of a database method on a connection opened during the examined call is one entry: which connection, file and thread, when it began and ended, whether it failed, and what SQLite asked leave for meanwhile. The entry is made before the call begins, so a callback of the examined code that raises cannot remove it. This is no full account of SQL. A script is one entry, which says how often SQLite asked for the same step and not how many statements there were. Several rows given to one call are one entry too. A write in a form that was not reviewed is shown as such, so its case fails until someone looks. A connection that was opened before the examined call is not followed this way: a write on it shows in the older record of the other suites, and also fails the case, but a callback that raises there could hide it.

| Writes that were tried | In Hermes's own process | In the plugin host |
| --- | --- | --- |
| Native, before Hermes opens the board | the board's lock is taken and rolled back, unless the board is missing or another one is named | the same |
| Native, once Hermes has the board open | the guard's temporary trigger, then the release. If the wait was proved, the Decision Trail's lock is taken within the update. Nothing is written there | the same |
| Hermes's first open of a board file in a process, for native and `kanban_unblock` | create statements for seven tables, and for the indexes where there was no file, an empty transaction and three updates of events. **Also when native then refuses**, because the board was swapped or removed. On a copy the stores do not change | native: the same. SDK: **not observed** |
| Hermes's own release without the guard, natively | an update and an event, committed | the same |
| `kanban_unblock` that releases a Card | the same | **not observed** |
| `kanban_unblock` once more on the same Card | an update that finds no row, committed. The stores do not change | **not observed** |
| `kanban_unblock` with a run, a wait, an answer or a file identity, without the grant, or in a Kanban run | none | **not observed** |
| `kanban_show` of a Card on the board | none | **not observed** |

In the plugin host, Hermes runs its board tools in its own process. So there only the answer and the unchanged stores show that a condition was refused. An attempt that was rolled back would not show.

**The journal mode depends on the machine.** Hermes keeps the board in WAL mode only with a SQLite that does not have the WAL reset bug. With 3.51.2, which Fedora 44 has, it uses DELETE mode and then also reads the page size after each commit. With 3.53.1, which uv's Python 3.14.7 has, it uses WAL. The results are the same in both. The report names the Python, the SQLite and the journal mode of each run. Which mode a connection asks for is left out of the list of writes, and the looks at the stores show it if the board's mode changes.

That a reassignment is told after its commit was read in the code of both releases: `assign_task` notifies once its write transaction has ended. The suite does not measure that order.

These differences block the switch. The SDK has no operation that checks the board, run and wait in the transaction that writes. So the native cases above were not run on the SDK side. The report lists each of them as not run, with the parameters that Hermes refused by name. A call that is denied, that breaks or that is accepted is not taken for such a refusal, and an accepted parameter would not prove that the condition was kept. One Card on the SDK's board needed such a release. No call named it, and it was unchanged at the end. Reading first and then calling `kanban_unblock` would not close the gap, because the wait can change in between.

An empty board is not a release. The report shows a created file apart from any change to a Card.

### What was not measured

The search for kept content covers only what the events of a scenario carry: marked text in a prompt, and in most of them also in a reply and a tool argument. No event has an address or key, so nothing is said about those. Two Cards with one run number, malformed records and events outside their run are controls in the offline tests, not something a real host was made to do.

In `writes`, the competing clients are separate connections in the process that runs the plugins, not separate processes. The failures are a refused statement, a refused commit and a lost return, not a crash. The attempt that gives up on a writer has a shorter wait than a real one. In the plugin host, the SDK's board calls run in Hermes's own process, where only the stores show what they did, and each such case says that its attempts were not observed. What a connection only reads, and the settings that it makes for itself, are left out of the list of writes. Files other than databases and started threads are not compared. That an attempt met the other writer is read from when each call began and ended: it asked for the board after the other connection had it, and got it only after that one began to commit. The answers are synthetic, and nothing here says who may give one. A board restored in place, with the same file and rows, was not tried: native does not detect it.

A veto is shown as what Hermes's dispatch returns. That a turn ends with it was read in Hermes's code, not run. The launch label, child and fork are Hermes's own contexts, entered by the check, and the admission is a row on a disposable board. None of them proves a real dispatch. No worker, model turn, gateway, profile switch inside one process, reload, upgrade or rollback ran. The suite did not time how long Hermes keeps offering a tool after a late signal: it looks at once, and again after it has explicitly dropped Hermes's kept results. The 60 seconds are the rule in Hermes's registry, the same in both releases. A separate control with a simulated clock and a check that first succeeds and then refuses still got the tool offered at 31 seconds, and no longer at 62. In the plugin host, attempts are recorded in that process only; what Hermes's own process does shows only in the compared stores and files. The known Verify run is synthetic work in Factonio's own process-local store.

### Repeat it

On Linux with Git, uv and Python 3.14, from a clean checkout of this Repository:

```bash
H=$(mktemp -d)/hermes SHA=4f19896848cf7d09d934ec99c12f1c2e6c7de6ec  # or 064c0c9df2d1df27a813b5978bcd11fd757dcb2d
git init -q "$H" && git -C "$H" fetch --depth=1 --no-tags https://github.com/NousResearch/hermes-agent.git "$SHA"
git -C "$H" checkout -q --detach FETCH_HEAD && (cd "$H" && uv sync --locked --python 3.14 --group dev)
"$H/.venv/bin/python" -B tests/check_sdk_host.py --hermes "$H" --suite baseline  # about four minutes
"$H/.venv/bin/python" -B tests/check_sdk_host.py --hermes "$H" --suite reads  # about as long
"$H/.venv/bin/python" -B tests/check_sdk_host.py --hermes "$H" --suite observers  # about five minutes
"$H/.venv/bin/python" -B tests/check_sdk_host.py --hermes "$H" --suite writes  # about one minute
```

Only the setup needs the network. The report is one JSON document. `complete` means that everything came out as reviewed, blockers included. `failed` means that something changed, also when other evidence is missing. A trial that Hermes refuses to load, or that no longer imports, is `failed` and shows the reason. `no_result` means that evidence is missing or from other code. When one side of a comparison gives no evidence, the other side is still measured. If that one is wrong the report is `failed`, and shows both. A malformed record of the probe or the witness is missing evidence for the cases that need it and for no others. Paths of the fixture, of both checkouts and of your home appear in the report under names such as `<HOME>`, also in the reason of a failed import. `writes` shows only reviewed texts of a reply or a row. Any other appears as, for example, "an error that was not reviewed". Only the repeat command has the real path of the Hermes checkout, so replace it before you share a report. Ordinary validation, strict validation and the manifest check each have their own result. Each process gets a new home and none of the caller's environment except `PATH`.

## Evidence still missing

Nothing here was tried on a live installation. Each item needs a real host, with the refusals shown beside the success.

### Conditional board writes

Now [measured](#conditional-writes) on both releases, in both modes. Native does all of this except the first item. The public SDK does none of it, so the group stays native. A public operation would have to:

- Open an existing board without ever creating one.
- Check the board, Card, run and wait in the same transaction as the write.
- Show it while the board is replaced, locked or rolled back, and when the call is retried or replayed.

### Durable targeted wake

- Reach the authenticated original session, and only that one, across a restart and a session rotation.
- Deliver one keyed notice once. Refuse a denied, stale or wrong session.
- Prove execution separately. Acceptance by the host is not delivery, and delivery is not a new Build.
- A TUI key, a stored session lineage, a background task or acceptance by the classic CLI proves none of this.

### Authenticated owner choices

- Bind the actor, session, terms and exact target of a choice, and use it once.
- Keep the order of vetoes. Refuse a replay, another target and an expired choice on every supported client.
- A message transport or a tap on a phone is not enough.

### Shared state

- Load, reload and unload one installation, copied and linked, without a second registration.
- Keep one identity, one set of permissions and one view of the stores for the root and worker profiles.
- Show it across a restart, an upgrade and a rollback. A store per profile is not equivalent.

### Observer gaps

Both come from [a comment on #770](https://github.com/omnim-ai/factonio/issues/770#issuecomment-8056294376) and are now [measured](#observers-attribution-and-reasoning) on real hosts, in both modes. They keep the three observer hooks native.

- **A passive observer can stop a turn.** With text history the neutral `turn.before_start` callback runs and changes nothing. With `NaN` or bytes in the history it never runs, and Hermes blocks the turn. The native hook lets all three through.
- **A completed request can go missing.** In both modes the trial is called for a request with a named provider, but never for one with a null provider: Hermes refuses to build that event. The native callback is called for both. Being called is not being counted. In Hermes's own process both paths count the named request, and only native counts the null one. In the plugin host neither path counts either request, because the worker's identity is missing there.

Before a switch, a real host must show that observing alone never blocks a turn. It must also show that a lost completion is never reported as complete coverage. Both need the paired controls above. Inventing a provider or relaxing Hermes's refusal would not count. In the plugin host, Hermes itself must first say which Card, run and board an event belongs to, and refuse it for a child, a fork and a changed run. Copying the missing variables into that process would not count.

An unknown reasoning capability still authorizes nothing. A route needs levels of its own from Hermes, shown beside an invented route that gets none.
