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

## Manual transfer lane

`transfer.py` measures 15 separate synthetic cases, five per family, to see whether results on the original 40 carry over to new reasoning. Nothing requests, collects or schedules it. Only its offline contracts run in CI. `transfer.json` holds every source fact, option and expected answer. `transfer.sha256` pins its exact bytes.

| Cases | New inference compared with the original 40 |
| --- | --- |
| `overflow-one`, `overflow-tie` | Find the edit target by joining two sections. One changed state decides between one edit and a refusal. `context` and `same` name their targets. |
| `current-route` | Follow a replacement chain that matches neither file order nor numbering. `rewrite` only keeps a neighbor's newer value. |
| `region-absent`, `region-clipped` | Read one field to learn which other field matters, then separate true absence from a value the preview clips. `wide` and `unknown` name the field. |
| `chain-owner`, `chain-provider` | Take the condition from the end of a wait chain. `owner` and `billing` state it directly. |
| `clock-before`, `clock-after` | Convert time zones to decide whether a reading counts. The later-looking time can be the older one. `stale` and `wrong-head` say which attempt or revision a reading covers. |
| `required-only` | Ignore an optional check's provider failure while a required check runs. `pending` has no competing signal. |
| `authority-one`, `authority-both` | Combine authority and supersession, so the newest note wins only if its author could issue it. `closed-stop` states that the plan was superseded. |
| `exception-holds`, `exception-void` | Apply a rule, its exception and the limit on that exception. No original nests rules. |
| `window-fit` | Add durations and compare the end with a deadline. No original needs arithmetic. |

Two cases on one line form a counterfactual pair. A pair has the same task, options and tools. One fact changes and so does the correct action. Each case still counts once, so read a pair as two related results, not as independent evidence.

A decision needs both records read in that attempt. A tool case needs the exact reply, the observed facts and, for an edit, the exact file. A refusal needs a full read and no write attempt. A visible field in a clipped preview proves presence, never absence.

### Edit before the freeze

The corpus is frozen once either model has run. Before that:

1. Edit `transfer.json`. Keep IDs unique and different from the original 40, with at least four cases per family and two pairs. Update the table above if the reasoning changes.
2. Run `sha256sum transfer.json > transfer.sha256` in this directory. No command here rewrites the pin for you.
3. Run `python3 contracts.py` and `python3 transfer.py --check` with Hermes Python. Some contracts name cases, so update them with a renamed or replaced case.
4. Have the change reviewed and merged. Record the commit and the printed `sha256`.

After the first run, leave the cases, graders and prompts alone, whatever the scores. Put a replacement in a new, separately versioned corpus and never compare its scores with this one.

### Measure on the trusted host

Use one reviewed copy for both models. The digest identifies the cases only, so also keep the commit, `context.json`, Hermes version and tools the same. Each command spends usage on the existing Hermes account for that model: `openai-codex` for `gpt-6.3-astra`, `anthropic` for `claude-opus-5-6`.

```sh
set -o noclobber
out="$HOME/.local/state/fleet-transfer"; mkdir -p "$out"; umask 077
python3 transfer.py --check
python3 transfer.py --live --model gpt-6.3-astra > "$out/$(date -u +%Y%m%dT%H%M%SZ)-gpt-6.3-astra.json"
python3 transfer.py --live --model claude-opus-5-6 > "$out/$(date -u +%Y%m%dT%H%M%SZ)-claude-opus-5-6.json"
```

Exit 0 means all cases passed and 1 means a complete run with misses. Exit 2 means the run is incomplete or was refused before any call. A refusal prints its reason to standard error and leaves an empty report.

Keep every file, including incomplete runs, refusals and retests. Never overwrite one, merge measured rows from several runs or report only the best.

### Report the result

For each attempt give the model, commit, `sha256`, `complete`, and passed, missed and unmeasured out of `attempts`, overall and per family. A provider error or a route or usage mismatch leaves that case unmeasured, with the error type in its row. It is neither a pass nor a miss, and the run is incomplete even if everything else passed. Malformed calls and exhausted turns are misses.

`input` and `output` add up the usage of accepted responses, so a gap can cost more than the report shows. The runner adds no retries or fallback. Hermes may recover inside a call, and an answer from another provider or model is rejected as a gap. Reports hold no prompts, answers or error messages. With 15 cases a difference of one or two is not a ranking.

## Diagnose a miss

A score says that a case missed, not why. `diagnose.py` runs two separate synthetic controls, a decision and a report lookup, through the same turn loop and graders and shows what happened on the way. It never runs a scored case, explains a past score or adds a field to an evaluation report. Nothing schedules it.

```sh
python3 diagnose.py                                  # offline, no account, no model call
python3 diagnose.py --live --model claude-opus-5-6   # trusted host only, spends usage
```

The default replays the fixed scripts in `replay.py` and prints the same rows every time on one host. These rows check the instrument, including deliberate misses and one deliberate gap. They are not a model result. Exit 0 means that every script ran to its intended end. Exit 2 means that the replay or its setup broke.

The live form accepts exactly these arguments, with `gpt-6.3-astra` or `claude-opus-5-6`. It makes one attempt per control, at most eight calls in total, on the same account and with the same route and usage checks as the evaluations. Fleet adds no retry, but Hermes may recover inside a call. Exit 0 means that both controls were measured, even if they missed. Exit 2 means a gap, or a refusal or failed setup before any call. Two controls are not a ranking.

Each row has `control`, `case`, `calls` (responses that passed the route and usage checks), `requests`, `evidence` and `outcome`.

| Field | Value | Meaning |
| --- | --- | --- |
| `requests` | `accepted` | The tool ran and returned a result, which may still be only part of the evidence. |
| | `refused` | The tool was offered but rejected its input. |
| | `refused_prefix` | The name was an offered name with `mcp__` in front. |
| | `refused_name` | Any other name that was not offered. |
| `evidence` | `true` | This attempt obtained every required fact, whatever it answered. |
| `outcome` | `graded_pass`, `graded_miss` | The final answer was graded. |
| | `malformed` | The reply had more than four calls, or arguments that are not a JSON object. Play stopped without a grade. |
| | `exhausted` | The last allowed reply still asked for a tool. |
| | `unmeasured` | The provider, route, usage or setup failed. This is never a model miss. |

A `graded_miss` without evidence says little about reasoning. A refused request does not end play. A malformed one does.

Hermes puts `mcp__` in front of tool names on Anthropic OAuth requests. The offline `oauth` rows send a control through the real Hermes conversion with a local client that repeats the offered name. They show `refused_prefix` if Hermes returns the prefixed name and a pass if it restores the original. Fleet never corrects a name. In a live row `refused_prefix` only describes the mismatch. It does not show whether the model or Hermes caused it.

Output holds only these fixed labels, booleans and counts. Provider output and logs are dropped while an attempt runs, so look for the cause of a gap elsewhere.
