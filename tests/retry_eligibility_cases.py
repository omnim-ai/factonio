"""Retry eligibility pure-core cases (#651, owner decision `d_61e8b5e4f4d1`): a finding drives a Retry only when every
source names one numbered Change at one full head on its own; first panel member aliases, selected-run validation,
board links, local targets, admission and specialist status, with the bound-round fixtures they share.

Not a ``test_*`` module: `tests.test_retry_limit` (the `mutation-core` suite of `retry_assessment.py`, among its pure
cases) and `tests.test_findings_ledger` (that of `rounds.py`) import `TestRetryEligibilityBinding` so the full suite
and each mutation run execute it; `tests.test_retry_eligibility` holds the public-tool spawns, the focused
`TestNumberedRetry` targets (each running one of the ``assert_*`` matrices below) and negative controls.
"""

from __future__ import annotations

import json
import sys
import unittest
from typing import Any, Callable, Optional

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import findings_ledger as fl, retry_assessment as ra, rounds  # noqa: E402  (sys.path set)
from tests._ledger_fixtures import REPO, SHA1, SHA2, SHA3, SPECIALIST, WS, card, run  # noqa: E402

ADVICE = {"rule": "advice", "kind": "code", "severity": "non-blocking", "issue": "could be tidier"}
BEHAVIOR_ADVICE = {"rule": "b", "kind": "code", "severity": "non-blocking", "input": "i", "observed": "o", "expected": "e"}
Round = tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], list[dict[str, Any]]]

SLUG = {"slug": "svc", "repo": REPO, "forge": "github"}  # the registry entry, its forge resolved by the shell
# What every report of Change 7 states beside its full head (the producers ask each Card for exactly these).
CHANGE = {"repo": REPO, "pr_number": 7, "workstream": WS, "unit": "u1"}
BUILD = f"- Repository: `{REPO}` (`/x`)\n- Workstream: `{WS}`\n"
HEADER = f"- Repository: `{REPO}` (`/x`)\n- Pull Request: `{REPO}#7`\n- Expected HEAD SHA: `{SHA2}`\n- Workstream: `{WS}`\n"
SEC = {"verdict": "reject", "reviewer_id": "sec", "head_sha": SHA2, "reason": "unsafe", "findings": ["leak"], **CHANGE}
NONE_OPEN: dict[str, list[str]] = {"owed": [], "reasons": [], "optional": [], "non_code_only": [], "advice_only": [],
                                   "unbound": [], "local_target": []}
UNRELATED_LOCAL = {"branch": "other-change", "base_branch": "other-base"}
PULL = "https://github.com/" + REPO + "/pull/{}"
OTHER_WS, LANES = "other-workstream", ("t_c2", "t_h2", "t_s2")
LOCAL = (f"- Repository: `{REPO}` (`/x`)\n- Local branch target: `feat` (base=`main`, head=`{SHA2}`)\n"
         f"- Expected HEAD SHA: `{SHA2}`\n- Workstream: `{WS}`\n")


def admitted(optional: tuple[str, ...] = (), owed: tuple[str, ...] = ()) -> dict[str, list[str]]:
    """The eligibility of a request whose ``owed`` findings and ``optional`` advisories are all bound reasons."""
    return {**NONE_OPEN, "owed": list(owed), "optional": list(optional), "reasons": [*owed, *optional]}


def unbound(fid: str, *, owed: bool = False, local: bool = False) -> dict[str, list[str]]:
    """The eligibility of a request whose only open finding ``fid`` is unbound (``owed``: a repair; else advice)."""
    return {**NONE_OPEN, **({"owed": [fid], "unbound": [fid]} if owed else {"advice_only": [fid]}),
            "local_target": [fid] if local else []}


def bound_round(advisory: Optional[dict[str, Any]] = ADVICE, *, specialist: Optional[dict[str, Any]] = None,
                behavior: tuple[str, list[Any]] = ("pass", [])) -> Round:
    """``(tasks, runs, spawn_verify rows)``: Build ``t_b2`` of Change 7 at ``SHA2`` verified by the one recorded round
    of Code Check ``t_c2`` (passing with ``advisory``), Behavior Check ``t_h2`` and advisory reviewer ``sec``'s Card
    ``t_s2`` (``specialist``: its completion; ``None``: no reviewer), each linked to ``t_b2``. Every source states
    Change 7 completely on its own (a Build header its scope: it is written before its Change exists)."""
    extra = (("t_s2", "specialist", 5, SPECIALIST.format(role="advisory")),) if specialist else ()
    tasks = [card("t_b1", "build", 0, header=BUILD), card("t_c1", "code", 1, header=HEADER.replace(SHA2, SHA1)),
             card("t_b2", "build", 2, header=BUILD), *(card(cid, kind, n, header=HEADER + more) for cid, kind, n, more in (
                 ("t_c2", "code", 3, ""), ("t_h2", "behavior", 4, ""), *extra))]
    for t in tasks[3:]:
        t["parents"] = ("t_b2",)
    runs = {"t_b1": [run(head_sha=SHA1, **CHANGE)], "t_b2": [run(head_sha=SHA2, **CHANGE)],
            "t_c1": [run("pass", [], head_sha=SHA1, **CHANGE)],
            "t_c2": [run("pass", [advisory] if advisory else [], head_sha=SHA2, **CHANGE)],
            "t_h2": [run(*behavior, head_sha=SHA2, **CHANGE)], **({"t_s2": [run(**specialist)]} if specialist else {})}
    runs = {cid: [{**r, "id": n} for r in rs] for n, (cid, rs) in enumerate(runs.items(), start=1)}
    roster = {"schema_version": 1, "policy_revision": None, "base_branch": "main", "reviewers": [
        {"id": "sec", "role": "advisory", "brief_sha256": "a" * 64, "card_id": "t_s2"}]}
    evidence = {"pr_number": 7, "target_mode": "pr", "branch": None, "base_branch": None, "head_sha": SHA2,
                "unit": "u1", "verify_code_task_id": "t_c2", "verify_behavior_task_id": "t_h2",
                **({"specialists": roster} if specialist else {})}
    return tasks, runs, [{"id": "d_r1", "decision": "spawn_verify", "repo_slug": "svc", "card_id": "t_b2",
                          "workstream": WS, "evidence": evidence}]


