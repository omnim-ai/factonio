# Verification economics examples

Did a Change get cheaper for the same protection? These are complete inputs for the offline, report-only CLI. It runs
no check, writes no file and changes no gate, Retry, approval or test selection. From the checkout:

```sh
export PYTHONPATH=src
python3 -m factonio.entrypoints.commands_economy discover . --json
python3 -m factonio.entrypoints.commands_economy report docs/examples/economy/normal.json --json
python3 -m factonio.entrypoints.commands_economy measure docs/examples/economy/normal.json --json
```

| Input | Shows |
| --- | --- |
| [normal.json](normal.json) | Same protection, runner time +2000 ms, feedback -3000 ms |
| [skipped.json](skipped.json) | The same case count, but one owed case skipped and one missing: no saving |
| [retry.json](retry.json) | A failed and a cancelled attempt before a clean one: delivery and recurring cost differ |
| [command-only.json](command-only.json) | One command without case results or times: limited precision, unknown cost |
| [factonio.json](factonio.json) | Real, frozen hook and CI records of one Factonio Change against what each scope owed |

The first four hold invented numbers. `factonio.json` states its sources in `provenance`; its missing times and
fingerprint differences are left as they are, so it reports gaps instead of a comparison.

## Use your own evidence

1. Run `discover`. It lists declared Harness hooks and CI jobs without running them, and a gap for everything it
   cannot resolve. A project with neither can name its checks with `--command "<existing check>"`; each gets a stable
   name from a digest of its text, which is never shown.
2. Settle the gaps, then copy the owed rows into `policy.obligations`. Set `required`, `scope` and a policy `version`.
   Use the policy as it stood at the proposal's base, never one edited to fit the result. Every row needs a usable
   `source` and `stage`. Leave out a `shard` or `target` that does not apply: a `null` one is refused, as is a case with a
   placeholder for its `name` or `classname`.
3. Fill `baseline` and `proposed`. The baseline's `head_sha` must be the proposal's `base_sha`.
   Fingerprint `workload`, `fixtures`, `dependencies` and `plan` with any stable text, such as Git object ids.
4. Add each attempt with its `receipt_id` and `trigger`, and number `attempt` in the order they ran. One attempt is one
   context: one Repository, Change, head, `scope`, `workflow` and `trigger`. Its receipt, hooks and jobs may repeat that
   context but not contradict it: one part that does makes the whole attempt unusable, so give CI work an attempt of its
   own. Say `"context": "side"` only when it really ran with that side's head, base, inputs, runner and policy; otherwise
   state its own.
   - **Several attempts on a side, or a job listed by more than one:** every attempt and every job, cancelled and not-run
     ones too, needs an integer `run_id` (1 to 9223372036854775807) and `run_attempt` (1 to 999999999). Nothing missing is
     worked out from order, times or other records. See [retry.json](retry.json).
   - **One first attempt, or one local receipt of hooks beside one first CI run:** no run pair is needed. A label such as
     `run-100` will do there, and only there. An `attempt` or `run_attempt` above 1 is a retry and needs the pair, even alone.
   - Leave out what you do not record. A context or run field, a `receipt_id`, a job's `id`, `shard` or `target`, a
     `runner_id`, the `trigger` among a side's `facts`, or an obligation's `trigger`, that is `null`, malformed, invisible
     or a placeholder (`unknown`, `<none>`, `n/a`, `missing`) is refused, never replaced by another value. Every job and
     hook needs a `name`. Only in a receipt may `base_sha` be `null` (none was measured) and the name its target does not
     use (`pr_number` for the selected local branch, `branch` for a pull request). `pr_number` is always a positive
     integer.
   - A side may state the context, `run_id` and `run_attempt` of its attempts, and the input those of its proposal. They are
     held to the same rules, must agree with the selected Change and with every attempt, and number no attempt.

   An attempt that fails one of these checks is reported with its reasons but counts as nobody's failure or cost, and that
   report compares nothing: protection is `insufficient_evidence` and every `delta` is `null`, whatever ran later. Correct
   the record; do not drop it. The same holds for work that both sides claim, and for one job `id` under two names.
5. Run `report`, and keep the input: the same file always gives the same report.

Where results come from:

