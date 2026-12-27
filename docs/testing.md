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

## Review test cost

- Look at the whole file across shards and at the longest target. Profile setup, the action and teardown separately. Check repeated plugin loads, Python compilation and browser waits before splitting a file.
- Split a target that holds up a shard. Group independent methods when process startup dominates. Keep cases independently runnable. Compare discovered case IDs with the combined shard selection, including repeats, skips and omissions.
- Compare like runs under the same coverage tracer. Check executed lines and show that a representative fault still fails the test. Report summed target time separately from the slowest shard. A faster run that skipped work is not a speedup.
- Refresh [shard weights](../tools/test_durations.json) from complete CI runs after the change. Use typical times across runs, not a single outlier. A timing key with several method names measures the entire batch, not each method. Check the [runner](../tools/run_tests.py) still schedules every intended case exactly once.
