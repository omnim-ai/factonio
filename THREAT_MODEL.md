# Factonio Threat Model

This document names what Factonio protects, where trust changes hands, which inputs an attacker controls, and which controls enforce each security invariant. Report vulnerabilities through [SECURITY.md](SECURITY.md).

## Assets & Privileges

| Asset | Why it matters |
| --- | --- |
| The OS user account and its `gh` / `glab` authentication tokens | Kanban workers run as the OS user with `approvals.mode: off` ([`profile_setup.py`](profile_setup.py)), so a hijacked worker can push, open pull / merge requests and run any command the user can. |
| Registered Repositories and their default branches | The Merge Gate can land verified Changes (pull / merge requests, or `local` branches onto the default branch); a bypass ships unreviewed code. |
| `holdout/` scenarios | Hidden **Holdouts** keep **Behavior Check** honest; leaking them to **Build** or **Code Check** lets a **Unit** overfit the judge. |
| `<HERMES_HOME>/plugin-data/factonio/repos.json` and settings | Per-Repository `publish_policy`, `merge_policy` and `merge_method` decide what reaches the forge, and the persisted `forge` / `host` decide which CLI and host receive it ([`config.py`](config.py), [`registries.py`](registries.py)). |
| `kanban.db` and the **Decision Trail** (`trail.db`) | Board state and the append-only record of every Merge Gate, publish and **Harness** decision ([`store_kanban.py`](store_kanban.py), [`trail/store.py`](trail/store.py)). |

## Trust Boundaries

1. **Forge to Factonio.** Issues, pull / merge request bodies, review threads and discussions, bot comments and CI logs cross from GitHub or GitLab into Card bodies and worker prompts.
2. **Target Repository to Mechanical Verification.** A Repository's `.factonio/` **Harness** (Doctor commands, hooks, **Formal Check** models) executes on this machine as the OS user.
3. **Workers to the Merge Gate.** A **Build** worker's claims are untrusted until **Mechanical Verification** and **AI Verification** pass on the exact `head_sha`.
4. **Define to every later Phase.** The **Information Barrier** separates `holdout/` from **Design**, **Build**, **Code Check** and **Formal Check**, and source code and diffs from **Behavior Check**.
5. **Hermes Desktop to the local Dashboard API.** Requests to `/api/plugins/factonio/*` and the JSON they return cross between the browser renderer and the Python router.

## Attacker-Controlled Inputs

- **Target Repository `.factonio/` Harnesses:** hook commands, globs, baselines and formal model paths authored by anyone who can land a commit.
- **Change diffs & review threads:** code, commit messages, PR / MR text and review comments (including review bots) that may embed prompt injection.
- **Hook report files:** SARIF, mutation and code-health reports (built-in parsers `sarif`, `mutation_v2` and `code_health`) written by a Harness hook command and parsed on the host.
- **Forge issues:** GitHub or GitLab issue titles, bodies and labels triaged into new **Workstreams**.
- **Kanban & Decision Trail SQLite rows:** Card bodies, comments and metadata written by workers that may echo untrusted text.
- **Registration input:** Repository specs, URLs, `--host` values and nested GitLab paths passed to `hermes factonio add` / `factonio_add_repo`.
- **Dashboard API requests:** query parameters and JSON bodies sent to the local router, plus any payload the Desktop UI renders.

## Security Invariants & Controls

