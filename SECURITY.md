# Security Policy

## Reporting a vulnerability

Please report security vulnerabilities privately through GitHub's **[Report a vulnerability](https://github.com/omnim-ai/factonio/security/advisories/new)** form on this Repository rather than opening a public issue or pull request.

Include:

- A description of the vulnerability and the affected component
- Steps to reproduce or a minimal proof of concept
- Impact assessment (e.g., unintended Repository write, credential exposure, Information Barrier bypass, or XSS in Desktop UI)

You will receive a response on the advisory so the fix can be coordinated before public disclosure. Reporters are credited in the advisory unless anonymity is requested.

Security issues in Hermes Agent itself belong in [NousResearch/hermes-agent/security](https://github.com/NousResearch/hermes-agent/security).

## Supported versions

Fixes are applied to `main` and the latest release. Older versions do not receive backports; update your installed plugin with `hermes plugins update factonio`.

## Scope

In scope:

- Plugin runtime and orchestration (`__init__.py`, `agent_tools.py`, `commands.py`, `config.py`, `orchestrator/`, `profile_setup.py`, `repos/`, `watchdog.py`, `metrics.py`)
- Bundled phase skills (`skills/*/SKILL.md`)
- Dashboard FastAPI router (`dashboard/plugin_api.py`)
- Hermes Desktop UI module (`desktop/plugin.js`)

## Trust and security model

Factonio orchestrates autonomous code generation and GitHub pull request workflows on your machine. Understanding how the components trust each other is essential before running it on sensitive Repositories. [THREAT_MODEL.md](THREAT_MODEL.md) maps the assets, trust boundaries, attacker-controlled inputs, security invariants and explicit non-goals to the files that enforce them:

- **Dedicated headless worker profile (`factonio`).** `hermes factonio init` configures the `factonio` profile with `approvals.mode: off` so Kanban workers can run tests, git commands, and `gh` non-interactively. Workers execute with the OS user's permissions and `gh` authentication token. Only register Repositories you trust autonomous workers to edit, test, and open PRs against.
- **Repository merge policy and exact-HEAD gate.** By default (`default_merge_policy: ask`), newly registered Repositories use `merge_policy: ask`: the orchestrator presents the verified PR and waits for human merge approval. Opting in to `merge_policy: auto` (globally or per Repository via `hermes factonio update <repo> --merge-policy auto`; existing Repositories that already persist `auto` keep it) merges only once GitHub CI and both isolated Verify passes (Code Check and Behavior Check) pass *and* the live PR `head_sha` matches the verified commit SHA. The Merge Gate also blocks under `human_approval` when GitHub reports `REVIEW_REQUIRED` or a green-CI `BLOCKED` merge state (branch protection, a Ruleset, or a required review). `factonio_merge_pr` passes the Repository's `merge_method` (`squash` | `merge` | `rebase`, else `default_merge_method`, else `squash`) to `gh pr merge`; an invalid explicit, stored, or global method refuses the merge before any `gh` call and records a refused trail row whose `evidence.method` is `null`, never the raw input.
- **Repository publish policy and exact-SHA publish gate.** By default (`default_publish_policy: ask`), newly registered Repositories use `publish_policy: ask`, keeping Build and Verify on local, unpublished branches; `publish_policy: auto` (globally or per Repository via `hermes factonio update <repo> --publish-policy auto`, and preserved on Repositories that already persist it) lets Build workers push branches and open GitHub PRs themselves. Under `ask`, workers are instructed never to run `git push` or `gh pr create`, and code reaches GitHub only through the explicit `publish_pr` gate (`factonio_publish_pr` / `hermes factonio publish-pr`) after a human approves. `publish_pr` fails closed before any remote call on invalid input, an unregistered Repository or missing checkout, an unknown remote, `branch == base`, or any drift between `refs/heads/<branch>` and the full `expected_head_sha`; it pushes exactly `<expected_head_sha>:refs/heads/<branch>` (never the moving branch name), passes the PR body through a temporary `--body-file` (never shell-interpolated, always removed), reports `published` only after live `gh pr view` readback, and records every attempt in `trail.db`. The policy is an instruction to workers plus a dedicated gate, not an OS sandbox: workers still run with the user's `gh` token, so keep branch protection enabled. Publishing never bypasses GitHub CI, `factonio_pr_gate`, or `merge_policy`.
- **Collision-safe Repository registration.** `factonio_add_repo` / `hermes factonio add` without `--path` clones into the org-qualified `<repos_root>/<owner>/<name>`, so `org-a/app` and `org-b/app` never share a checkout; an existing registration or a `<repos_root>/<name>` checkout whose `origin` already is the same `owner/repo` is reused. Registration fails closed before any `gh repo clone` or registry write when the target path is claimed by another Repository or holds an unrelated checkout or file, when the slug already belongs to a different Repository, or when a chosen checkout's GitHub `origin` is another Repository.
- **Mechanical Verification and CI pre-gate.** Before any AI Verify Card runs, Factonio executes the Repository's own `.factonio/` Harness Doctor commands, hooks and Formal Check models locally (never any file under `holdout/`) (as the OS user, in a throwaway private alternates-backed clone at the exact `head_sha`, never writing the registered checkout's `.git/`), so only register Repositories whose Harness commands you trust. Its `mechanical_verify` receipt in `trail.db` is barrier-safe (opaque `scenario-NN` labels, no hidden paths, file names, source or scenario prose). `gate_verify_on_ci` (`auto` | `always` | `never`) only decides whether green remote CI is required *before* AI Verify Cards; it never relaxes the exact-HEAD CI requirement of the Merge Gate.
- **GitHub branch protection.** Always enable GitHub branch protection on `main` (requiring status checks and/or human reviews) on target Repositories so Repository-side controls enforce merge requirements independently of Factonio.
- **Holdout Information Barrier.** Factonio separates `holdout/` from Build and Code Check by prompt/workspace isolation, not by OS-level sandboxing. A worker running on the same OS user account could technically traverse the filesystem if prompted adversarially; treat Holdout isolation as an anti-bias and anti-overfitting safeguard rather than a hard security sandbox.
- **Local Dashboard API and Desktop UI.** `/api/plugins/factonio/*` runs inside Hermes Desktop's local dashboard server and persists Repository settings to `<HERMES_HOME>/plugin-data/factonio/repos.json` using strict field allow-lists and input validation (rejecting invalid branch names, non-positive integers, and unknown keys). `desktop/plugin.js` only opens external PR URLs validated to start with `https://`.