def eligible(tasks: list[dict[str, Any]], runs: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, list[str]]:
    ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
    return ra.retry_eligibility(ledger, tasks=tasks, runs=runs, rounds=rows, repo=SLUG, workstream=WS, unit="u1")


def ledger_of(tasks: list[Any], runs: dict[str, Any], _rows: Any = None) -> dict[str, tuple[str, str]]:
    """Each ledger entry's ``(status, severity)``; the ledger reads no Trail round (``_rows`` is ignored)."""
    return {e["id"]: (e["status"], e["severity"]) for e in fl.build_findings_ledger(tasks, runs, [], unit="u1")["entries"]}


def _evidence(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return rows[0]["evidence"]


def by_id(tasks: list[dict[str, Any]], cid: str) -> dict[str, Any]:
    return next(t for t in tasks if t["id"] == cid)


def set_report(runs: dict[str, Any], cid: str, **meta: Any) -> None:
    """Card ``cid``'s selected report gains ``meta`` (a ``None`` value removes that key)."""
    data = {**json.loads(runs[cid][-1]["metadata"]), **meta}
    runs[cid][-1] = {**runs[cid][-1], "metadata": json.dumps({k: v for k, v in data.items() if v is not None})}


def panel(on: str, finding: dict[str, Any]) -> Callable[[list[Any], dict[str, Any], list[Any]], None]:
    """Make `bound_round`'s round the two-member high-rigor panel `spawn_panel_verify` records (member 0: ``t_c2`` /
    ``t_h2``, also at the top level; member 1: ``t_c3`` / ``t_h3``) with ``finding`` on Card ``on``'s report."""
    from factonio.orchestrator.verify import LANE_ID_KEYS, LANE_MODEL_KEYS, blackbox_fields
    from factonio.orchestrator.verify_cards import verify_models, verify_task_ids

    def change(tasks: list[Any], runs: dict[str, Any], rows: list[Any]) -> None:
        for cid, kind, n in (("t_c3", "code", 6), ("t_h3", "behavior", 7)):
            tasks.append({**card(cid, kind, n, header=HEADER), "parents": ("t_b2",)})
            runs[cid] = [{**run("pass", [], head_sha=SHA2, **CHANGE), "id": 20 + n}]
        set_report(runs, on, verdict="pass", findings=[finding])
        lanes = [{"vendor": v, "label": v, **verify_task_ids(c, h), **verify_models("m", "m")}
                 for v, c, h in (("openai", "t_c2", "t_h2"), ("anthropic", "t_c3", "t_h3"))]
        _evidence(rows).update({**verify_task_ids("t_c2", "t_h2"), **verify_models("m", "m"),
                                **blackbox_fields("t_h2", None), "rigor": "high", "panel_id": "vp_x",
                                "vendors": ["openai", "anthropic"], "panel_source": "repo",
                                "panel_lanes": [{k: lane[k] for k in ("vendor", "label", *LANE_ID_KEYS, *LANE_MODEL_KEYS)}
                                                for lane in lanes]})
    return change


def edit_header(task: dict[str, Any], edit: Callable[[str], str]) -> None:
    """Apply ``edit`` to the trusted header (between the Card heading and ``## Unit``) of ``task``."""
    head, _, rest = task["body"].partition("\n## Unit\n")
    title, _, header = head.partition("\n")
    task["body"] = f"{title}\n{edit(header + chr(10))}\n## Unit\n{rest}"


def lane_round(cid: str, *, local: bool = False) -> Round:
    """`bound_round` whose only finding is on ``cid`` (``t_c2`` / ``t_h2`` advice, ``t_s2`` an advisory rejection);
    ``local``: the same evidence on local branch ``feat`` (base ``main``) at ``SHA2`` (Build, round and every Verify
    Card header and report)."""
    tasks, runs, rows = bound_round(ADVICE if cid == "t_c2" else None, specialist=SEC if cid == "t_s2" else None,
                                    behavior=("pass", [BEHAVIOR_ADVICE] if cid == "t_h2" else []))
    if local:
        for t in tasks:
            t["body"] = t["body"].replace(HEADER, LOCAL)
        for c in ("t_b2", *LANES):
            if c in runs:
                set_report(runs, c, pr_number=None, branch="feat", base_branch="main")
        _evidence(rows).update(target_mode="local", pr_number=None, branch="feat", base_branch="main")
    return tasks, runs, rows


def prior_round(cid: str, *, local: bool = False) -> Round:
    """`lane_round` with no finding of its own: Card ``cid`` (``t_c2`` / ``t_h2``) reports its earlier same-lane Card's
    (``t_c1`` / ``t_h1``, of Change 7 at ``SHA1``, linked to Build ``t_b1`` and listed by that Build's own recorded
    round ``d_r0``, the last row) finding still open."""
    tasks, runs, rows = lane_round("", local=local)
    old, finding = ("t_c1", ADVICE) if cid == "t_c2" else ("t_h1", BEHAVIOR_ADVICE)
    if old == "t_h1":
        tasks.insert(2, card("t_h1", "behavior", 1, header=HEADER.replace(SHA2, SHA1)))
    by_id(tasks, old)["parents"] = ("t_b1",)
    runs[old] = [{**run("pass", [finding], head_sha=SHA1, **CHANGE), "id": 90}]
    edit_header(by_id(tasks, cid), lambda h: h + f"- Prior findings: `{old}#1`=code/non-blocking\n")
    set_report(runs, cid, prior_findings=[{"id": f"{old}#1", "status": "open", "evidence": "ran it"}])
    key = "verify_code_task_id" if old == "t_c1" else "verify_behavior_task_id"
    rows.append({**rows[0], "id": "d_r0", "card_id": "t_b1", "evidence": {
        **{k: v for k, v in _evidence(rows).items() if not k.startswith("verify_")}, "head_sha": SHA1, key: old}})
    return tasks, runs, rows


# ``(path, fixture, the finding it may bind)``: the Code, Behavior and advisory specialist sources and both built-in
# prior-open reports.
IDENTITY_PATHS: dict[str, tuple[str, Callable[..., Round], str]] = {
    "code": ("t_c2", lane_round, "t_c2#1"), "behavior": ("t_h2", lane_round, "t_h2#1"),
    "specialist": ("t_s2", lane_round, "t_s2#1"), "prior-open code": ("t_c2", prior_round, "t_c1#1"),
    "prior-open behavior": ("t_h2", prior_round, "t_h1#1")}


def superseded(role: str, decider: str = "advisory", **over: Any) -> Round:
    """`bound_round` whose reviewer ``sec`` (``role``) rejects on ``t_s2`` (round ``d_r1``), then passes as
    ``decider`` on ``t_s3`` at ``SHA3`` of the same Change, rostered by round ``d_r2`` of Build ``t_b3``: ``over``
    edits ``t_s3``'s ``result`` or Build ``t_b3``'s ``build`` report."""
    tasks, runs, rows = bound_round(None, specialist=SEC)
    tasks[-1]["body"] = tasks[-1]["body"].replace(SPECIALIST.format(role="advisory"), SPECIALIST.format(role=role))
    _evidence(rows)["specialists"]["reviewers"][0]["role"] = role
    tasks += [card("t_b3", "build", 8, header=BUILD),
              {**card("t_s3", "specialist", 9, header=HEADER.replace(SHA2, SHA3) + SPECIALIST.format(role=decider)),
               "parents": ("t_b3",)}]
    result = {"verdict": "pass", "reviewer_id": "sec", "head_sha": SHA3, "reason": "fixed", "findings": [], **CHANGE,
              **over.get("result", {})}
    runs.update(t_b3=[{**run(**{"head_sha": SHA3, **CHANGE, **over.get("build", {})}), "id": 30}],
                t_s3=[{**run(**result), "id": 31}])
    reviewer = {"id": "sec", "role": decider, "brief_sha256": "a" * 64, "card_id": "t_s3"}
    rows.append({"id": "d_r2", "decision": "spawn_verify", "repo_slug": "svc", "card_id": "t_b3", "workstream": WS,
                 "evidence": {**_evidence(rows), "head_sha": SHA3, "verify_code_task_id": None,
                              "verify_behavior_task_id": None,
                              "specialists": {**_evidence(rows)["specialists"], "reviewers": [reviewer]}}})
    return tasks, runs, rows


def mark_prior(tasks: list[Any], runs: dict[str, Any], cid: str, fid: str, severity: str, status: str) -> None:
    """Card ``cid``'s header stamps prior finding ``fid`` and its report records ``status`` for it with evidence."""
    edit_header(by_id(tasks, cid), lambda h: h + f"- Prior findings: `{fid}`=code/{severity}\n")
    set_report(runs, cid, prior_findings=[{"id": fid, "status": status, "evidence": "Reproduced the original case"}])


# --- One numbered Change across every source (`rounds.numbered_change`) -------------------------------------------

# Each `rounds.NUMBERED` dimension: (the value every source states, a differing one).
DIMENSION_VALUES: dict[str, tuple[Any, Any]] = {
    "repo": (REPO, "acme/other"), "workstream": (WS, OTHER_WS), "unit": ("u1", "u2"), "change": (7, 8),
    "head": (SHA2, SHA3)}
_REPORT_KEYS = {"repo": "repo", "workstream": "workstream", "unit": "unit", "change": "pr_number", "head": "head_sha"}
_HEADER_LINES: dict[str, Callable[[Any], str]] = {
    "repo": lambda v: f"- Repository: `{v}` (`/x`)", "workstream": lambda v: f"- Workstream: `{v}`",
    "unit": lambda v: f"- Unit: `{v}`", "change": lambda v: f"- Pull Request: `{REPO}#{v}`",
    "head": lambda v: f"- Expected HEAD SHA: `{v}`"}
# The values each source must state itself (`rounds.card_sources`, `rounds.round_claims`: the round's Repository is
# its registered slug's); a source may also declare the others (a Build header's Pull Request, a round's ``repo``),
# which must then agree.
REQUIRED: dict[str, tuple[str, ...]] = {
    "round": ("workstream", "unit", "change", "head"), "Build header": ("repo", "workstream", "unit"),
    "Build report": rounds.NUMBERED, "source header": rounds.NUMBERED, "source report": rounds.NUMBERED}


def declare_header(task: dict[str, Any], dim: str, value: Any) -> None:
    """``task``'s trusted header declares ``dim`` as ``value`` in place of its own (``None``: declares none)."""
    label = _HEADER_LINES[dim]("").split(":", 1)[0] + ":"
    edit_header(task, lambda h: "".join(f"{x}\n" for x in h.rstrip("\n").split("\n") if not x.startswith(label))
                + ("" if value is None else _HEADER_LINES[dim](value) + "\n"))


_ROUND_KEYS = {"repo": "repo", "unit": "unit", "change": "pr_number", "head": "head_sha"}


def declare_round(rows: list[dict[str, Any]], dim: str, value: Any) -> None:
    """The recorded round declares ``dim`` as ``value`` (``None``: records none)."""
    if dim == "workstream":
        rows[0]["workstream"] = value
    elif value is None:
        _evidence(rows).pop(_ROUND_KEYS[dim], None)
    else:
        _evidence(rows).update({_ROUND_KEYS[dim]: value})


# Every evidence source of a binding: ``(round, cid=the reporting Card, dim, value)`` -> it declares it.
IDENTITY_SOURCES: dict[str, Callable[[Round, str, str, Any], None]] = {
    "round": lambda r, cid, dim, value: declare_round(r[2], dim, value),
    "Build header": lambda r, cid, dim, value: declare_header(by_id(r[0], "t_b2"), dim, value),
    "Build report": lambda r, cid, dim, value: set_report(r[1], "t_b2", **{_REPORT_KEYS[dim]: value}),
    "source header": lambda r, cid, dim, value: declare_header(by_id(r[0], cid), dim, value),
    "source report": lambda r, cid, dim, value: set_report(r[1], cid, **{_REPORT_KEYS[dim]: value}),
}
# Alternate representations a report or a round may add, ``(fields, binds)``: each must name this Change of this
# Repository on its forge.
ALTERNATES: dict[str, tuple[dict[str, Any], bool]] = {
    "its own Change's URL": ({"published_pr": PULL.format(7)}, True),
    "another Change's URL": ({"published_pr": PULL.format(8)}, False),
    "another Repository's URL": ({"pr_url": "https://github.com/acme/other/pull/7"}, False),
    "another forge's URL": ({"pr_url": "https://gitlab.com/acme/svc/-/merge_requests/7"}, False),
    "another forge": ({"forge": "gitlab"}, False), "a malformed URL": ({"pr_url": "not a url"}, False),
    "a malformed Change": ({"pr_number": "7"}, False), "Change 0": ({"pr_number": 0}, False),
    "a short head": ({"head_sha": SHA2[:12]}, False), "a blank Workstream": ({"workstream": " "}, False),
    "a NUL in the Unit": ({"unit": "u1\x00"}, False)}
REPORT_MODES: dict[str, tuple[dict[str, Any], bool]] = {"pr mode": ({"target_mode": "pr"}, True),
                                                         "another mode": ({"target_mode": "bogus"}, False)}


def optional_after(path: str, edit: Optional[Callable[[Round], None]] = None, *, local: bool = False) -> list[str]:
    cid, fixture, _ = IDENTITY_PATHS[path]
    found = fixture(cid, local=local)
    if edit is not None:
        edit(found)
    return eligible(*found)["optional"]


def _alternate(where: str, meta: dict[str, Any]) -> Callable[[Round], None]:
    def edit(r: Round) -> None:
        if where == "round":
            _evidence(r[2]).update(meta)
        else:
            set_report(r[1], where, **meta)
    return edit


def assert_complete_evidence(tc: unittest.TestCase) -> None:
    """Every path binds with complete evidence; deleting a value one source must state, or stating another value of
    any dimension (or an alternate representation of another Change) in one source, binds nothing (every source x
    dimension x path, one change at a time: no source fills another's gap)."""
    for path, (cid, _, fid) in IDENTITY_PATHS.items():
        with tc.subTest(path=path, case="complete"):
            tc.assertEqual(optional_after(path), [fid])
        for source, declare in IDENTITY_SOURCES.items():
            for dim, (same, other) in DIMENSION_VALUES.items():
                cases = [(same, [fid]), (other, [])] + ([(None, [])] if dim in REQUIRED[source] else [(None, [fid])])
                if (source, dim, path[:5]) == ("Build header", "unit", "prior"):
                    # ``t_b2`` leaves the Unit: ``t_b1`` is its newest Build and its own round binds the finding
                    cases = [(same, [fid]), (other, [fid]), (None, [fid])]
                for value, want in cases:
                    with tc.subTest(path=path, source=source, dimension=dim, value=value):
                        tc.assertEqual(optional_after(path, lambda r, f=declare, c=cid, d=dim, v=value: f(r, c, d, v)), want)
        for where in (cid, "t_b2", "round"):
            for name, (meta, binds) in {**ALTERNATES, **({} if where == "round" else REPORT_MODES)}.items():
                with tc.subTest(path=path, where=where, alternate=name):
                    tc.assertEqual(optional_after(path, _alternate(where, meta)), [fid] if binds else [])
        with tc.subTest(path=path, round="another Repository's slug"):
            tc.assertEqual(optional_after(path, lambda r: r[2][0].update(repo_slug="other")), [])
    tasks, runs, rows = lane_round("t_c2")
    ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
    for name, kw in {"another Workstream": {"workstream": OTHER_WS}, "the implicit Unit": {"unit": None},
                     "an unresolved forge": {"repo": {**SLUG, "forge": ""}}}.items():
        args: dict[str, Any] = {"repo": SLUG, "workstream": WS, "unit": "u1", **kw}
        with tc.subTest(request=name):
            tc.assertEqual(ra.retry_eligibility(ledger, tasks=tasks, runs=runs, rounds=rows, **args)["optional"], [])


def assert_round_target(tc: unittest.TestCase) -> None:
    """A Pull Request round, Build report or source report (and a prior-open finding's originating report or round)
    beside any local declaration (a branch, a lone base, local mode) binds nothing in any path and explains the
    numbered-Change requirement; null placeholders do not, and another or no round mode binds nothing."""
    local = {"a branch": {"branch": "other"}, "a lone base": {"base_branch": "dev"},
             "a branch and base": {"branch": "feat", "base_branch": "main"}, "local mode": {"target_mode": "local"}}
    for path, (cid, fixture, fid) in IDENTITY_PATHS.items():
        with tc.subTest(path=path, round="null placeholders"):
            tc.assertEqual(optional_after(path, lambda r: _evidence(r[2]).update(branch=None, base_branch=None)), [fid])
        sources: dict[str, Callable[[Round, dict[str, Any]], None]] = {
            "round": lambda r, ev: _evidence(r[2]).update(ev),
            "Build report": lambda r, ev: set_report(r[1], "t_b2", **ev),
            "source report": lambda r, ev, c=cid: set_report(r[1], c, **ev)}
        if fixture is prior_round:
            sources["originating report"] = lambda r, ev, f=fid: set_report(r[1], f[:4], **ev)
            sources["originating round"] = lambda r, ev: r[2][-1]["evidence"].update(ev)
        for where, declare in sources.items():
            for name, ev in local.items():
                found = fixture(cid)
                declare(found, ev)
                with tc.subTest(path=path, where=where, local=name):
                    tc.assertEqual(_evidence(found[2])["pr_number"], 7)  # the Change stays recorded beside it
                    tc.assertEqual(eligible(*found), unbound(fid, local=True))
        for mode in ("bogus", None):
            found = fixture(cid)
            _evidence(found[2]).update(target_mode=mode)
            with tc.subTest(path=path, round_mode=mode):
                tc.assertEqual(eligible(*found), unbound(fid))


def assert_local_target(tc: unittest.TestCase) -> None:
    """Local targets anywhere (every evidence fully local, or one source's header or report alone) refuse with the
    numbered-Change reason; a blocking finding on one stays owed, yet is no reason either."""
    for path, (cid, _, fid) in IDENTITY_PATHS.items():
        with tc.subTest(path=path, target="every source local"):
            tc.assertEqual(eligible(*IDENTITY_PATHS[path][1](cid, local=True)), unbound(fid, local=True))
        edits: dict[str, Callable[[Round], None]] = {
            "the source header": lambda r, c=cid: edit_header(by_id(r[0], c), lambda h: h.replace(HEADER, LOCAL)),
            "a source header's added local target": lambda r, c=cid: edit_header(
                by_id(r[0], c), lambda h: h + f"- Local branch target: `feat` (base=`main`, head=`{SHA2}`)\n"),
            "a malformed local target": lambda r, c=cid: edit_header(
                by_id(r[0], c), lambda h: h + "- Local branch target: x\n"),
            "an unpublished Change line": lambda r, c=cid: edit_header(
                by_id(r[0], c), lambda h: h + "- Change: none (unpublished local branch)\n"),
            "the source report's branch": lambda r, c=cid: set_report(r[1], c, branch="feat"),
            "the source report's base": lambda r, c=cid: set_report(r[1], c, base_branch="main"),
            "the Build report's branch and base": lambda r: set_report(r[1], "t_b2", **UNRELATED_LOCAL),
            "the Build header": lambda r: edit_header(
                by_id(r[0], "t_b2"), lambda h: h + f"- Local branch target: `feat` (base=`main`, head=`{SHA2}`)\n")}
        for name, edit in edits.items():
            with tc.subTest(path=path, target=name):
                tc.assertEqual(optional_after(path, edit), [])
    for cid in ("t_c2", "t_h2"):
        tasks, runs, rows = lane_round(cid, local=True)
        set_report(runs, cid, verdict="reject", findings=[{**(ADVICE if cid == "t_c2" else BEHAVIOR_ADVICE),
                                                           "severity": "blocking"}])
        with tc.subTest(lane=cid, finding="blocking on the local target"):
            tc.assertEqual(eligible(tasks, runs, rows), unbound(f"{cid}#1", owed=True, local=True))
    tc.assertEqual(rounds.numbered_change([(rounds.LOCAL_TARGET, ()), (rounds.INVALID, ())]),
                   (None, rounds.LOCAL_TARGET))


def assert_board_links(tc: unittest.TestCase) -> None:
    """The board agrees: a source Card (and a prior-open finding's originating Card) is linked to the Build its round
    names and to no other Build; a missing, foreign or unknown parent binds nothing, a known non-Build one is fine."""
    for path, (cid, fixture, fid) in IDENTITY_PATHS.items():
        cards = {cid: ("t_b2", "t_b1")} | ({fid[:4]: ("t_b1", "t_b2")} if fixture is prior_round else {})
        for linked, (own, other) in cards.items():
            links: dict[str, tuple[tuple[str, ...], bool]] = {
                "its Build": ((own,), True), "its Build and a hold Card": ((own, "t_hold"), True),
                "no parent": ((), False), "another Build of the Unit": ((other,), False),
                "two Builds": ((own, other), False), "another Unit's Build": (("t_bu2",), False),
                "its Build and another Unit's": ((own, "t_bu2"), False),
                "an unknown parent beside it": ((own, "t_gone"), False)}
            for name, (parents, binds) in links.items():
                tasks, runs, rows = fixture(cid)
                tasks += [{**card("t_hold", "code", 20, unit=None), "skills": "[]", "title": "hold"},
                          card("t_bu2", "build", 21, unit="u2", header=BUILD)]
                by_id(tasks, linked)["parents"] = parents
                with tc.subTest(path=path, card=linked, parents=name):
                    tc.assertEqual(eligible(tasks, runs, rows)["optional"], [fid] if binds else [])


# A conflicting associated Build report (`superseded`'s ``build``), crossed with both roles.
BUILD_REPORT_CONFLICTS: dict[str, dict[str, Any]] = {
    "another Change": {"pr_number": 8}, "another head": {"head_sha": SHA1}, "another Repository": {"repo": "acme/other"},
    "another Workstream": {"workstream": OTHER_WS}, "another Unit": {"unit": "u2"},
    "an unlinked local target": {"branch": "feat", "base_branch": "main"}, "no Change": {"pr_number": None},
    "local mode": {"target_mode": "local"}}
# Specialist deciders whose result or header is not that reviewer's on the same Change: they decide nothing.
INVALID_DECIDERS: dict[str, Callable[[Round], None]] = {
    "another reviewer": lambda r: set_report(r[1], "t_s3", reviewer_id="not-sec"),
    "another head": lambda r: set_report(r[1], "t_s3", head_sha=SHA1),
    "another Change": lambda r: edit_header(by_id(r[0], "t_s3"), lambda h: h.replace("#7`", "#8`")),
    "an unpublished target": lambda r: edit_header(by_id(r[0], "t_s3"), lambda h: h + "- Change: none\n"),
    "no evidence": lambda r: set_report(r[1], "t_s3", prior_findings=[{"id": "t_s2#1", "status": "fixed"}])}


def assert_specialist_status(tc: unittest.TestCase) -> None:
    """A conflicting associated Build report never qualifies a specialist finding. A specialist pass, matching or
    conflicting, retires nothing in either role (a required finding stays owed); only that reviewer's valid later
    result on the same Change recording the id ``fixed`` with evidence fixes it, an explicit ``open`` keeps it open, and
    an invalid decider decides nothing. A built-in advisory likewise needs its explicit recorded status."""
    for name, meta in BUILD_REPORT_CONFLICTS.items():
        tasks, runs, rows = lane_round("t_s2")
        set_report(runs, "t_b2", **meta)
        with tc.subTest(source_build=name):
            tc.assertEqual(eligible(tasks, runs, rows)["optional"], [])
    for source in ("required", "advisory"):
        sev = "blocking" if source == "required" else "non-blocking"
        for decider in ("required", "advisory"):
            cases: dict[str, tuple[dict[str, Any], Optional[str], Optional[Callable[[Round], None]], str]] = {
                "a matching pass": ({}, None, None, "open"),
                **{f"a pass beside {n}": ({"build": m}, None, None, "open") for n, m in BUILD_REPORT_CONFLICTS.items()},
                "a conflicting round": ({}, None, lambda r: r[2][-1]["evidence"].update(branch="other",
                                                                                        base_branch="dev"), "open"),
                "an explicit open": ({}, "open", None, "open"), "an evidenced fix": ({}, "fixed", None, "fixed"),
                **{f"a fix by {n}": ({}, "fixed", e, "open") for n, e in INVALID_DECIDERS.items()}}
            for name, (over, mark, edit, want) in cases.items():
                found = superseded(source, decider, **over)
                if mark is not None:
                    mark_prior(found[0], found[1], "t_s3", "t_s2#1", sev, mark)
                if edit is not None:
                    edit(found)
                with tc.subTest(source=source, decider=decider, decider_evidence=name):
                    tc.assertEqual(ledger_of(*found)["t_s2#1"], (want, sev))
                    if want == "open":  # never a reason (its round verified an older Build), still a repair owed
                        tc.assertEqual(eligible(*found), unbound("t_s2#1", owed=source == "required"))
    for mark, want in (("open", "open"), ("fixed", "fixed")):
        tasks, runs, rows = prior_round("t_c2")
        set_report(runs, "t_c2", prior_findings=[{"id": "t_c1#1", "status": mark, "evidence": "re-ran it"}])
        tc.assertEqual(ledger_of(tasks, runs)["t_c1#1"][0], want)
    tc.assertEqual(eligible(tasks, runs, rows), NONE_OPEN)


def assert_admission(tc: unittest.TestCase) -> None:
    """Owed findings are obligations, never a reason by themselves: a blocking Code or Behavior finding, or a required
    specialist's, admits a Retry only when bound; a conflicting one stays owed without a reason, whatever the round's
    verdict, and a Mechanical Verification finding stays an independent reason."""
    for cid in LANES:
        for name, conflict in {"bound": None, "another full head": {"head_sha": SHA3},
                               "a local target": UNRELATED_LOCAL, "local mode": {"target_mode": "local"},
                               "no Unit": {"unit": None}}.items():
            tasks, runs, rows = lane_round(cid)
            if cid == "t_s2":
                by_id(tasks, cid)["body"] = by_id(tasks, cid)["body"].replace("role=`advisory`", "role=`required`")
                _evidence(rows)["specialists"]["reviewers"][0]["role"] = "required"
            else:
                finding = {**(ADVICE if cid == "t_c2" else BEHAVIOR_ADVICE), "severity": "blocking"}
                set_report(runs, cid, verdict="reject", findings=[finding])
            if conflict:
                set_report(runs, cid, **conflict)
            local = name in ("a local target", "local mode")
            with tc.subTest(lane=cid, evidence=name):
                tc.assertEqual(eligible(tasks, runs, rows), admitted(owed=(f"{cid}#1",)) if conflict is None
                               else unbound(f"{cid}#1", owed=True, local=local))
    for verdict in ("pass", "reject", "inconclusive"):
        tasks, runs, rows = lane_round("t_c2")
        _evidence(rows)["pr_number"] = 8
        set_report(runs, "t_c2", verdict=verdict)
        with tc.subTest(round_change=8, verdict=verdict):
            tc.assertEqual(eligible(tasks, runs, rows), unbound("t_c2#1"))
    ledger = {"entries": [{"id": "d_m#1", "lane": "mechanical", "kind": "code", "severity": "blocking",
                           "status": "open", "status_reports": [], "source": {"receipt_id": "d_m", "ordinal": 1}}]}
    tc.assertEqual(ra.retry_eligibility(ledger, tasks=[], runs={}, rounds=[], repo=SLUG, workstream=WS, unit="u1"),
                   admitted(owed=("d_m#1",)))


class TestRetryEligibilityBinding(unittest.TestCase):
    """Pure core: numbered-Change binding, first panel member aliases, selected-run validation, board links, local
    targets, admission and specialist status."""

    def test_retry_eligibility_complete_numbered_evidence_binds_and_any_gap_or_difference_refuses(self):
        assert_complete_evidence(self)

    def test_retry_eligibility_a_pull_request_round_beside_a_local_declaration_refuses(self):
        assert_round_target(self)

    def test_retry_eligibility_a_local_target_never_binds(self):
        assert_local_target(self)

    def test_retry_eligibility_specialist_status_needs_a_recorded_status_not_a_pass(self):
        assert_specialist_status(self)

    def test_retry_eligibility_a_source_binds_only_through_its_board_link_to_the_rounds_build(self):
        assert_board_links(self)

    def test_retry_eligibility_owed_findings_are_reasons_only_when_bound(self):
        assert_admission(self)

    def test_retry_eligibility_every_panel_member_binds_once_through_its_round(self):
        for on, finding in (("t_c2", ADVICE), ("t_h2", BEHAVIOR_ADVICE), ("t_c3", ADVICE), ("t_h3", BEHAVIOR_ADVICE)):
            tasks, runs, rows = bound_round(None)
            panel(on, finding)(tasks, runs, rows)
            with self.subTest(on=on):
                self.assertEqual(eligible(tasks, runs, rows), admitted((f"{on}#1",)))
        self.assertEqual(ra.round_cards(rows[0]).count(("t_c2", "code")), 1)

    def test_retry_eligibility_conflicting_panel_rows_memberships_and_duplicates_still_refuse(self):
        def lanes(rows: list[Any]) -> list[dict[str, Any]]:
            return _evidence(rows)["panel_lanes"]

        broken: dict[str, Callable[[list[Any]], Any]] = {
            "a top-level pair other than the first member's": lambda rows: _evidence(rows).update(
                verify_code_task_id="t_c3"),
            "a member listed twice": lambda rows: lanes(rows)[1].update(verify_code_task_id="t_c2"),
            "a Card in two lanes": lambda rows: lanes(rows)[0].update(verify_behavior_task_id="t_c2"),
            "a second round": lambda rows: rows.append({**rows[0], "id": "d_r2"}),
            "a newer round of the same Build": lambda rows: rows.append({**rows[0], "id": "d_r2", "evidence": {}}),
        }
        for name, edit in broken.items():
            tasks, runs, rows = bound_round(None)
            panel("t_c2", ADVICE)(tasks, runs, rows)
            edit(rows)
            with self.subTest(name):
                self.assertEqual(eligible(tasks, runs, rows), unbound("t_c2#1"))
        for key in ("verify_blackbox_task_id", "blackbox_card_id", "behavior_card_id"):
            tasks, runs, rows = bound_round()
            _evidence(rows)[key] = "t_c2"  # a legacy membership naming the Code Check Card as the Behavior Check
            with self.subTest(legacy=key):
                self.assertEqual(eligible(tasks, runs, rows), unbound("t_c2#1"))
            _evidence(rows)[key] = "t_h2"  # the same Card under both keys is one membership
            self.assertEqual(eligible(tasks, runs, rows), admitted(("t_c2#1",)))
        self.assertEqual([e[1] for e in rounds.round_card_entries({"verify_behavior_task_id": "a",
                                                                   "blackbox_card_id": "b"})], ["conflict"] * 2)

    def test_retry_eligibility_every_source_agreeing_on_a_malformed_value_still_names_no_change(self):
        good = {"repo": REPO, "workstream": WS, "unit": "u1", "change": 7, "head": SHA2}
        self.assertEqual(rounds.numbered_change([(good, rounds.NUMBERED)] * 2)[1], None)  # the control
        for key, bad in (("change", 0), ("change", "7"), ("change", True), ("head", "abc"), ("head", "A" * 40),
                         ("unit", " "), ("repo", 7)):
            with self.subTest(**{key: bad}):  # agreement never makes a malformed identity a numbered Change
                self.assertEqual(rounds.numbered_change([({**good, key: bad}, rounds.NUMBERED)] * 2),
                                 (None, rounds.NO_IDENTITY))

    def test_retry_eligibility_only_a_completed_consistent_newest_selected_run_binds(self):
        for cid in LANES:
            for name, meta in {"another full head": {"head_sha": SHA3}, "no head": {"head_sha": None},
                               "another Change": {"pr_number": 8}, "another Repository": {"repo": "acme/other"},
                               "a branch target": {"pr_number": None, "branch": "feat"}}.items():
                tasks, runs, rows = lane_round(cid)
                self.assertEqual(eligible(tasks, runs, rows)["optional"], [f"{cid}#1"])  # the consistent control
                set_report(runs, cid, **meta)
                with self.subTest(cid=cid, report=name):
                    self.assertEqual(eligible(tasks, runs, rows)["optional"], [])
            for name, newer in {"a crashed run": None, "a newer completed run without a Verdict": 99,
                                "a newer run without an id": None, "a newer run of no recorded id": "none"}.items():
                tasks, runs, rows = lane_round(cid)
                if name == "a crashed run":
                    runs[cid][0]["outcome"] = "crashed"
                else:
                    runs[cid].append({"metadata": json.dumps({"note": "re-run"}), "outcome": "completed",
                                      "id": None if newer in (None, "none") else newer})
                with self.subTest(cid=cid, run=name):
                    self.assertEqual(eligible(tasks, runs, rows)["optional"], [])
        tasks, runs, rows = bound_round()
        # Each source edit breaks one check alone: the id names another ordinal, or the ordinal (with a matching id)
        # is past the selected run's findings.
        for fid, ordinal in (("t_c2#1", 2), ("t_c2#9", 1), ("t_c2#2", 2)):
            ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
            entry = ledger["entries"][-1]
            entry["id"], entry["source"]["ordinal"] = fid, ordinal
            with self.subTest(id=fid, ordinal=ordinal):
                self.assertEqual(ra.retry_eligibility(ledger, tasks=tasks, runs=runs, rounds=rows, repo=SLUG,
                                                      workstream=WS, unit="u1"), unbound(fid))

    def test_retry_eligibility_a_prior_open_report_binds_only_through_its_own_consistent_run_and_origin(self):
        for cid in ("t_c2", "t_h2"):
            fid = "t_c1#1" if cid == "t_c2" else "t_h1#1"
            old = fid[:4]
            cases: dict[str, tuple[Callable[[Round], None], list[str]]] = {
                "its own report": (lambda r: None, [fid]),
                "another head": (lambda r, c=cid: set_report(r[1], c, head_sha=SHA3), []),
                "an unrelated local branch": (lambda r, c=cid: set_report(r[1], c, **UNRELATED_LOCAL), []),
                "an originating report of another Change": (lambda r, o=old: set_report(r[1], o, pr_number=8), []),
                "an originating report with no Repository": (lambda r, o=old: set_report(r[1], o, repo=None), []),
                "an originating local branch": (lambda r, o=old: set_report(r[1], o, branch="feat"), []),
                "an originating Build report of another Change": (lambda r: set_report(r[1], "t_b1", pr_number=8), []),
                "an originating round of another Change": (lambda r: r[2][-1]["evidence"].update(pr_number=8), []),
                "an originating round of another Build": (lambda r: r[2][-1].update(card_id="t_b2"), []),
                "no originating round": (lambda r: r[2].pop(), []),
                "an originating round that moved": (lambda r: r[2].append({**r[2][-1], "id": "d_r3", "evidence": {}}),
                                                    [])}
            for name, (edit, want) in cases.items():
                found = prior_round(cid)
                edit(found)
                with self.subTest(cid=cid, report=name):
                    self.assertEqual(eligible(*found)["optional"], want)

    def test_retry_eligibility_an_unrelated_advisory_pass_keeps_a_required_rejection_owed(self):
        other = HEADER.replace(SHA2, SHA3).replace("#7", "#8") + SPECIALIST.format(role="advisory")
        tasks = [card("t_b1", "build", 0), card("t_s1", "specialist", 1, header=HEADER + SPECIALIST.format(role="required")),
                 card("t_other", "specialist", 2, header=other)]
        runs = {"t_s1": [run("reject", ["leak"], reviewer_id="sec", head_sha=SHA2, reason="unsafe")],
                "t_other": [run("pass", [], reviewer_id="not-sec", head_sha=SHA3, reason="unrelated")]}
        groups = fl.ledger_groups(fl.build_findings_ledger(tasks, runs, [], unit="u1"))
        self.assertEqual([(e["id"], e["status"]) for e in groups[fl.GROUP_OPEN_CODE]], [("t_s1#1", "open")])

    def test_retry_eligibility_advice_is_optional_and_a_blocking_code_finding_stays_owed(self):
        self.assertEqual(eligible(*bound_round()), admitted(("t_c2#1",)))
        ledger = fl.build_findings_ledger(*bound_round()[:2], [], unit="u1")
        self.assertEqual([e["id"] for e in fl.ledger_groups(ledger)[fl.GROUP_OPEN_CODE]], [])
        blocking = {**ADVICE, "severity": "blocking"}
        self.assertEqual(eligible(*bound_round(blocking)), admitted(owed=("t_c2#1",)))

    def test_retry_eligibility_a_card_declaring_a_repeated_or_malformed_identity_binds_in_no_lane(self):
        """Every lane's source Card: a repeated, malformed or indented header declaration, or a Workstream other
        than its board's, binds nothing."""
        edits: dict[str, Callable[[str], str]] = {
            "a second Workstream": lambda h: h + f"- Workstream: `{OTHER_WS}`\n",
            "its Workstream twice": lambda h: h + f"- Workstream: `{WS}`\n",
            "a malformed Workstream": lambda h: h.replace(f"`{WS}`", WS),
            "a second Repository": lambda h: h + "- Repository: `acme/other` (`/y`)\n",
            "a second Pull Request": lambda h: h + f"- Pull Request: `{REPO}#8`\n",
            "its Pull Request twice": lambda h: h + f"- Pull Request: `{REPO}#7`\n",
            "a malformed Pull Request": lambda h: h.replace(f"`{REPO}#7`", f"{REPO}#7"),
            "another Repository's Pull Request": lambda h: h.replace(f"`{REPO}#7`", "`acme/other#7`"),
            "a second Expected HEAD SHA": lambda h: h + f"- Expected HEAD SHA: `{SHA3}`\n",
            "a short Expected HEAD SHA": lambda h: h.replace(f"`{SHA2}`", f"`{SHA2[:12]}`"),
            "an indented stamp": lambda h: h + f"  - Workstream: `{WS}`\n",
            "its Unit twice": lambda h: h + "- Unit: `u1`\n"}
        for cid in LANES:
            for name, edit in {**edits, "a Card on another Workstream's board": None}.items():
                tasks, runs, rows = lane_round(cid)
                if edit is None:
                    by_id(tasks, cid).update(workstream=OTHER_WS)
                else:
                    edit_header(by_id(tasks, cid), edit)
                with self.subTest(lane=cid, header=name):
                    self.assertEqual(eligible(tasks, runs, rows), unbound(f"{cid}#1"))
        self.assertIs(rounds.header_declarations("## X\n- Unit: `u1`\n- Unit: `u1`\n")["unit"], rounds.INVALID)
        self.assertEqual(rounds.round_card_entries({"verify_code_task_id": "", "verify_behavior_task_id": "t_h"}),
                         [("t_h", "behavior", None)])
        self.assertEqual(rounds.round_card_entries({"specialists": {"reviewers": [{"card_id": ""}]}}), [])
        self.assertIsNone(ra._run_of({"t_c2": [{"id": None}]}, "t_c2", None))  # no recorded run id selects nothing

    def test_retry_eligibility_a_build_reporting_a_conflicting_identity_binds_nothing(self):
        """The current Build's report: its Change by number (and any URL), its head and Repository must be the
        round's; an unfinished newest Build run binds nothing."""
        binds = {"Change 7": {}, "Change 7's URL beside its number": {"published_pr": PULL.format(7)},
                 "only Change 7's URL": {"pr_number": None, "published_pr": PULL.format(7)}}
        conflicts = {"Change 8 beside Change 7's URL": {"pr_number": 8, "published_pr": PULL.format(7)},
                     "Change 7 beside Change 8's URL": {"published_pr": PULL.format(8)},
                     "another Repository's URL": {"pr_number": None, "published_pr": "https://github.com/acme/other/pull/7"},
                     "a malformed Change": {"pr_number": "7"}, "a malformed URL": {"published_pr": "not a url"},
                     "a malformed Repository": {"repo": 7}}
        for cid in LANES:
            for name, meta in {**binds, **conflicts}.items():
                tasks, runs, rows = lane_round(cid)
                set_report(runs, "t_b2", **meta)
                with self.subTest(lane=cid, build=name):
                    self.assertEqual(eligible(tasks, runs, rows)["optional"], [f"{cid}#1"] if name in binds else [])
            tasks, runs, rows = lane_round(cid)
            runs["t_b2"].append({**run(head_sha=SHA2, **CHANGE), "id": 99, "outcome": "crashed"})
            with self.subTest(lane=cid, build="a crashed newest run"):
                self.assertEqual(eligible(tasks, runs, rows)["optional"], [])

    def test_retry_eligibility_specialist_results_bind_only_their_rostered_reviewer(self):
        for name, meta in {"another reviewer": {"reviewer_id": "x"}, "another head": {"head_sha": SHA1},
                           "a blank finding": {"findings": [" "]}, "a finding that is no text": {"findings": [{}]},
                           "a blank reason": {"reason": " "}}.items():
            with self.subTest(specialist=name):
                self.assertEqual(eligible(*bound_round(None, specialist={**SEC, **meta}))["optional"], [])
        for verdict in ("pass", "inconclusive"):  # notes beside a pass or an inconclusive are no rejection at all
            with self.subTest(verdict=verdict):
                self.assertEqual(eligible(*bound_round(None, specialist={**SEC, "verdict": verdict})), NONE_OPEN)
        for name, value in {"role": "required", "brief_sha256": "b" * 64, "id": "other"}.items():
            tasks, runs, rows = bound_round(None, specialist=SEC)
            _evidence(rows)["specialists"]["reviewers"][0][name] = value
            with self.subTest(roster=name):
                self.assertEqual(eligible(tasks, runs, rows), unbound("t_s2#1"))
        for name, extra in {"the reviewer twice": {"id": "sec", "card_id": "t_x"},
                            "the Card twice": {"id": "ops", "card_id": "t_s2"}}.items():
            tasks, runs, rows = bound_round(None, specialist=SEC)
            _evidence(rows)["specialists"]["reviewers"].append({"role": "advisory", "brief_sha256": "c" * 64, **extra})
            with self.subTest(roster=name):
                self.assertEqual(eligible(tasks, runs, rows), unbound("t_s2#1"))
