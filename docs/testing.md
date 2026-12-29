# Testing defaults

Use the smallest test that fails when the behavior breaks. Keep a real end-to-end case for each boundary you rely on.

## Set up only what the case needs

- Call the parser or handler in process for setup. Start the real CLI to test startup, worker ancestry, or state across processes.
- Give each case its own writable home, stores and Git state. Use [isolated_hermes_home](../tests/_env.py). Request `stores=True` only for an installed board. Test first use and migrations against the actual starting state, not a warmed database.
- Completing a Card in a new home can load every bundled plugin. For fixture transitions, use `_complete` or scope [_no_plugin_scan()](../tests/_repo_fixtures.py) to the transition. It leaves configured homes alone. Keep real discovery for registration and hook tests.
- For repeated Python starts on unchanged code, use `tests.BYTECODE_DIR` outside both checkouts. Keep separate interpreters and homes. Use [run_fresh](../tests/test_plugin_first_use.py) with `cold=True` for cold starts and when rewriting source in place. Python can still read stale bytecode with `-B`.
- The [SDK trial](hermes-dependencies.md) can isolate tool and hook inputs. A fake service cannot establish native discovery, real approval or storage behavior. Keep the main suite runnable on the pinned Hermes host.

## Wait for the result

Act once. Wait within a bound for the new selection, route, focus or response, then check the result. A selector already present before a click cannot prove the click worked. Report the last state on timeout. Keep the full observation window when the test proves that nothing happened, such as no poll after leaving a page.

## Choose cases that can fail differently

- For each matrix dimension that needs an expensive fixture, name the fault only that fixture can show. If you cannot name one, check the value in a cheaper case or drop it.
- Check pure decisions exhaustively in process, where a case costs little. Keep a representative case for each real boundary, such as Git, a store or a process start.
- Keep every combination whose values interact, persist different state, depend on order or can race. Two values that pass separately can still fail together.
- Before you cut, merge or share cases, show that a representative fault still fails the intended assertion and that the same case passes without the fault. Inject it in a disposable process or copy. Each case must still pass alone with its own state.
- To find what decides an outcome, change one thing at a time. Reword the evidence and keep the facts: the outcome should stay. Then keep the wording and change the deciding fact: the outcome should follow. [The repeated-blocker contrast](../tests/test_repeat_verdict_parity.py) does both.
- For a guarded write, change the decisive evidence after the last read before the write. Compare what was committed, such as Cards, branches and charges, with a run where nothing else differs and the evidence stays put. State the expected result in the test. Do not copy the rule into it.

For example, [the corrected-evidence test](../tests/test_retry_continuation_proof.py) crosses the effect, the corrected field, the recorded form and the caller order. Each combination could store a different Card, branch or charge, so each gets its own stores and Git checkout. It skips the field that only one effect has. [The branch-seeding race](../tests/test_retry_continuation_binding.py) needs one checkout, because its fault is the moment of the commit.

## Review test cost

- Look at the whole file across shards and at the longest target. Profile setup, the action and teardown separately, and count their repeats. A subtest that builds its own fixture pays for setup and teardown each time. Check repeated plugin loads, Python compilation and browser waits before splitting a file.
- Split a target that holds up a shard. Group independent methods when process startup dominates. Keep cases independently runnable. Compare discovered case IDs with the combined shard selection, including repeats, skips and omissions.
- Compare like runs under the same coverage tracer. Check executed lines as well as faults. Report summed target time separately from the slowest shard. A faster run that skipped work is not a speedup.

## Leave shared timings alone

- Adding, editing or repairing tests does not call for new [shard weights](../tools/test_durations.json). The [runner](../tools/run_tests.py) schedules targets without an entry.
- Remove the entry of a target you rename, delete or split. The [runner tests](../tests/test_run_tests.py) name stale entries and the few targets that must have a measurement. If one of those checks fails for your change, add only the entry it requires and tell the owner of any active timing change.
- Recalibrate only when comparable complete runs keep showing the same shard imbalance. One owner does it in a separate Change, using typical times rather than an outlier. Comparable runs share test scope, tracer, worker count and runner type.
- A timing key with several method names measures the entire batch. Count it once, not once per method. After recalibrating, check that the shards still run every intended case exactly once.

## Settle overlap before expensive checks

This applies to new work and repairs. Check before costly builds, suites or reviews, and again before Verify.

- Compare your hunks with the current heads of open Changes and with unpublished work their owners know about. A shared path alone is not a collision. Overlapping hunks are, and so are changes that regenerate the same output, such as `desktop/plugin.js`.
- For a collision, agree the landing order with the active owners. Land the first Change, integrate it into the next and regenerate outputs from their merged sources. Then start the expensive checks.
- Record the head SHA, the overlap found and the landing order in the handoff.
- Verify every new revision afresh, even one that only resolves a conflict. A pass covers only the SHA it ran on.

## Measure the cost of conflicts

Pick a cohort of delivered Changes and include those without conflicts. Read their head history, review and build records, and CI attempt and job timestamps. Divide each total by the number of delivered Changes.

- Count revisions, builds, reviews, CI attempts, wait minutes and job minutes for each cause:
  - conflict only: the revision resolves a conflict and changes nothing else
  - repair or mixed: the revision also changes behavior, tests or guidance
  - same-head repeat: a check ran again on an unchanged SHA
- Charge a repeated check to a conflict only when the records show that cause. Otherwise report the cause as unknown. Report missing data too, never as zero.
- Wait minutes are elapsed time. Job minutes add up all parallel jobs, including the time cancelled jobs ran.
- Compare cohorts with similar Changes and CI setup. A difference between unlike cohorts is not a saving.
