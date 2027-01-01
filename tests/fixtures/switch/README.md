# Old local installations

These are offline inputs for tests/test_switch_safety.py when git history is shallow. Export `git archive v0.5.2` (1dd42ab2001653e820db777133d9358c82c7193e, schema 5) or `git archive origin/main` (5480fdab90c8e347cdb3e08ba05a72a3a08a2971, schema 6) into an empty directory. Use `_old(export, home, *modes)` from that test in a fresh `isolated_hermes_home(fresh=True)` per ZIP. It runs that revision's CLI and test helpers, adds a new local Git project, and uses Hermes to complete Cards. No network forge or manually inserted decisions.

- open: `open` (investigation waiting to run).
- finished: `open`, `finish` (report delivered).
- wait: `wait` (quick change on a local branch, both review Cards passed, not landed).
- matrix: `matrix` with `SWITCH_CASES` set to the table in `test_trail_matrix`. Real CLI starts and completed Build and Design Cards, plus direct calls to each version's `trail.decisions.log_decision` for the table's other receipts. These exercise the storage format, including unknown decisions, not a forge or the old decision UI. The test sets plan approval to ask after loading the home.
- 6-approve: `open`, `finish`, `approve` (main's harness init and approval).

Zip only kanban.db and plugin-data/factonio/{trail.db,repos.json} relative to that home, plus harness_approvals.json there for 6-approve. Use ZIP_DEFLATED. The stored absolute paths refer to discarded throwaway homes. Compare decisions, board state and switch behaviour, not generated IDs, paths or byte-identical fresh runs. With history available the test builds the homes anew and runs the old code again after switch-back.