- **CI job records.** Copy a GitHub job's `id`, `run_id`, `run_attempt`, `head_sha`, `conclusion`, `created_at`,
  `started_at` and `completed_at` into `jobs`. An `id` stands for one physical job. Set `name` to the obligation's `job`,
  and `shard` to its `shard`. A job with the `run_attempt` of its attempt is that attempt's own work. One with an earlier
  `run_attempt` only points to the job that round ran, which must be there too: it counts and costs once, in that round,
  and the attempt that lists it gains no result, time or context from it. A pointer that disagrees with its original or
  with another pointer to it, a later round or a missing original proves nothing, and nor does a job that does not fit the
  time of its round.
- **JUnit XML.** Put the literal XML text in the job's `junit_xml`. Cases match on `classname` and `name`, one by one.
  A `status` or `result` attribute that says a case failed or did not run counts. A case with parameters is shown as
  `case#1`, because a parameter may hold private data. Only a `testcase` directly in a `testsuite` is a result, and one
  with a `flakyFailure`, `rerunFailure` or similar child is not a clean pass. Nor is any clean row in a suite whose
  `failures`, `errors`, `skipped` or `disabled` totals say more than its rows show.
- **Mechanical Verification receipts.** Put the receipt in the attempt's `receipt`. It is always `handoff` evidence, and
  its own Repository, Change, base and result count: a `local` receipt must name the `branch` that is the `change`, and
  proves nothing for a numbered one, whatever `pr_number` it states. A pass in `optional_hook_results`, with
  `optional: true` or of another `kind` is no pass of a required check, and one with a `shard` or `target` is of that part only.
  `mechanical_checks` that failed or did not run take the receipt's pass away. Hook times explain, and show that a hook
  ran, without measuring a runner. If one runner held the whole session, give the attempt a `runner_id` with `start_ms`
  and `end_ms`.
- **Commands.** Give a job an `exit_code`, with times if you have them.

`coverage` says whether local and CI work is `complete`, `none` or `partial` in the evidence. Missing or unstated work
makes delivery cost partial, and so does `none` beside work of that source. A prior exclusion goes in `policy.rules` with
the policy version, the proposal's base and the recorded `facts` that trigger it. A `trigger` among the facts must be that
of the side's own attempts at its head, with or without a rule; [factonio.json](factonio.json) has two.

`policy.limits` is empty by default. A row such as
`{"view": "recurring", "metric": "runner_ms", "ceiling_ms": 13000, "allowance_ms": 1000}` is shown beside the result, and
crossing it changes nothing else.

## Reading a report

- `protection` is `intact`, `failed` or `insufficient_evidence`; `cause` and `next_action` say why and what to do.
- `attempts[].findings` and `history` keep what each attempt did not pass, even after a clean rerun or under a green job.
- A finding under several checks, such as `a+b`, is one result that may answer any of them: the run does not say which
  event it was for, or the job has no usable name. It settles none of them.
- An obligation whose head version asks for more under the same `id` gets a second row, `<id>:added`, for the new part
  (`<id>:added2` if that id is taken). A prior exclusion covers it only for the same job, stage and trigger.
  The same job at a new stage stays `unknown` there: no record says which stage a run was for. For the same reason one
  job cannot pass two obligations of different stages.
- A retry that started or ended without a passed or failed job of its own leaves its checks `unknown`, unless it was
  cancelled. Jobs it only names, lists again, stopped or never ran are no such results. A `not_run` attempt or job with a
  time or case of its own did run, and neither another record nor a later round settles what came of it.
- `history` counts the attempts supplied; `retries` also counts those the numbering shows are missing. Without the first
  one, `first_outcome` is `unknown`. A failed job or case that no obligation names counts too, flaky and quarantined ones
  as well, unless the prior policy calls the job optional. `retry_delay_ms` runs from the end of one round to the first
  trigger of the next.
- `recurring` is the last clean round that ran the whole owed plan, measured on the very jobs `protection` rests on.
  Checks that several rounds settled between them give no recurring value. It compares only the same jobs of the same
  `workflow` and `trigger`, each run as often, even where no obligation names those. `delivery` is every observed attempt,
  reruns included, and equals the sum of the attempts' `runner_ms` when all of it is known.
- A job with `reused_from` was only listed again: its time is charged to that earlier attempt.
  Runs that share a scope and `attempt` number are one round, timed from its first trigger to its last result.
- `runner_ms` adds the time runners were held; `elapsed_ms` is trigger to final result. `delta` is proposal minus baseline,
  and `null` with a `reason` when the two are not comparable. An unknown value is `null`, never zero.
