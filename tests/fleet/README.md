# Fleet checks

The first Hermes test shard runs `contracts.py` on every non-draft CI run. A failed or skipped contract fails the shard and the required **CI passed** check. It uses the pinned Hermes checkout, the GitHub CLI and this checkout's Factonio sources, not a model account. Existing Retry and handoff tests stay in their normal shards.

Two advisory evaluations run separately. A tooling, skill or prompt PR requests six cases. Full verification on main, including the Release workflow, requests all 40. Neither request affects merge or publication. The Actions artifact is a request, never evidence of a pass. A missing result is unverified.

## Trusted host

Keep a reviewed copy of this directory outside PR worktrees. Run the following command periodically from that copy with Hermes Python, `gh` read access and the configured `openai-codex` account. Only one host should consume requests. No model credentials belong in Actions.

```sh
python3 collect.py --state "$HOME/.local/state/fleet-evals"
```

Use `--sha` with a full commit ID to limit a run. The collector checks the names of unexpired `fleet-smoke` and `fleet-full` artifacts for this repository. Actions uploads a constant marker in `fleet.txt`. The collector never downloads the artifact or sends its contents to a model. It skips forks and full runs outside main. Refresh the trusted copy after reviewing runner or case changes. Do not use a branch that updates automatically.

The collector fetches the verified run head from `https://github.com/omnim-ai/factonio.git` into a fresh temporary bare Git repository without credentials or a checkout. For smoke it requires one associated PR with a matching head and valid base SHA. It rechecks changed paths and samples additions against the merge base using the same path filter as Actions. Within `tests/fleet/`, only `context.json` triggers smoke. This keeps the answer keys and grading code out of the sample. Deletions and binary changes may contribute no added text. If the merge base is unavailable within 64 commits of history per tip, collection fails closed. Full runs need only the head. Empty, whitespace-only or over-4,000-character samples fail before reservation, so a later valid request for that head can still run.

The local `<lane>-<sha>.json` contains the run and artifact IDs, case outcomes, elapsed seconds and reported token counts. A collector exit of zero only means collection succeeded. Check `complete` and compare `passed` with `attempts`. An interrupted reservation or provider error is inconclusive. The collector never spends twice for the same lane and SHA in one state directory. Use a separate directory for an intentional retest and keep the original evidence. Requests expire after seven days.

## What the score measures

Edit `context.json` for the system prompt, example skill and experimental tool switches. `cases.json` covers tool tasks, `waits.json` covers status classification and `decisions.json` requires reading both evidence records before choosing a recommendation. All inputs are synthetic. Never add conversations or private project data.

`route`, `reason`, `owner` and `spent` also receive a bounded public context sample from the tested head. The sample includes AGENTS.md, optional CLAUDE.md and a short excerpt of added guidance or tool code. Full runs use the orchestrator introduction instead of a diff. The other cases are stable controls. The model uses the trusted fixture tools, not arbitrary tools from a branch. Reference packaging and scalar lookup are experiments, not installed fixes. Contracts separately read real bundled references and compare required arguments with the repository's tool specifications.

To run without the queue, pass a reviewed, nonblank public text file of up to 4,000 characters to `python3 live.py smoke sample.txt` or `python3 live.py full sample.txt`. This sends the sample to the model. The runner exits 0 for all passes, 1 for misses and 2 for incomplete measurement. It never dispatches a real Workstream, recovery or release.