| Invariant | Control |
| --- | --- |
| Every `git` / `gh` / `glab` call is an argv list through one seam, never a shell string; `glab` always pins `GITLAB_HOST` to the registered host | [`git_cli.py`](git_cli.py); Ruff `S602` / `S604` / `S605` in [`pyproject.toml`](pyproject.toml) |
| Registration persists an explicit `forge` and fails closed on an ambiguous self-hosted host instead of guessing one; Repository paths and `host[:port]` are validated segment by segment | [`registries.py`](registries.py), [`validators.py`](validators.py), [`repos/registry.py`](repos/registry.py) |
| Boundary inputs are rejected, not coerced; every SHA check uses one `FULL_SHA_RE` | [`validators.py`](validators.py) |
| Publish pushes exactly `<expected_head_sha>:refs/heads/<branch>` and every forge lands only at the verified `head_sha` by default (GitHub's opt-in `--allow-patch-continuity` accepts a moved head only when `git patch-id --stable` proves it rebase-equivalent; a `local` branch only from a clean checkout with passing local verification at that SHA) | [`repos/publish_merge.py`](repos/publish_merge.py), [`repos/pr_gate.py`](repos/pr_gate.py), [`adapters/forges/`](adapters/forges/) |
| Only `github.com` Repositories hand Hermes Kanban a GitHub completion contract; every other forge completes `local-only`, gated by Factonio's Merge Gate | [`orchestrator/common.py`](orchestrator/common.py) |
| Repository registration fails closed on slug, path or `origin` collisions | [`repos/registry.py`](repos/registry.py) |
| Harness commands run in a throwaway copy at the exact `head_sha` and never write the registered Repository's `.git/`; receipts stay barrier-safe | [`harness/mechanical_verify.py`](harness/mechanical_verify.py) |
| Weakened hooks, frozen baselines, stale formal models and vacuous probes are flagged as **Gate Loosening** | [`harness/loosening.py`](harness/loosening.py), [`harness/prove.py`](harness/prove.py) |
| Hook reports are parsed on the host only by zero-I/O parsers: the path is confined to the checkout and read without following symlinks, capped at 16 MiB, fails closed on malformed or non-finite data (`ReportParseError`), and every `report` is covered by owner approval and canonical gate-loosening detection | [`harness/reports.py`](harness/reports.py), [`adapters/reports/`](adapters/reports/__init__.py), [`harness/approval.py`](harness/approval.py), [`harness/loosening.py`](harness/loosening.py) |
| Formal backends (`quint` default, opt-in `tlc` via an absolute `$FACTONIO_TLA2TOOLS_JAR` and `java`) stage files in throwaway temp dirs, never write the checkout, spawn argv lists only, and reject a TLC replay whose distinct-states count is below its record count | [`adapters/formal/`](adapters/formal/__init__.py) |
| Issue text is quarantined as untrusted data (hash, excerpts, injection signals), never instructions | [`issues.py`](issues.py) |
| Dashboard responses scrub `holdout` text, control characters and Hermes home paths; board reads go through the single read-only `kanban.db` opener; the module fails closed with `ImportError` when its package cannot load | [`dashboard/plugin_api.py`](dashboard/plugin_api.py), [`store_kanban.py`](store_kanban.py) |
| Desktop UI narrows untrusted JSON, never renders HTML, and links only absolute `https://` URLs | [`src/desktop/pure/barrier.ts`](src/desktop/pure/barrier.ts), [`src/desktop/pure/markdown.ts`](src/desktop/pure/markdown.ts), [`src/desktop/api/host.ts`](src/desktop/api/host.ts) |
| Bundled skills never leak `holdout/` across the Information Barrier | [`eval_skills.py`](eval_skills.py) (`audit_barrier_leaks`) |
| Hardened workflows use least-privilege tokens, SHA-pinned actions and `persist-credentials: false` checkouts; `ci.yml` checkout hardening is a tracked follow-up | [`.github/workflows/security.yml`](.github/workflows/security.yml) (zizmor, OpenSSF Scorecard), [`.github/workflows/hermes-upstream.yml`](.github/workflows/hermes-upstream.yml), [`.github/dependabot.yml`](.github/dependabot.yml) |

## Explicit Non-Goals

- **No OS-level isolation.** Workers share the OS user account; the Information Barrier is an anti-bias safeguard, not a security boundary against a worker that deliberately traverses the filesystem.
- **No protection from a trusted-but-malicious Repository.** Registering a Repository trusts its Harness commands to run locally.
- **No defense against a compromised Hermes Agent, `gh`, `glab`, `git` or OS account.** Those are part of the trusted computing base.
- **No replacement for forge branch protection.** Keep required status checks and reviews enabled on `main` (GitHub branch protection or Rulesets, GitLab protected branches) so the forge enforces merge rules independently of Factonio.
- **No LLM API keys in CI.** CI never exposes model credentials to pull requests from forks, so it runs no model-judged review.
