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
   Use the policy as it stood at the proposal's base, never one edited to fit the result.
3. Fill `baseline` and `proposed`. The baseline's `head_sha` must be the proposal's `base_sha`.
   Fingerprint `workload`, `fixtures`, `dependencies` and `plan` with any stable text, such as Git object ids.
4. Add each attempt once with its `receipt_id`, its `trigger`, and `run_id` and `run_attempt` when it has them. Number
   `attempt` in the order they ran. A pass without a trigger cannot answer an obligation that names one. Say
   `"context": "side"` only when it really ran with that side's head, base, inputs, runner and policy; otherwise give the
   attempt its own fields. A job or receipt that states another context than its attempt is a contradiction.
   Leave out what you do not record: a Repository, Change, trigger, workflow, scope or context field that is `null` or
   says `unknown`, on an attempt, job or hook, never falls back to another value. Only in a receipt does a `null` base
   mean that it measured none, and a `null` `pr_number` (local) or `branch` (pull request) that it does not apply.
5. Run `report`, and keep the input: the same file always gives the same report.

Where results come from:

- **CI job records.** Copy a GitHub job's `id`, `run_id`, `run_attempt`, `head_sha`, `conclusion`, `created_at`, `started_at`
  and `completed_at` into `jobs`. An `id` stands for one physical job: two runs that claim it prove nothing. Set `name` to
  the obligation's `job`, and `shard` to its `shard`. A run has one `workflow`, `trigger` and `scope`: records of it that
  disagree prove nothing. A rerun may list the jobs it kept from an earlier attempt of the run: they count and cost once,
  in the round that ran them, and earn credit only if that attempt does. Listing an old pass again never replaces newer
  work, says nothing of the retry that lists it, and a listing from another context fills in nothing. A job that only a later attempt lists still belongs to the
  round its `run_attempt` names, with or without a `run_id`: without that round, its context or its workflow, it earns no
  credit, and what that round left open stays open. Without a `run_attempt`, a job that began before the attempt that
  lists it belongs to the earlier round its times fit. One whose times cannot belong to the round it names proves nothing.
- **JUnit XML.** Put the literal XML text in the job's `junit_xml`. Cases match on `classname` and `name`, one by one.
  A `status` or `result` attribute that says a case failed or did not run counts. A case with parameters is shown as
  `case#1`, because a parameter may hold private data. Only a `testcase` directly in a `testsuite` is a result, and one
  with a `flakyFailure`, `rerunFailure` or similar child is not a clean pass. Nor is any clean row in a suite whose
  `failures`, `errors`, `skipped` or `disabled` totals say more than its rows show.
- **Mechanical Verification receipts.** Put the receipt in the attempt's `receipt`. It is always `handoff` evidence, and
  its own Repository, Change, base and result count: for a `change` that is a branch name, a `local` receipt must name
  that `branch`. Jobs beside it keep their own scope, event, workflow, runner and head, and are judged, charged and
  compared as such; one whose `scope` is `null` or not known is never taken for local work. Hook durations explain time
  without measuring a runner. If one runner held the whole session, give the attempt a `runner_id` with `start_ms` and
  `end_ms`.
- **Commands.** Give a job an `exit_code`, with times if you have them.

`coverage` says whether local and CI work is `complete`, `none` or `partial` in the evidence. Missing or unstated work
makes delivery cost partial, and so does `none` beside work of that source. A prior exclusion goes in `policy.rules` with
the policy version, the proposal's base and the recorded `facts` that trigger it; [factonio.json](factonio.json) has two.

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
- A retry that started or ended without job results of its own leaves its checks `unknown`, unless it was cancelled. Jobs
  it only names or lists again are no such results.
- `history` counts the attempts supplied; `retries` also counts those the numbering shows are missing. Without the first
  one, `first_outcome` is `unknown`. `retry_delay_ms` runs from the end of one round to the first trigger of the next.
- `recurring` is the last clean run of the whole owed plan, measured on the very jobs `protection` rests on. `delivery` is
  every observed attempt, reruns included, and equals the sum of the attempts' `runner_ms` when all of it is known.
- A job with `reused_from` was only listed again: its time is charged to that earlier attempt.
  Runs that share a scope and `attempt` number are one round, timed from its first trigger to its last result.
- `runner_ms` adds the time runners were held; `elapsed_ms` is trigger to final result. `delta` is proposal minus baseline,
  and `null` with a `reason` when the two are not comparable. An unknown value is `null`, never zero.
