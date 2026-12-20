"""The worked `--seed` examples of `tools/verify_fixture.py --help`: one per starting state a Behavior Check needs,
each with the reads that show it. The help renders these exact seeds and `tests/test_verify_fixture.py` runs each of
them end to end, so every documented example is runnable and its expected reads hold."""

from __future__ import annotations

import json
from typing import Any

HEAD = "1d2e3f40" * 5
REPO = {"repo": "acme/sample"}
REVIEWERS = [{"id": "sdk", "name": "SDK compatibility", "role": "required", "brief": "Flag removed public methods."},
             {"id": "maint", "name": "Maintainability", "role": "advisory", "brief": "Flag duplicated logic."}]


def _pr(number: int) -> dict[str, Any]:
    return {"pr_number": number, "base_branch": "main", "head_sha": HEAD}


def _done(card_id: str, verdict: str = "pass") -> dict[str, Any]:
    return {"id": card_id, "status": "done", "verdict": verdict}


def _build(card_id: str, unit: str, number: int, verify: dict[str, Any]) -> dict[str, Any]:
    return {"id": card_id, "phase": "build", "status": "done", "title": f"Build {unit}", "unit": unit,
            "target": _pr(number), "verify": verify}


# Two Workstreams on one head with distinct Units and rosters (#634): a standard pair and a partly finished panel.
ROSTERS = {"repos": [REPO], "workstreams": [
    {"name": "verify-a", "repo": "acme/sample", "cards": [
        _build("t_a1000001", "parser", 7, {"code": _done("t_a1000002"), "behavior": _done("t_a1000003")})]},
    {"name": "verify-b", "repo": "acme/sample", "cards": [
        _build("t_b1000001", "cache", 7, {"panel": [
            {"vendor": "openai", "code": _done("t_b1000002"), "behavior": _done("t_b1000003")},
            {"vendor": "anthropic", "code": _done("t_b1000004"), "behavior": {"id": "t_b1000005", "status": "running"}},
        ]})]},
]}

# A required specialist rejecting an open Change (#642), and the advisory-only control beside it.
SPECIALIST = {"repos": [{**REPO, "specialist_reviewers": REVIEWERS}], "workstreams": [
    {"name": "sdk-review", "repo": "acme/sample", "cards": [
        _build("t_c1000001", "client-close", 21, {"code": _done("t_c1000002"), "behavior": _done("t_c1000003"),
                                                  "specialists": [{"reviewer": "sdk", **_done("t_c1000004", "reject")},
                                                                  {"reviewer": "maint", **_done("t_c1000005")}]})]},
    {"name": "advisory-only", "repo": "acme/sample", "cards": [
        _build("t_c2000001", "client-open", 22, {"code": _done("t_c2000002"), "behavior": _done("t_c2000003"),
                                                 "specialists": [{"reviewer": "sdk", **_done("t_c2000004")},
                                                                 {"reviewer": "maint", **_done("t_c2000005", "reject")}]})]},
]}

# A completed Design awaiting the owner's decision (#644) beside an approved one.
DESIGN = {"workstreams": [
    {"name": "badge", "cards": [{"id": "t_d1000001", "phase": "design", "status": "done", "title": "Badge colours"}]},
    {"name": "palette", "cards": [{"id": "t_d2000001", "phase": "design", "status": "done", "title": "Palette tokens"}],
     "trail": [{"decision": "approve_design", "phase": "design", "card_id": "t_d2000001", "result": "pass",
                "why": "The tokens read well in both themes."}]},
]}

# A registered Repository without a reviewer policy: a worker's first policy write is still refused.
FRESH_POLICY = {"repos": [REPO], "workstreams": [
    {"name": "policy", "repo": "acme/sample", "cards": [
        {"id": "t_f1000001", "phase": "build", "status": "ready", "title": "Build the policy check"}]}]}

# name -> (heading, seed, expected reads, each `<request>  # <what it shows>`)
EXAMPLES: dict[str, tuple[str, dict[str, Any], tuple[str, ...]]] = {
    "rosters": ("standard and panel Verify, two Workstreams on one head (#634)", ROSTERS, (
        '"$B/cards?workstream=verify-a"      # only t_a1000001..3: the Build, its Code and Behavior Check',
        '"$B/trail?workstream=verify-a"      # start_workstream, then one spawn_verify (rigor standard) naming '
        't_a1000002 and t_a1000003',
        '"$B/trail?workstream=verify-b"      # one spawn_verify (rigor high): panel_id and panel_lanes bind all four '
        'lanes',
        '"$B/v2/workstreams/verify-b"        # units[0].panel: expected_lanes 4, decided_lanes 3 (t_b1000005 is '
        'running)')),
    "specialist": ("a required specialist rejecting an open Change (#642)", SPECIALIST, (
        '"$B/v2/workstreams/sdk-review"      # units[0].specialist_review: state blocked, failing_reviewer_ids '
        '["sdk"], one enabled countersign_specialists pinned to acme-sample, change 21, its head, base main and '
        'policy revision',
        '"$B/v2/inbox?scope=global"          # a needs-you specialist_rejection for sdk-review with that same action',
        '"$B/v2/workstreams/advisory-only"   # the advisory reject alone: specialist_review state pass, no action, '
        'no Inbox item')),
    "design": ("a completed Design awaiting a decision, with capture (#644)", DESIGN, (
        '"$B/v2/workstreams/badge"           # framing.design awaiting; actions approve_design and '
        'request_design_revision pinned to badge and t_d1000001',
        '"$B/v2/inbox?scope=global"          # one approve_design item, "Badge colours", with both actions',
        '"$B/v2/workstreams/palette"         # approved: framing.design done, no Design action')),
    "fresh-policy": ("the fresh-policy refusal", FRESH_POLICY, (
        '"$B/status"                         # repos_count 1, the Repository has no reviewer policy',
        '-X PATCH --json \'{"specialist_reviewers":[]}\' "$B/repos/acme-sample"   # 404: policy edits are not served',
        '-X POST --json \'{}\' "$B/countersign"                                    # 404, like Design decisions at '
        '"$B/trail/decisions"')),
}


def example_seed(name: str) -> str:
    """The compact JSON of one example seed, exactly as the help prints it."""
    return json.dumps(EXAMPLES[name][1], separators=(",", ":"))


def render_examples() -> str:
    """The help's worked examples section."""
    out = ["worked examples (each: S='<seed>'; python3 -B tools/verify_fixture.py --seed \"$S\"; then, in another "
           "terminal, curl -q --noproxy '*' -si -H \"@$H\" <request>):"]
    for name, (heading, _, reads) in EXAMPLES.items():
        out.append(f"  {heading}:")
        out.append(f"    S='{example_seed(name)}'")
        out.extend(f"    {read}" for read in reads)
    return "\n".join(out) + "\n"
