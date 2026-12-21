"""Retry eligibility pure-core cases (#651, owner decisions `d_61e8b5e4f4d1` and `d_670f1fb5f865`): only a required
specialist's rejection or a Code Check rejection with an open blocking code finding (fresh, or an earlier blocker it
validly reports still open) qualifies, and only when every source names one numbered Change at one full head on its
own; advice, an advisory specialist and Behavior Check never do. Specialist status changes only through the same
required reviewer's valid per-id report. First panel member aliases, selected-run validation, board links, local
targets, admission, prior-open stamps and the Build header stamps, with the bound-round fixtures they share.

Not a ``test_*`` module: `tests.test_retry_limit` (the `mutation-core` suite of `retry_assessment.py`) and
`tests.test_findings_ledger` (that of `rounds.py` and `findings_ledger.py`) import `TestRetryEligibilityBinding` so
the full suite and each mutation run execute it; `tests.test_retry_eligibility` holds the public-tool spawns, the
focused `TestNumberedRetry` targets (each running one of the ``assert_*`` matrices below) and negative controls.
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
from tests._ledger_fixtures import POLICY_REVISION, REPO, SHA1, SHA2, SHA3, SHA4, WS, card, run  # noqa: E402
from tests._ledger_fixtures import SPECIALIST as UNPOLICIED  # noqa: E402

BLOCKER = {"rule": "bound", "kind": "code", "severity": "blocking", "issue": "the bound is checked after use"}
ADVICE = {"rule": "advice", "kind": "code", "severity": "non-blocking", "issue": "could be tidier"}
BEHAVIOR_BLOCKER = {"rule": "b", "kind": "code", "severity": "blocking", "input": "i", "observed": "o", "expected": "e"}
Round = tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], list[dict[str, Any]]]

# The registry entry, its forge and effective host resolved by the shell (`guards.registered_scope`), its slug an
# unambiguous alias.
SLUG = {"slug": "svc", "repo": REPO, "forge": "github", "host": "github.com", "aliases": ["svc"]}
# The reviewer Card's stamp of the recorded policy revision (`_ledger_fixtures.POLICY_REVISION`).
SPECIALIST = UNPOLICIED.replace("policy=`none`", f"policy=`{POLICY_REVISION}`")
# What every report of Change 7 states beside its full head (the producers ask each Card for exactly these).
CHANGE = {"repo": REPO, "pr_number": 7, "workstream": WS, "unit": "u1"}


def header(head: str, pr: int = 7) -> str:
    """A Build or Verify Card's trusted target stamps for Change ``pr`` at ``head`` (a Build's: its numbered handoff,
    `orchestrator.build.stamp_build_target`)."""
    return (f"- Repository: `{REPO}` (`/x`)\n- Pull Request: `{REPO}#{pr}`\n- Expected HEAD SHA: `{head}`\n"
            f"- Workstream: `{WS}`\n")


HEADER = header(SHA2)
SEC = {"verdict": "reject", "reviewer_id": "sec", "head_sha": SHA2, "reason": "unsafe", "findings": ["leak"], **CHANGE}
NONE_OPEN: dict[str, list[str]] = {"owed": [], "reasons": [], "non_code_only": [], "ineligible": [],
                                   "local_target": []}
UNRELATED_LOCAL = {"branch": "other-change", "base_branch": "other-base"}
PULL = "https://github.com/" + REPO + "/pull/{}"
OTHER_WS, LANES = "other-workstream", ("t_c2", "t_s2")
LOCAL = (f"- Repository: `{REPO}` (`/x`)\n- Local branch target: `feat` (base=`main`, head=`{SHA2}`)\n"
         f"- Expected HEAD SHA: `{SHA2}`\n- Workstream: `{WS}`\n")


def without(finding: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: v for k, v in finding.items() if k not in keys}


def admitted(*reasons: str, owed: Optional[tuple[str, ...]] = None) -> dict[str, list[str]]:
    """The eligibility of a request whose ``reasons`` qualify (each a repair owed unless ``owed`` says otherwise)."""
    return {**NONE_OPEN, "owed": list(reasons if owed is None else owed), "reasons": list(reasons)}


def refused(*ids: str, owed: tuple[str, ...] = (), local: tuple[str, ...] = ()) -> dict[str, list[str]]:
    """The eligibility of a request whose open findings ``ids`` give no reason (``owed`` of them repairs)."""
    return {**NONE_OPEN, "owed": list(owed), "ineligible": list(ids), "local_target": list(local)}


def bound_round(code: Optional[dict[str, Any]] = BLOCKER, *, verdict: str = "reject",
                specialist: Optional[dict[str, Any]] = None, role: str = "required",
                behavior: tuple[str, list[Any]] = ("pass", [])) -> Round:
    """``(tasks, runs, spawn_verify rows)``: Build ``t_b2`` of Change 7 at ``SHA2`` verified by the one recorded round
    of Code Check ``t_c2`` (``verdict`` with ``code``), Behavior Check ``t_h2`` and reviewer ``sec``'s (``role``)
    Card ``t_s2`` (``specialist``: its completion; ``None``: no reviewer), each linked to ``t_b2``. Every source
    states Change 7 completely on its own, the Build header too (its numbered handoff)."""
    extra = (("t_s2", "specialist", 5, SPECIALIST.format(role=role)),) if specialist else ()
    tasks = [card("t_b1", "build", 0, header=header(SHA1)), card("t_c1", "code", 1, header=header(SHA1)),
             card("t_b2", "build", 2, header=HEADER), *(card(cid, kind, n, header=HEADER + more) for cid, kind, n, more in (
                 ("t_c2", "code", 3, ""), ("t_h2", "behavior", 4, ""), *extra))]
    for t in tasks[3:]:
        t["parents"] = ("t_b2",)
    runs = {"t_b1": [run(head_sha=SHA1, **CHANGE)], "t_b2": [run(head_sha=SHA2, **CHANGE)],
            "t_c1": [run("pass", [], head_sha=SHA1, **CHANGE)],
            "t_c2": [run(verdict, [code] if code is not None else [], head_sha=SHA2, **CHANGE)],
            "t_h2": [run(*behavior, head_sha=SHA2, **CHANGE)], **({"t_s2": [run(**specialist)]} if specialist else {})}
    runs = {cid: [{**r, "id": n} for r in rs] for n, (cid, rs) in enumerate(runs.items(), start=1)}
    roster = {"schema_version": 1, "policy_revision": POLICY_REVISION, "base_branch": "main", "reviewers": [
        {"id": "sec", "role": role, "brief_sha256": "a" * 64, "card_id": "t_s2"}]}
    evidence = {"pr_number": 7, "target_mode": "pr", "branch": None, "base_branch": None, "head_sha": SHA2,
                "unit": "u1", "verify_code_task_id": "t_c2", "verify_behavior_task_id": "t_h2",
                **({"specialists": roster} if specialist else {})}
    return tasks, runs, [{"id": "d_r1", "decision": "spawn_verify", "repo_slug": "svc", "card_id": "t_b2",
                          "workstream": WS, "evidence": evidence}]


def evidence_of(tasks: list[Any], runs: dict[str, Any], rows: list[Any], **over: Any) -> rounds.Evidence:
    args: dict[str, Any] = {"repo": SLUG, "workstream": WS, "unit": "u1", **over}
    return rounds.Evidence(tasks, runs, rows, args["repo"], args["workstream"], args["unit"])


def ledger(tasks: list[Any], runs: dict[str, Any], rows: list[Any], **over: Any) -> dict[str, Any]:
    """The Unit's ledger built with the binding of its recorded ``rows`` (`rounds.binder`), as the shell builds it."""
    bound = rounds.binder(evidence_of(tasks, runs, rows, **over))
    return fl.build_findings_ledger(tasks, runs, [], unit="u1", bind=bound)


def eligible(tasks: list[dict[str, Any]], runs: dict[str, Any], rows: list[dict[str, Any]], **over: Any
             ) -> dict[str, list[str]]:
    ev = evidence_of(tasks, runs, rows, **over)
    bound = rounds.binder(ev)
    return ra.retry_eligibility(fl.build_findings_ledger(tasks, runs, [], unit="u1", bind=bound), ev, bound)


def ledger_of(tasks: list[Any], runs: dict[str, Any], rows: list[Any]) -> dict[str, tuple[str, str]]:
    """Each ledger entry's ``(status, severity)``."""
    return {e["id"]: (e["status"], e["severity"]) for e in ledger(tasks, runs, rows)["entries"]}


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
    ``t_h2``, also at the top level; member 1: ``t_c3`` / ``t_h3``) with ``finding`` on Card ``on``'s rejection."""
    from factonio.orchestrator.verify import LANE_ID_KEYS, LANE_MODEL_KEYS, blackbox_fields
    from factonio.orchestrator.verify_cards import verify_models, verify_task_ids

    def tag(vendor: str) -> str:
        return f"- Verification panel: `vp_x` (rigor=`high`, vendor=`{vendor}`, model=`m`)\n"

    def change(tasks: list[Any], runs: dict[str, Any], rows: list[Any]) -> None:
        for cid in ("t_c2", "t_h2"):
            edit_header(by_id(tasks, cid), lambda h: h + tag("openai"))
        for cid, kind, n in (("t_c3", "code", 6), ("t_h3", "behavior", 7)):
            tasks.append({**card(cid, kind, n, header=HEADER + tag("anthropic")), "parents": ("t_b2",)})
            runs[cid] = [{**run("pass", [], head_sha=SHA2, **CHANGE), "id": 20 + n}]
        set_report(runs, on, verdict="reject", findings=[finding])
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
    title, _, block = head.partition("\n")
    task["body"] = f"{title}\n{edit(block + chr(10))}\n## Unit\n{rest}"


def lane_round(cid: str, *, local: bool = False, finding: Optional[dict[str, Any]] = None,
               role: str = "required") -> Round:
    """`bound_round` whose only finding is on ``cid``: a Code Check ``t_c2`` rejection (``finding``, default a
    blocker), a Behavior Check ``t_h2`` rejection (default a blocking code finding) or reviewer ``sec``'s (``role``)
    ``t_s2`` rejection; ``local``: the same evidence on local branch ``feat`` (base ``main``) at ``SHA2`` (Build,
    round and every Verify Card header and report)."""
    tasks, runs, rows = bound_round((BLOCKER if finding is None else finding) if cid == "t_c2" else None,
                                    specialist=SEC if cid == "t_s2" else None, role=role,
                                    behavior=("reject", [BEHAVIOR_BLOCKER if finding is None else finding])
                                    if cid == "t_h2" else ("pass", []))
    if local:
        for t in tasks:
            t["body"] = t["body"].replace(HEADER, LOCAL)
        for c in ("t_b2", "t_c2", "t_h2", "t_s2"):
            if c in runs:
                set_report(runs, c, pr_number=None, branch="feat", base_branch="main")
        _evidence(rows).update(target_mode="local", pr_number=None, branch="feat", base_branch="main")
    return tasks, runs, rows


def stamp_prior(task: dict[str, Any], fid: str, kind_severity: str, source: str, head: str) -> None:
    """``task``'s trusted header lists prior finding ``fid`` (``kind/severity``) read from run ``source`` at ``head``."""
    edit_header(task, lambda h: h + f"- Prior findings: `{fid}`={kind_severity}\n"
                + f"- Prior finding sources: `{fid}`=`{source}`@`{head}`\n")


def prior_round(cid: str, *, local: bool = False) -> Round:
    """`lane_round` with no finding of its own: Card ``cid`` (``t_c2`` / ``t_h2``) rejects reporting its earlier
    same-lane Card's (``t_c1`` / ``t_h1``, of Change 7 at ``SHA1``, linked to Build ``t_b1`` and listed by that Build's
    own recorded round ``d_r0``, the last row) blocking finding still open, its stamps naming that id and run."""
    tasks, runs, rows = lane_round("", local=local)
    old, finding = ("t_c1", BLOCKER) if cid == "t_c2" else ("t_h1", BEHAVIOR_BLOCKER)
    if old == "t_h1":
        tasks.insert(2, card("t_h1", "behavior", 1, header=header(SHA1)))
    by_id(tasks, old)["parents"] = ("t_b1",)
    runs[old] = [{**run("reject", [finding], head_sha=SHA1, **CHANGE), "id": 90}]
    stamp_prior(by_id(tasks, cid), f"{old}#1", "code/blocking", "90", SHA1)
    set_report(runs, cid, verdict="reject", prior_findings=[{"id": f"{old}#1", "status": "open", "evidence": "ran it"}])
    key = "verify_code_task_id" if old == "t_c1" else "verify_behavior_task_id"
    rows.append({**rows[0], "id": "d_r0", "card_id": "t_b1", "evidence": {
        **{k: v for k, v in _evidence(rows).items() if not k.startswith("verify_")}, "head_sha": SHA1, key: old}})
    return tasks, runs, rows


# ``(path, fixture, the finding it may qualify)``: the qualifying sources, then negative controls with the same
# complete evidence that never qualify (Behavior Check, advice, an advisory specialist, a Behavior prior-open report).
IDENTITY_PATHS: dict[str, tuple[str, Callable[..., Round], str]] = {
    "code": ("t_c2", lane_round, "t_c2#1"), "specialist": ("t_s2", lane_round, "t_s2#1"),
    "prior-open code": ("t_c2", prior_round, "t_c1#1")}
CONTROLS: dict[str, tuple[Callable[[], Round], str, tuple[str, ...]]] = {
    "Behavior Check blocker": (lambda: lane_round("t_h2"), "t_h2#1", ("t_h2#1",)),
    "Behavior Check prior-open blocker": (lambda: prior_round("t_h2"), "t_h1#1", ("t_h1#1",)),
    "Code Check advice on a rejection": (lambda: lane_round("t_c2", finding=ADVICE), "t_c2#1", ()),
    "Code Check advice on a pass": (lambda: bound_round(ADVICE, verdict="pass"), "t_c2#1", ()),
    "a blocking code finding on a Code Check pass": (lambda: bound_round(BLOCKER, verdict="pass"), "t_c2#1", ("t_c2#1",)),
    "an advisory specialist rejection": (lambda: lane_round("t_s2", role="advisory"), "t_s2#1", ())}


def behavior_in_code_slot(found: Round) -> Round:
    """``found`` with its Code Check slot ``t_c2`` holding a Behavior Check Card (its own lane: never a Code Check
    report, whatever the round recorded)."""
    by_id(found[0], "t_c2")["skills"] = by_id(found[0], "t_h2")["skills"]
    return found


def reasons_after(path: str, edit: Optional[Callable[[Round], None]] = None, *, local: bool = False,
                  **over: Any) -> list[str]:
    cid, fixture, _ = IDENTITY_PATHS[path]
    found = fixture(cid, local=local)
    if edit is not None:
        edit(found)
    return eligible(*found, **over)["reasons"]


def assert_controls(tc: unittest.TestCase) -> None:
    """Complete evidence on a non-qualifying source never authorizes a Retry; a blocker stays owed."""
    for name, (make, fid, owed) in CONTROLS.items():
        with tc.subTest(control=name):
            tc.assertEqual(eligible(*make()), refused(fid, owed=owed))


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
# its registered slug's); a round may also declare its ``repo``, which must then agree. A Build header states all of
# them: a legacy one missing its Pull Request or head stamp binds nothing.
REQUIRED: dict[str, tuple[str, ...]] = {
    "round": ("workstream", "unit", "change", "head"), "Build header": rounds.NUMBERED,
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
# Repository on its forge and host.
ALTERNATES: dict[str, tuple[dict[str, Any], bool]] = {
    "its own Change's URL": ({"published_pr": PULL.format(7)}, True),
    "another Change's URL": ({"published_pr": PULL.format(8)}, False),
    "another Repository's URL": ({"pr_url": "https://github.com/acme/other/pull/7"}, False),
    "another forge's URL": ({"pr_url": "https://gitlab.com/acme/svc/-/merge_requests/7"}, False),
    "another host's URL": ({"published_pr": "https://ghe.example.com/acme/svc/pull/7"}, False),
    "another forge": ({"forge": "gitlab"}, False), "another host": ({"host": "ghe.example.com"}, False),
    "its own host": ({"host": "github.com"}, True), "a malformed URL": ({"pr_url": "not a url"}, False),
    "a malformed Change": ({"pr_number": "7"}, False), "Change 0": ({"pr_number": 0}, False),
    "its own change_id": ({"change_id": 7}, True), "another change_id": ({"change_id": 8}, False),
    "another mr_number": ({"mr_number": 8}, False), "a branch-name change_id": ({"change_id": "feat"}, False),
    "change_id 0": ({"change_id": 0}, False),
    "a short head": ({"head_sha": SHA2[:12]}, False), "a blank Workstream": ({"workstream": " "}, False),
    "a NUL in the Unit": ({"unit": "u1\x00"}, False)}
REPORT_MODES: dict[str, tuple[dict[str, Any], bool]] = {"pr mode": ({"target_mode": "pr"}, True),
                                                         "another mode": ({"target_mode": "bogus"}, False)}
# The request's registered scope (`guards.registered_scope`), ``(over, binds)``.
REQUESTS: dict[str, tuple[dict[str, Any], bool]] = {
    "another Workstream": ({"workstream": OTHER_WS}, False), "the implicit Unit": ({"unit": None}, False),
    "an unresolved forge": ({"repo": {**SLUG, "forge": ""}}, False), "no host": ({"repo": {**SLUG, "host": None}}, False),
    "a self-hosted registry entry": ({"repo": {**SLUG, "host": "ghe.example.com"}}, True),
    "a self-hosted GitLab entry": ({"repo": {**SLUG, "forge": "gitlab", "host": "gitlab.internal"}}, True)}
GHE_PULL = "https://ghe.example.com/acme/svc/pull/7"
# Each self-hosted request's own Change URL, then the same path and number on the forge's public host (t_9f9c74f9).
SELF_HOSTED = {"a self-hosted registry entry": (GHE_PULL, PULL.format(7)),
               "a self-hosted GitLab entry": ("https://gitlab.internal/acme/svc/-/merge_requests/7",
                                              "https://gitlab.com/acme/svc/-/merge_requests/7")}


def _alternate(where: str, meta: dict[str, Any]) -> Callable[[Round], None]:
    def edit(r: Round) -> None:
        if where == "round":
            _evidence(r[2]).update(meta)
        else:
            set_report(r[1], where, **meta)
    return edit


def assert_complete_evidence(tc: unittest.TestCase) -> None:
    """Every qualifying path binds with complete evidence; deleting a value one source must state, or stating another
    value of any dimension (or an alternate representation of another Change, forge or host) in one source, binds
    nothing (every source x dimension x path, one change at a time: no source fills another's gap)."""
    assert_controls(tc)
    for path, (cid, _, fid) in IDENTITY_PATHS.items():
        with tc.subTest(path=path, case="complete"):
            tc.assertEqual(reasons_after(path), [fid])
        for source, declare in IDENTITY_SOURCES.items():
            for dim, (same, other) in DIMENSION_VALUES.items():
                cases = [(same, [fid]), (other, [])] + ([(None, [])] if dim in REQUIRED[source] else [(None, [fid])])
                if (source, dim, path) == ("Build header", "unit", "prior-open code"):
                    # ``t_b2`` leaves the Unit: ``t_b1`` is its newest Build and its own round's rejection qualifies
                    cases = [(same, [fid]), (other, [fid]), (None, [fid])]
                for value, want in cases:
                    with tc.subTest(path=path, source=source, dimension=dim, value=value):
                        tc.assertEqual(reasons_after(path, lambda r, f=declare, c=cid, d=dim, v=value: f(r, c, d, v)),
                                       want)
        for where in (cid, "t_b2", "round"):
            for name, (meta, binds) in {**ALTERNATES, **({} if where == "round" else REPORT_MODES)}.items():
                with tc.subTest(path=path, where=where, alternate=name):
                    tc.assertEqual(reasons_after(path, _alternate(where, meta)), [fid] if binds else [])
        with tc.subTest(path=path, round="another Repository's slug"):
            tc.assertEqual(reasons_after(path, lambda r: r[2][0].update(repo_slug="other")), [])
        _assert_requests(tc, path, cid, fid)


def _assert_requests(tc: unittest.TestCase, path: str, cid: str, fid: str) -> None:
    """The request's own scope: another Workstream, the implicit Unit or an unresolved forge or host binds nothing;
    a self-hosted Repository's own host's URL binds, the same path and number on github.com does not."""
    for name, (over, binds) in REQUESTS.items():
        with tc.subTest(path=path, request=name):
            tc.assertEqual(reasons_after(path, **over), [fid] if binds else [])
        own, public = SELF_HOSTED[name] if binds else (None, None)
        for url, want in ((own, [fid]), (public, [])) if binds else ():
            for where in (cid, "t_b2"):
                with tc.subTest(path=path, request=name, url=url, where=where):
                    tc.assertEqual(reasons_after(path, _alternate(where, {"published_pr": url}), **over), want)


LOCAL_DECLARATIONS = {"a branch": {"branch": "other"}, "a lone base": {"base_branch": "dev"},
                      "a branch and base": {"branch": "feat", "base_branch": "main"},
                      "local mode": {"target_mode": "local"}}


def assert_round_target(tc: unittest.TestCase) -> None:
    """A Pull Request round, Build report or source report (and a prior-open finding's originating report or round)
    beside any local declaration (a branch, a lone base, local mode) binds nothing in any path and explains the
    numbered-Change requirement; null placeholders do not, and another or no round mode binds nothing."""
    for path, (cid, fixture, fid) in IDENTITY_PATHS.items():
        with tc.subTest(path=path, round="null placeholders"):
            tc.assertEqual(reasons_after(path, lambda r: _evidence(r[2]).update(branch=None, base_branch=None)), [fid])
        sources: dict[str, Callable[[Round, dict[str, Any]], None]] = {
            "round": lambda r, ev: _evidence(r[2]).update(ev),
            "Build report": lambda r, ev: set_report(r[1], "t_b2", **ev),
            "source report": lambda r, ev, c=cid: set_report(r[1], c, **ev)}
        if fixture is prior_round:
            sources["originating report"] = lambda r, ev, f=fid: set_report(r[1], f[:4], **ev)
            sources["originating round"] = lambda r, ev: r[2][-1]["evidence"].update(ev)
        for where, declare in sources.items():
            for name, ev in LOCAL_DECLARATIONS.items():
                found = fixture(cid)
                declare(found, ev)
                with tc.subTest(path=path, where=where, local=name):
                    tc.assertEqual(_evidence(found[2])["pr_number"], 7)  # the Change stays recorded beside it
                    tc.assertEqual(eligible(*found), refused(fid, owed=(fid,), local=(fid,)))
        for mode in ("bogus", None):
            found = fixture(cid)
            _evidence(found[2]).update(target_mode=mode)
            with tc.subTest(path=path, round_mode=mode):
                tc.assertEqual(eligible(*found), refused(fid, owed=(fid,)))
    assert_prior_open(tc)


# Breaks of a prior-open claim (`prior_round("t_c2")`), each alone: none supports the old blocker.
PRIOR_OPEN_BREAKS: dict[str, Callable[[Round], None]] = {
    "a stamp naming none": lambda r: edit_header(by_id(r[0], "t_c2"), lambda h: h.replace(
        "- Prior findings: `t_c1#1`=code/blocking", "- Prior findings: none").replace(
        "- Prior finding sources: `t_c1#1`=`90`@`" + SHA1 + "`", "- Prior finding sources: none")),
    "a stamp naming another id": lambda r: edit_header(by_id(r[0], "t_c2"), lambda h: h.replace("t_c1#1", "t_c1#2")),
    "a stamp naming another kind": lambda r: edit_header(by_id(r[0], "t_c2"), lambda h: h.replace(
        "=code/blocking", "=verification/blocking")),
    "a stamp naming another severity": lambda r: edit_header(by_id(r[0], "t_c2"), lambda h: h.replace(
        "=code/blocking", "=code/non-blocking")),
    "a repeated stamp": lambda r: edit_header(by_id(r[0], "t_c2"), lambda h: h + "- Prior findings: none\n"),
    "a malformed stamp": lambda r: edit_header(by_id(r[0], "t_c2"), lambda h: h.replace("=code/blocking", "=code")),
    "no sources stamp": lambda r: edit_header(by_id(r[0], "t_c2"), lambda h: "".join(
        f"{x}\n" for x in h.rstrip("\n").split("\n") if not x.startswith("- Prior finding sources:"))),
    "a stale source run": lambda r: edit_header(by_id(r[0], "t_c2"), lambda h: h.replace("`90`@", "`89`@")),
    "a stale source head": lambda r: edit_header(by_id(r[0], "t_c2"), lambda h: h.replace(f"@`{SHA1}`", f"@`{SHA3}`")),
    "no evidence": lambda r: set_report(r[1], "t_c2", prior_findings=[{"id": "t_c1#1", "status": "open"}]),
    "blank evidence": lambda r: set_report(r[1], "t_c2", prior_findings=[
        {"id": "t_c1#1", "status": "open", "evidence": " "}]),
    "the id reported twice": lambda r: set_report(r[1], "t_c2", prior_findings=[
        {"id": "t_c1#1", "status": "open", "evidence": "a"}, {"id": "t_c1#1", "status": "open", "evidence": "b"}]),
    "no status report": lambda r: set_report(r[1], "t_c2", prior_findings=[]),
    "a pass reporting it open": lambda r: set_report(r[1], "t_c2", verdict="pass"),
    "a current Card of another Change": lambda r: set_report(r[1], "t_c2", pr_number=8),
    "a Behavior Check Card in the round's Code Check slot": behavior_in_code_slot,
    "an originating report that is no blocker": lambda r: set_report(r[1], "t_c1", findings=[ADVICE]),
    **{f"an originating {verdict}": (lambda r, v=verdict: set_report(r[1], "t_c1", verdict=v))
       for verdict in ("pass", "inconclusive")},
    **{f"an originating {name}": (lambda r, f=finding: set_report(r[1], "t_c1", findings=[f]))
       for name, finding in (("empty finding", {}), *((f"finding without its {key}", without(BLOCKER, key))
                                                     for key in ("kind", "severity")))}}


def reverify_round() -> Round:
    """`prior_round("t_c2")` re-verified on one Build: Code Checks ``t_c1`` (round ``d_r0``) and ``t_c2`` (round
    ``d_r1``, recorded after it) both verify Build ``t_b2`` of Change 7 at ``SHA2``, ``t_c2`` rejecting solely on
    ``t_c1``'s blocker, stamped for its run at that head, still open."""
    tasks, runs, rows = prior_round("t_c2")
    old = by_id(tasks, "t_c1")
    old.update(parents=("t_b2",), created_at=by_id(tasks, "t_b2")["created_at"] + 0.5,
               body=old["body"].replace(header(SHA1), HEADER))
    set_report(runs, "t_c1", head_sha=SHA2)
    edit_header(by_id(tasks, "t_c2"), lambda h: h.replace(f"@`{SHA1}`", f"@`{SHA2}`"))
    origin = rows.pop()
    origin.update(card_id="t_b2", evidence={**origin["evidence"], "head_sha": SHA2})
    return tasks, runs, [origin, *rows]


def assert_prior_open(tc: unittest.TestCase) -> None:
    """A current Code Check rejection carries an earlier Code Check blocker forward only with a valid evidenced
    ``open`` report its trusted stamps authorize; any one break leaves the blocker owed, never a reason."""
    tc.assertEqual(eligible(*prior_round("t_c2")), admitted("t_c1#1"))
    tc.assertEqual(eligible(*reverify_round()), admitted("t_c1#1"))  # a re-Verify keeps the earlier valid blocker
    stale = reverify_round()
    PRIOR_OPEN_BREAKS["a stamp naming none"](stale)
    tc.assertEqual(eligible(*stale), refused("t_c1#1", owed=("t_c1#1",)))
    for name, edit in PRIOR_OPEN_BREAKS.items():
        found = prior_round("t_c2")
        edit(found)
        with tc.subTest(prior_open=name):
            out = eligible(*found)
            tc.assertEqual(out["reasons"], [])
            if name != "an originating report that is no blocker":  # an advisory origin is no repair owed
                tc.assertEqual(out, refused("t_c1#1", owed=("t_c1#1",)))


def assert_local_target(tc: unittest.TestCase) -> None:
    """Local targets anywhere (every evidence fully local, or one source's header or report alone) refuse with the
    numbered-Change reason; the finding stays owed, yet is no reason either."""
    for path, (cid, fixture, fid) in IDENTITY_PATHS.items():
        with tc.subTest(path=path, target="every source local"):
            tc.assertEqual(eligible(*fixture(cid, local=True)), refused(fid, owed=(fid,), local=(fid,)))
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
                tc.assertEqual(reasons_after(path, edit), [])
    tc.assertEqual(rounds.numbered_change([(rounds.LOCAL_TARGET, ()), (rounds.INVALID, ())]),
                   (None, rounds.LOCAL_TARGET))


def assert_board_links(tc: unittest.TestCase) -> None:
    """The board agrees: a source Card (and a prior-open finding's originating Card) is linked to the Build its round
    names and to no other Build; a missing, foreign or unknown parent binds nothing, a known non-Build one is fine."""
    for path, (cid, fixture, fid) in IDENTITY_PATHS.items():
        linked_cards = {cid: ("t_b2", "t_b1")} | ({fid[:4]: ("t_b1", "t_b2")} if fixture is prior_round else {})
        for linked, (own, other) in linked_cards.items():
            links: dict[str, tuple[tuple[str, ...], bool]] = {
                "its Build": ((own,), True), "its Build and a hold Card": ((own, "t_hold"), True),
                "no parent": ((), False), "another Build of the Unit": ((other,), False),
                "two Builds": ((own, other), False), "another Unit's Build": (("t_bu2",), False),
                "its Build and another Unit's": ((own, "t_bu2"), False),
                "an unknown parent beside it": ((own, "t_gone"), False)}
            for name, (parents, binds) in links.items():
                tasks, runs, rows = fixture(cid)
                tasks += [{**card("t_hold", "code", 20, unit=None), "skills": "[]", "title": "hold"},
                          card("t_bu2", "build", 21, unit="u2", header=HEADER)]
                by_id(tasks, linked)["parents"] = parents
                with tc.subTest(path=path, card=linked, parents=name):
                    tc.assertEqual(eligible(tasks, runs, rows)["reasons"], [fid] if binds else [])


# --- Specialist status: only the same required reviewer's valid per-id report decides ----------------------------


def add_reviewer(found: Round, n: int, role: str, head: str, *, result: Optional[dict[str, Any]] = None,
                 mark: Optional[str] = None, evidence: str = "Reproduced the original case") -> None:
    """Reviewer ``sec`` (``role``) reviews again on Card ``t_s<n>`` at ``head`` of the same Change, rostered by round
    ``d_r<n>`` of a new Build ``t_b<n>`` (numbered at that head): ``result`` its completion (default a pass);
    ``mark`` its stamped, evidenced per-id status of ``t_s2#1`` (read from ``t_s2``'s run at ``SHA2``)."""
    tasks, runs, rows = found
    cid, build = f"t_s{n}", f"t_b{n}"
    tasks += [card(build, "build", 10 * n, header=header(head)),
              {**card(cid, "specialist", 10 * n + 1, header=header(head) + SPECIALIST.format(role=role)),
               "parents": (build,)}]
    runs[build] = [{**run(head_sha=head, **CHANGE), "id": 10 * n}]
    runs[cid] = [{**run(**{"verdict": "pass", "reviewer_id": "sec", "head_sha": head, "reason": "re-reviewed",
                           "findings": [], **CHANGE, **(result or {})}), "id": 10 * n + 1}]
    if mark is not None:
        severity = "non-blocking" if role_of(found, "t_s2") == "advisory" else "blocking"
        stamp_prior(by_id(tasks, cid), "t_s2#1", f"code/{severity}", str(runs["t_s2"][-1]["id"]), SHA2)
        set_report(runs, cid, prior_findings=[{"id": "t_s2#1", "status": mark, "evidence": evidence}])
    reviewer = {"id": "sec", "role": role, "brief_sha256": "a" * 64, "card_id": cid}
    rows.append({"id": f"d_r{n}", "decision": "spawn_verify", "repo_slug": "svc", "card_id": build, "workstream": WS,
                 "evidence": {**_evidence(rows), "head_sha": head, "verify_code_task_id": None,
                              "verify_behavior_task_id": None,
                              "specialists": {**_evidence(rows)["specialists"], "reviewers": [reviewer]}}})


def role_of(found: Round, cid: str) -> str:
    return "advisory" if "role=`advisory`" in by_id(found[0], cid)["body"] else "required"


def superseded(role: str, decider: str = "required", mark: Optional[str] = "fixed") -> Round:
    """Reviewer ``sec`` (``role``) rejects on ``t_s2`` (round ``d_r1``), then reviews again as ``decider`` on ``t_s3``
    at ``SHA3`` of the same Change (`add_reviewer`), reporting ``t_s2#1`` ``mark``."""
    found = bound_round(None, specialist=SEC, role=role)
    add_reviewer(found, 3, decider, SHA3, mark=mark)
    return found


def _no_policy(text: str) -> str:
    return text.replace(f"policy=`{POLICY_REVISION}`", "policy=`none`")


# A recorded roster `config.specialists.parse_roster` refuses (an unsupported or missing schema version), each alone.
ROSTER_SCHEMA_BREAKS: dict[str, Callable[[Round], Any]] = {
    "an unsupported roster schema": lambda r: _evidence(r[2])["specialists"].update(schema_version=9),
    "no roster schema": lambda r: _evidence(r[2])["specialists"].pop("schema_version"),
    "a boolean roster schema": lambda r: _evidence(r[2])["specialists"].update(schema_version=True)}
# A required reviewer's round without valid policy evidence (`rounds._roster`), each alone: it binds nothing.
POLICY_BREAKS: dict[str, Callable[[Round], Any]] = {
    "no policy recorded or stamped": lambda r: (_evidence(r[2])["specialists"].update(policy_revision=None),
                                                edit_header(by_id(r[0], "t_s2"), _no_policy)),
    "no policy revision key": lambda r: (_evidence(r[2])["specialists"].pop("policy_revision"),
                                         edit_header(by_id(r[0], "t_s2"), _no_policy)),
    "a null recorded revision": lambda r: _evidence(r[2])["specialists"].update(policy_revision=None),
    "a malformed recorded revision": lambda r: _evidence(r[2])["specialists"].update(policy_revision="C" * 64),
    "a Card stamped without the policy": lambda r: edit_header(by_id(r[0], "t_s2"), _no_policy),
    **ROSTER_SCHEMA_BREAKS}


def assert_required_policy(tc: unittest.TestCase) -> None:
    """A required reviewer's rejection qualifies only beside its round's recorded 64-hex policy revision that its
    Card's stamp names; an advisory-only round records none and still binds (an advisory source a required reviewer
    later fixes)."""
    tc.assertEqual(eligible(*lane_round("t_s2")), admitted("t_s2#1"))
    for name, edit in POLICY_BREAKS.items():
        found = lane_round("t_s2")
        edit(found)
        with tc.subTest(policy=name):
            tc.assertEqual(eligible(*found), refused("t_s2#1", owed=("t_s2#1",)))
    found = superseded("advisory")
    _evidence(found[2])["specialists"]["policy_revision"] = None
    edit_header(by_id(found[0], "t_s2"), _no_policy)
    tc.assertEqual(ledger_of(*found)["t_s2#1"], ("fixed", "non-blocking"))


def assert_repository_alias(tc: unittest.TestCase) -> None:
    """A report or round naming the Repository by its registered unambiguous slug (any case) names it, also beside
    that Repository's own Change URL, and a Card header's slug beside its full Pull Request stamp does too; an
    ambiguous slug (no alias), another name or a URL of another Change or host does not."""
    for path, (cid, _, fid) in IDENTITY_PATHS.items():
        for where in (cid, "t_b2", "round"):
            for value, aliases, want in (("svc", ["svc"], [fid]), ("SVC", ["svc"], [fid]), ("svc", [], []),
                                         ("other", ["svc"], []), (REPO.upper(), [], [fid])):
                with tc.subTest(path=path, where=where, repo=value, aliases=aliases):
                    tc.assertEqual(reasons_after(path, _alternate(where, {"repo": value}),
                                                 repo={**SLUG, "aliases": aliases}), want)
            for url, aliases, want in ((PULL.format(7), ["svc"], [fid]), (PULL.format(7), [], []),
                                       (PULL.format(8), ["svc"], []), (GHE_PULL, ["svc"], [])):
                with tc.subTest(path=path, where=where, repo="svc", url=url, aliases=aliases):
                    tc.assertEqual(reasons_after(path, _alternate(where, {"repo": "svc", "published_pr": url}),
                                                 repo={**SLUG, "aliases": aliases}), want)
        for card_id in (cid, "t_b2"):
            for aliases, want in ((["svc"], [fid]), ([], [])):
                with tc.subTest(path=path, header=card_id, repo="svc", aliases=aliases):
                    tc.assertEqual(reasons_after(path, lambda r, c=card_id: edit_header(by_id(r[0], c), lambda h: h.replace(
                        f"- Repository: `{REPO}`", "- Repository: `svc`")), repo={**SLUG, "aliases": aliases}), want)
    for where in ("t_s3", "t_b3"):
        for url, want in ((PULL.format(7), "fixed"), (PULL.format(8), "open")):
            found = superseded("required")
            set_report(found[1], where, repo="svc", published_pr=url)
            with tc.subTest(fix_report=where, url=url):  # a consistent alias and URL discharge the same id
                tc.assertEqual(ledger_of(*found)["t_s2#1"], (want, "blocking"))


# A conflicting associated Build report (of the deciding round's Build), each alone.
BUILD_REPORT_CONFLICTS: dict[str, dict[str, Any]] = {
    "another Change": {"pr_number": 8}, "another head": {"head_sha": SHA1}, "another Repository": {"repo": "acme/other"},
    "another Workstream": {"workstream": OTHER_WS}, "another Unit": {"unit": "u2"},
    "an unlinked local target": {"branch": "feat", "base_branch": "main"}, "no Change": {"pr_number": None},
    "local mode": {"target_mode": "local"}}


def _round(n: int) -> Callable[[Round], dict[str, Any]]:
    return lambda r: next(row for row in r[2] if row["id"] == f"d_r{n}")["evidence"]


def _swap_severity(text: str) -> str:
    return text.replace("=code/non-blocking", "=code/SWAP").replace("=code/blocking", "=code/non-blocking").replace(
        "=code/SWAP", "=code/blocking")


# Specialist status reports that are not the same required reviewer's valid per-id report on this Change, each one
# change from the valid evidenced fix of `superseded`: they decide nothing.
INVALID_DECIDERS: dict[str, Callable[[Round], None]] = {
    **{f"a Build report of {n}": (lambda r, m=m: set_report(r[1], "t_b3", **m)) for n, m in BUILD_REPORT_CONFLICTS.items()},
    "a mixed round": lambda r: _round(3)(r).update(branch="other", base_branch="dev"),
    "a local round": lambda r: _round(3)(r).update(target_mode="local"),
    "a round of another Change": lambda r: _round(3)(r).update(pr_number=8),
    "a legacy Build header without its Change": lambda r: declare_header(by_id(r[0], "t_b3"), "change", None),
    "a legacy Build header without its head": lambda r: declare_header(by_id(r[0], "t_b3"), "head", None),
    "a report of another Change": lambda r: set_report(r[1], "t_s3", pr_number=8),
    "a report of another change_id": lambda r: set_report(r[1], "t_s3", change_id=8),
    "a report of another Workstream": lambda r: set_report(r[1], "t_s3", workstream=OTHER_WS),
    "a local report": lambda r: set_report(r[1], "t_s3", target_mode="local"),
    "another reviewer": lambda r: set_report(r[1], "t_s3", reviewer_id="not-sec"),
    "another head": lambda r: set_report(r[1], "t_s3", head_sha=SHA1),
    "a header of another Change": lambda r: edit_header(by_id(r[0], "t_s3"), lambda h: h.replace("#7`", "#8`")),
    "an unpublished header": lambda r: edit_header(by_id(r[0], "t_s3"), lambda h: h + "- Change: none\n"),
    "no parent": lambda r: by_id(r[0], "t_s3").update(parents=()),
    "the wrong parent": lambda r: by_id(r[0], "t_s3").update(parents=("t_b2",)),
    "a crashed run": lambda r: r[1]["t_s3"][-1].update(outcome="crashed"),
    "a cancelled Card": lambda r: by_id(r[0], "t_s3").update(status="cancelled"),
    "an archived Card": lambda r: by_id(r[0], "t_s3").update(status="archived"),  # bound sources are ``done``
    "a newer crashed run": lambda r: r[1]["t_s3"].append({"id": 99, "outcome": "crashed", "metadata": "{}"}),
    "another roster brief": lambda r: _round(3)(r)["specialists"]["reviewers"][0].update(brief_sha256="b" * 64),
    "a round without its policy revision": lambda r: (_round(3)(r)["specialists"].update(policy_revision=None),
                                                      edit_header(by_id(r[0], "t_s3"), _no_policy)),
    "an advisory roster entry": lambda r: _round(3)(r)["specialists"]["reviewers"][0].update(role="advisory"),
    **{f"a round with {n}": (lambda r, e=e: e((r[0], r[1], [row for row in r[2] if row["id"] == "d_r3"])))
       for n, e in ROSTER_SCHEMA_BREAKS.items()},
    "no sources stamp": lambda r: edit_header(by_id(r[0], "t_s3"), lambda h: "".join(
        f"{x}\n" for x in h.rstrip("\n").split("\n") if not x.startswith("- Prior finding sources:"))),
    "a stale source run": lambda r: edit_header(by_id(r[0], "t_s3"), lambda h: h.replace("`6`@", "`5`@")),
    "another stamped severity": lambda r: edit_header(by_id(r[0], "t_s3"), _swap_severity),
    "no stamp": lambda r: edit_header(by_id(r[0], "t_s3"), lambda h: "".join(
        f"{x}\n" for x in h.rstrip("\n").split("\n") if not x.startswith("- Prior"))),
    "no evidence": lambda r: set_report(r[1], "t_s3", prior_findings=[{"id": "t_s2#1", "status": "fixed"}]),
    "the id reported twice": lambda r: set_report(r[1], "t_s3", prior_findings=[
        {"id": "t_s2#1", "status": "fixed", "evidence": "a"}, {"id": "t_s2#1", "status": "open", "evidence": "b"}]),
    "an unknown status": lambda r: set_report(r[1], "t_s3", prior_findings=[
        {"id": "t_s2#1", "status": "resolved", "evidence": "a"}])}


def assert_specialist_status(tc: unittest.TestCase) -> None:
    """A specialist finding (either role) changes status only through the same reviewer, still required, recording a
    valid evidenced per-id status on the same numbered Change. An advisory Card (explicit ``fixed``, explicit ``open``
    or an unstamped rejection), a pass alone or any invalid report votes in neither direction, also after a valid
    fix; a required finding stays owed while open, never a reason once its round is superseded."""
    for source in ("required", "advisory"):
        sev = "blocking" if source == "required" else "non-blocking"
        owed = ("t_s2#1",) if source == "required" else ()
        cases: dict[str, tuple[str, Optional[str], Optional[Callable[[Round], None]], str]] = {
            "a required evidenced fix": ("required", "fixed", None, "fixed"),
            "an advisory evidenced fix": ("advisory", "fixed", None, "open"),
            "a required pass alone": ("required", None, None, "open"),
            "an advisory pass alone": ("advisory", None, None, "open"),
            "a required explicit open": ("required", "open", None, "open"),
            **{f"a fix by {n}": ("required", "fixed", e, "open") for n, e in INVALID_DECIDERS.items()}}
        for name, (decider, mark, edit, want) in cases.items():
            found = superseded(source, decider, mark)
            if edit is not None:
                edit(found)
            with tc.subTest(source=source, decider_evidence=name):
                tc.assertEqual(ledger_of(*found)["t_s2#1"], (want, sev))
                tc.assertEqual(eligible(*found), refused("t_s2#1", owed=owed) if want == "open" else NONE_OPEN)
        later: dict[str, tuple[str, dict[str, Any], Optional[str], str, str]] = {
            "an advisory rejection, unstamped": ("advisory", {"verdict": "reject", "reason": "x", "findings": ["y"]},
                                                 None, "x", "fixed"),
            "an advisory explicit open": ("advisory", {}, "open", "x", "fixed"),
            "a required pass alone": ("required", {}, None, "x", "fixed"),
            "a required open without evidence": ("required", {}, "open", " ", "fixed"),
            "a required evidenced open": ("required", {}, "open", "re-ran it: still leaks", "open")}
        for name, (role, result, mark, evidence, want) in later.items():
            found = superseded(source)
            add_reviewer(found, 4, role, SHA4, result=result, mark=mark, evidence=evidence)
            with tc.subTest(source=source, after_a_fix=name):  # a resolved correction reopens only validly
                tc.assertEqual(ledger_of(*found)["t_s2#1"], (want, sev))
    for name, meta in BUILD_REPORT_CONFLICTS.items():
        tasks, runs, rows = lane_round("t_s2")
        set_report(runs, "t_b2", **meta)
        with tc.subTest(source_build=name):  # a conflicting Build report never qualifies the rejection itself
            tc.assertEqual(eligible(tasks, runs, rows)["reasons"], [])
    tasks, runs, rows = superseded("required")
    tc.assertEqual(ledger_of(tasks, runs, [])["t_s2#1"], ("open", "blocking"))  # no recorded round: nothing decides


def rebind_review(found: Round, cid: str, build: str, head: str) -> None:
    """Move review Card ``cid`` (its round the last row) to Build ``build`` at ``head``, consistently: its header,
    report, parent and recorded round all name that Build's verification."""
    tasks, runs, rows = found
    edit_header(by_id(tasks, cid), lambda h: h.replace(header(SHA3), header(head)).replace(header(SHA4), header(head)))
    set_report(runs, cid, head_sha=head)
    by_id(tasks, cid)["parents"] = (build,)
    rows[-1].update(card_id=build, evidence={**rows[-1]["evidence"], "head_sha": head})


def add_code_check(found: Round, n: int, head: str, *, mark: Optional[str] = "fixed", **meta: Any) -> str:
    """A later Code Check ``t_c<n>`` of new Build ``t_b<n>`` of Change 7 at ``head`` (round ``d_r<n>``), stamped for
    ``t_c2#1`` (read from ``t_c2``'s run at ``SHA2``), passing and reporting it ``mark`` with evidence (``meta``: more
    of its report). Returns its Card id."""
    tasks, runs, rows = found
    cid, build = f"t_c{n}", f"t_b{n}"
    tasks += [card(build, "build", 10 * n, header=header(head)),
              {**card(cid, "code", 10 * n + 1, header=header(head)), "parents": (build,)}]
    runs[build] = [{**run(head_sha=head, **CHANGE), "id": 10 * n}]
    report = {"head_sha": head, **CHANGE, **({} if mark is None else {"prior_findings": [
        {"id": "t_c2#1", "status": mark, "evidence": "re-ran the bound check"}]}), **meta}
    runs[cid] = [{**run("pass", [], **report), "id": 10 * n + 1}]
    stamp_prior(by_id(tasks, cid), "t_c2#1", "code/blocking", str(runs["t_c2"][-1]["id"]), SHA2)
    rows.append({"id": f"d_r{n}", "decision": "spawn_verify", "repo_slug": "svc", "card_id": build, "workstream": WS,
                 "evidence": {**_evidence(rows), "head_sha": head, "verify_code_task_id": cid,
                              "verify_behavior_task_id": None}})
    return cid


# A later Code Check's evidenced fix of `t_c2#1` that is no report of a round of the same numbered Change, each one
# change from the valid one (`add_code_check`): it neither fixes nor reopens the blocker.
INVALID_CODE_DECIDERS: dict[str, Callable[[Round], None]] = {
    "a report naming another Change": lambda r: set_report(r[1], "t_c3", pr_number=8),
    "a report naming another change_id": lambda r: set_report(r[1], "t_c3", change_id=8),
    "a report on another host": lambda r: set_report(r[1], "t_c3", published_pr=GHE_PULL),
    "a crashed selected run": lambda r: r[1]["t_c3"][-1].update(outcome="crashed"),
    "a superseded run followed by a newer crash": lambda r: r[1]["t_c3"].append(
        {"id": 99, "outcome": "crashed", "metadata": "{}"}),
    "a Card without its Build parent": lambda r: by_id(r[0], "t_c3").update(parents=()),
    "a Card no round recorded": lambda r: r[2].pop()}


def assert_build_order(tc: unittest.TestCase) -> None:
    """A fix is recorded only on the Build owning the finding or a newer Build of the Unit: a correctly bound later
    review of an older Build never retires a newer Build's finding (either role; a required one stays owed), while
    a same-Build re-Verify and a later-Build evidenced fix still do. A built-in Code Check status claim decides only
    through the same binding: an invalid one neither fixes nor reopens the blocker."""
    for role in ("required", "advisory"):
        sev = "blocking" if role == "required" else "non-blocking"
        for name, (build, head, want) in {"a later Build": ("t_b3", SHA3, "fixed"),
                                          "the same Build re-verified": ("t_b2", SHA2, "fixed"),
                                          "an older Build": ("t_b1", SHA1, "open")}.items():
            found = superseded(role)
            rebind_review(found, "t_s3", build, head)
            with tc.subTest(source=role, review=name):
                tc.assertEqual(ledger_of(*found)["t_s2#1"], (want, sev))
                if role == "required" and want == "open":
                    tc.assertIn("t_s2#1", eligible(*found)["owed"])
    found = superseded("required")
    add_reviewer(found, 4, "required", SHA4, mark="open", evidence="re-ran it: still leaks")
    rebind_review(found, "t_s4", "t_b1", SHA1)
    tc.assertEqual(ledger_of(*found)["t_s2#1"], ("open", "blocking"))  # an older Build's review may keep it open
    found = bound_round()
    add_code_check(found, 3, SHA3)
    tc.assertEqual((ledger_of(*found)["t_c2#1"], eligible(*found)), (("fixed", "blocking"), NONE_OPEN))
    for name, edit in INVALID_CODE_DECIDERS.items():
        found = bound_round()
        add_code_check(found, 3, SHA3)
        edit(found)
        with tc.subTest(code_decider=name):
            tc.assertEqual(ledger_of(*found)["t_c2#1"], ("open", "blocking"))
            tc.assertEqual(eligible(*found), refused("t_c2#1", owed=("t_c2#1",)))
    found = bound_round()
    add_code_check(found, 3, SHA3)
    add_code_check(found, 4, SHA4, mark="open", pr_number=8)
    tc.assertEqual(ledger_of(*found)["t_c2#1"], ("fixed", "blocking"))  # an invalid open never reopens it


def assert_admission(tc: unittest.TestCase) -> None:
    """Owed findings are obligations, never a reason by themselves: a Code Check blocker on a rejection or a required
    specialist's rejection qualifies only when bound; a conflicting one stays owed without a reason, whatever the
    round's verdict; advice and scenario work ride beside a reason; a Mechanical Verification finding stays an
    independent reason."""
    for cid in LANES:
        for name, conflict in {"bound": None, "another full head": {"head_sha": SHA3},
                               "a local target": UNRELATED_LOCAL, "local mode": {"target_mode": "local"},
                               "no Unit": {"unit": None}}.items():
            tasks, runs, rows = lane_round(cid)
            if conflict:
                set_report(runs, cid, **conflict)
            local = (f"{cid}#1",) if name in ("a local target", "local mode") else ()
            with tc.subTest(lane=cid, evidence=name):
                tc.assertEqual(eligible(tasks, runs, rows), admitted(f"{cid}#1") if conflict is None
                               else refused(f"{cid}#1", owed=(f"{cid}#1",), local=local))
    for name, finding in {"an empty finding": {}, "no kind": without(BLOCKER, "kind"),
                          "no severity": without(BLOCKER, "severity"), "an unknown kind": {**BLOCKER, "kind": "bug"},
                          "no rule or issue": without(BLOCKER, "rule", "issue"),
                          "a blank rule and issue": {**BLOCKER, "rule": " ", "issue": ""}}.items():
        with tc.subTest(code_finding=name):  # a conservative default is history, never a recorded blocker
            tc.assertEqual(eligible(*lane_round("t_c2", finding=finding)), refused("t_c2#1", owed=("t_c2#1",)))
    tc.assertEqual(eligible(*lane_round("t_c2", finding=without(BLOCKER, "issue"))), admitted("t_c2#1"))
    for verdict in ("pass", "reject", "inconclusive"):
        tasks, runs, rows = lane_round("t_c2")
        _evidence(rows)["pr_number"] = 8
        set_report(runs, "t_c2", verdict=verdict)
        with tc.subTest(round_change=8, verdict=verdict):
            tc.assertEqual(eligible(tasks, runs, rows), refused("t_c2#1", owed=("t_c2#1",)))
    gap = {"rule": "g", "kind": "verification", "severity": "non-blocking", "input": "i", "observed": "o",
           "expected": "e"}
    tasks, runs, rows = bound_round(specialist=SEC, behavior=("inconclusive", [gap]))
    set_report(runs, "t_c2", findings=[BLOCKER, ADVICE])
    tc.assertEqual(eligible(tasks, runs, rows), admitted("t_c2#1", "t_s2#1"))  # advice and the gap ride beside
    tasks, runs, rows = bound_round(None, specialist=SEC, behavior=("inconclusive", [gap]))
    set_report(runs, "t_s2", findings=["leak"])
    tc.assertEqual(eligible(tasks, runs, rows), admitted("t_s2#1"))
    tasks, runs, rows = lane_round("t_c2", finding=ADVICE)
    runs["t_h2"] = [{**run("inconclusive", [gap], head_sha=SHA2, **CHANGE), "id": 5}]
    tc.assertEqual(eligible(tasks, runs, rows), {**NONE_OPEN, "non_code_only": ["t_h2#1"]})
    mech = {"entries": [{"id": "d_m#1", "lane": "mechanical", "kind": "code", "severity": "blocking",
                         "status": "open", "status_reports": [], "source": {"receipt_id": "d_m", "ordinal": 1}}]}
    tc.assertEqual(ra.retry_eligibility(mech, evidence_of([], {}, [])), admitted("d_m#1"))


class TestRetryEligibilityBinding(unittest.TestCase):
    """Pure core: numbered-Change binding, first panel member aliases, selected-run validation, board links, local
    targets, prior-open stamps, admission, specialist status and the Build header stamps."""

    def test_retry_eligibility_complete_numbered_evidence_binds_and_any_gap_or_difference_refuses(self):
        assert_complete_evidence(self)

    def test_retry_eligibility_a_pull_request_round_beside_a_local_declaration_refuses(self):
        assert_round_target(self)

    def test_retry_eligibility_a_prior_open_blocker_needs_its_validly_stamped_evidenced_report(self):
        assert_prior_open(self)

    def test_retry_eligibility_a_local_target_never_binds(self):
        assert_local_target(self)

    def test_retry_eligibility_specialist_status_needs_the_same_required_reviewers_valid_report(self):
        assert_specialist_status(self)

    def test_retry_eligibility_a_required_reviewer_binds_only_with_its_recorded_policy(self):
        assert_required_policy(self)

    def test_retry_eligibility_a_registered_unambiguous_slug_names_the_repository(self):
        assert_repository_alias(self)

    def test_retry_eligibility_only_the_findings_build_or_a_newer_one_fixes_it(self):
        assert_build_order(self)

    def test_retry_eligibility_a_source_binds_only_through_its_board_link_to_the_rounds_build(self):
        assert_board_links(self)

    def test_retry_eligibility_owed_findings_are_reasons_only_when_bound(self):
        assert_admission(self)

    def test_retry_eligibility_only_qualifying_sources_authorize_a_retry(self):
        assert_controls(self)

    def test_retry_eligibility_every_panel_member_binds_once_through_its_round(self):
        for on, finding, qualifies in (("t_c2", BLOCKER, True), ("t_c3", BLOCKER, True),
                                       ("t_h2", BEHAVIOR_BLOCKER, False), ("t_h3", BEHAVIOR_BLOCKER, False)):
            tasks, runs, rows = bound_round(None, verdict="pass")
            panel(on, finding)(tasks, runs, rows)
            with self.subTest(on=on):
                self.assertEqual(eligible(tasks, runs, rows), admitted(f"{on}#1") if qualifies
                                 else refused(f"{on}#1", owed=(f"{on}#1",)))
        self.assertEqual(rounds.round_cards(rows[0]).count(("t_c2", "code")), 1)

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
            tasks, runs, rows = bound_round(None, verdict="pass")
            panel("t_c2", BLOCKER)(tasks, runs, rows)
            edit(rows)
            with self.subTest(name):
                self.assertEqual(eligible(tasks, runs, rows), refused("t_c2#1", owed=("t_c2#1",)))
        for key in ("verify_blackbox_task_id", "blackbox_card_id", "behavior_card_id"):
            tasks, runs, rows = bound_round()
            _evidence(rows)[key] = "t_c2"  # a legacy membership naming the Code Check Card as the Behavior Check
            with self.subTest(legacy=key):
                self.assertEqual(eligible(tasks, runs, rows), refused("t_c2#1", owed=("t_c2#1",)))
            _evidence(rows)[key] = "t_h2"  # the same Card under both keys is one membership
            self.assertEqual(eligible(tasks, runs, rows), admitted("t_c2#1"))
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
                self.assertEqual(eligible(tasks, runs, rows)["reasons"], [f"{cid}#1"])  # the consistent control
                set_report(runs, cid, **meta)
                with self.subTest(cid=cid, report=name):
                    self.assertEqual(eligible(tasks, runs, rows)["reasons"], [])
            for name, newer in {"a crashed run": None, "a newer completed run without a Verdict": 99,
                                "a newer run without an id": None, "a newer run of no recorded id": "none"}.items():
                tasks, runs, rows = lane_round(cid)
                if name == "a crashed run":
                    runs[cid][0]["outcome"] = "crashed"
                else:
                    runs[cid].append({"metadata": json.dumps({"note": "re-run"}), "outcome": "completed",
                                      "id": None if newer in (None, "none") else newer})
                with self.subTest(cid=cid, run=name):
                    self.assertEqual(eligible(tasks, runs, rows)["reasons"], [])
        tasks, runs, rows = bound_round()
        # Each source edit breaks one check alone: the id names another ordinal, or the ordinal (with a matching id)
        # is past the selected run's findings.
        for fid, ordinal in (("t_c2#1", 2), ("t_c2#9", 1), ("t_c2#2", 2)):
            found = ledger(tasks, runs, rows)
            entry = next(e for e in found["entries"] if e["id"] == "t_c2#1")
            entry["id"], entry["source"]["ordinal"] = fid, ordinal
            with self.subTest(id=fid, ordinal=ordinal):
                self.assertEqual(ra.retry_eligibility(found, evidence_of(tasks, runs, rows)),
                                 refused(fid, owed=(fid,)))

    def test_retry_eligibility_an_unrelated_advisory_pass_keeps_a_required_rejection_owed(self):
        found = bound_round(None, specialist=SEC)
        add_reviewer(found, 3, "advisory", SHA3, result={"reviewer_id": "not-sec"}, mark="fixed")
        groups = fl.ledger_groups(ledger(*found))
        self.assertEqual([(e["id"], e["status"]) for e in groups[fl.GROUP_OPEN_CODE]], [("t_s2#1", "open")])

    def test_retry_eligibility_advice_is_optional_and_a_blocking_code_finding_stays_owed(self):
        found = fl.ledger_groups(ledger(*lane_round("t_c2", finding=ADVICE)))
        self.assertEqual(([e["id"] for e in found[fl.GROUP_OPEN_CODE]], [e["id"] for e in found[fl.GROUP_OPEN_ADVISORY]]),
                         ([], ["t_c2#1"]))
        self.assertEqual(eligible(*lane_round("t_c2", finding=ADVICE)), refused("t_c2#1"))
        self.assertEqual(eligible(*bound_round()), admitted("t_c2#1"))

    def test_retry_eligibility_a_card_declaring_a_repeated_or_malformed_identity_binds_in_no_lane(self):
        """Every qualifying lane's source Card: a repeated, malformed or indented header declaration, or a Workstream
        other than its board's, binds nothing."""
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
        for cid in (*LANES, "t_b2"):
            for name, edit in {**edits, "a Card on another Workstream's board": None}.items():
                source = "t_c2" if cid == "t_b2" else cid
                tasks, runs, rows = lane_round(source)
                if edit is None:
                    by_id(tasks, cid).update(workstream=OTHER_WS)
                else:
                    edit_header(by_id(tasks, cid), edit)
                with self.subTest(card=cid, header=name):
                    self.assertEqual(eligible(tasks, runs, rows), refused(f"{source}#1", owed=(f"{source}#1",)))
        self.assertIs(rounds.header_declarations("## X\n- Unit: `u1`\n- Unit: `u1`\n")["unit"], rounds.INVALID)
        self.assertEqual(rounds.round_card_entries({"verify_code_task_id": "", "verify_behavior_task_id": "t_h"}),
                         [("t_h", "behavior", None)])
        self.assertEqual(rounds.round_card_entries({"specialists": {"reviewers": [{"card_id": ""}]}}), [])
        self.assertIsNone(rounds.run_of({"t_c2": [{"id": None}]}, "t_c2", None))  # no recorded run id selects nothing

    def test_retry_eligibility_a_build_reporting_a_conflicting_identity_binds_nothing(self):
        """The current Build's report: its Change by number (and any URL), its head and Repository must be the
        round's; an unfinished newest Build run binds nothing."""
        binds = {"Change 7": {}, "Change 7's URL beside its number": {"published_pr": PULL.format(7)},
                 "only Change 7's URL": {"pr_number": None, "published_pr": PULL.format(7)}}
        conflicts = {"Change 8 beside Change 7's URL": {"pr_number": 8, "published_pr": PULL.format(7)},
                     "Change 7 beside Change 8's URL": {"published_pr": PULL.format(8)},
                     "another Repository's URL": {"pr_number": None, "published_pr": "https://github.com/acme/other/pull/7"},
                     "another host's URL": {"pr_number": None, "published_pr": "https://ghe.example.com/acme/svc/pull/7"},
                     "a malformed Change": {"pr_number": "7"}, "a malformed URL": {"published_pr": "not a url"},
                     "a malformed Repository": {"repo": 7}}
        for cid in LANES:
            for name, meta in {**binds, **conflicts}.items():
                tasks, runs, rows = lane_round(cid)
                set_report(runs, "t_b2", **meta)
                with self.subTest(lane=cid, build=name):
                    self.assertEqual(eligible(tasks, runs, rows)["reasons"], [f"{cid}#1"] if name in binds else [])
            tasks, runs, rows = lane_round(cid)
            runs["t_b2"].append({**run(head_sha=SHA2, **CHANGE), "id": 99, "outcome": "crashed"})
            with self.subTest(lane=cid, build="a crashed newest run"):
                self.assertEqual(eligible(tasks, runs, rows)["reasons"], [])

    def test_retry_eligibility_specialist_results_bind_only_their_rostered_required_reviewer(self):
        for name, meta in {"another reviewer": {"reviewer_id": "x"}, "another head": {"head_sha": SHA1},
                           "a blank finding": {"findings": [" "]}, "a finding that is no text": {"findings": [{}]},
                           "a blank reason": {"reason": " "}}.items():
            with self.subTest(specialist=name):
                self.assertEqual(eligible(*bound_round(None, specialist={**SEC, **meta}))["reasons"], [])
        for verdict in ("pass", "inconclusive"):  # notes beside a pass or an inconclusive: owed, yet no rejection
            with self.subTest(verdict=verdict):
                self.assertEqual(eligible(*bound_round(None, specialist={**SEC, "verdict": verdict})),
                                 refused("t_s2#1", owed=("t_s2#1",)))
        for name, value in {"role": "advisory", "brief_sha256": "b" * 64, "id": "other"}.items():
            tasks, runs, rows = bound_round(None, specialist=SEC)
            _evidence(rows)["specialists"]["reviewers"][0][name] = value
            with self.subTest(roster=name):
                self.assertEqual(eligible(tasks, runs, rows), refused("t_s2#1", owed=("t_s2#1",)))
        for name, extra in {"the reviewer twice": {"id": "sec", "card_id": "t_x"},
                            "the Card twice": {"id": "ops", "card_id": "t_s2"}}.items():
            tasks, runs, rows = bound_round(None, specialist=SEC)
            _evidence(rows)["specialists"]["reviewers"].append({"role": "advisory", "brief_sha256": "c" * 64, **extra})
            with self.subTest(roster=name):
                self.assertEqual(eligible(tasks, runs, rows), refused("t_s2#1", owed=("t_s2#1",)))

    def test_retry_eligibility_the_numbered_build_header_is_stamped_once_and_never_overwritten(self):
        legacy = card("t_b", "build", 0, header=f"- Repository: `{REPO}` (`/x`)\n- Workstream: `{WS}`\n")["body"]
        stamped = rounds.numbered_header(legacy, REPO, 7, SHA2)
        self.assertIsNotNone(stamped)
        self.assertIsNotNone(rounds.numbered_header(legacy, REPO, 1, SHA2))  # Change 1 is a Change
        found = rounds.header_declarations(stamped)
        self.assertEqual((found["pr"], found["head"], found["unit"]), ((REPO, 7), SHA2, "u1"))
        self.assertEqual(stamped.replace(f"- Pull Request: `{REPO}#7`\n- Expected HEAD SHA: `{SHA2}`\n", ""), legacy)
        self.assertEqual(rounds.numbered_header(stamped, REPO, 7, SHA2.upper()), stamped)  # replay: unchanged
        half = legacy.replace(f"- Workstream: `{WS}`\n", f"- Workstream: `{WS}`\n- Pull Request: `{REPO}#7`\n")
        self.assertEqual(rounds.header_declarations(rounds.numbered_header(half, REPO, 7, SHA2))["head"], SHA2)
        for name, body, args in (("another Change", stamped, (REPO, 8, SHA2)), ("another head", stamped, (REPO, 7, SHA3)),
                                 ("another Repository", stamped, ("acme/other", 7, SHA2)),
                                 ("a short head", legacy, (REPO, 7, SHA2[:12])), ("Change 0", legacy, (REPO, 0, SHA2)),
                                 ("a repeated stamp", stamped + "", (REPO, 7, SHA2)),
                                 ("a local target", legacy.replace("## Unit", f"- Local branch target: `f` (base=`m`, "
                                                                   f"head=`{SHA2}`)\n\n## Unit"), (REPO, 7, SHA2)),
                                 ("no header", "## Unit\nwork\n", (REPO, 7, SHA2)),
                                 ("CRLF", legacy.replace("\n", "\r\n"), (REPO, 7, SHA2))):
            if name == "a repeated stamp":
                body = stamped.replace("## Unit", f"- Pull Request: `{REPO}#7`\n## Unit")
            with self.subTest(refused=name):
                self.assertIsNone(rounds.numbered_header(body, *args))

    def test_retry_eligibility_a_build_naming_another_target_is_never_handed_off(self):
        """The numbered handoff (`rounds.build_handoff_conflict`): a Build whose header, Unit or report names another
        Change, head, Repository or Workstream conflicts; an unstated, not yet known or aliased value does not."""
        build = card("t_b", "build", 0, header=f"- Repository: `{REPO}` (`/x`)\n")
        stamped = {**build, "body": rounds.numbered_header(build["body"], REPO, 7, SHA2)}
        report = {"head_sha": SHA2, **CHANGE}
        want = {"repo": REPO, "aliases": ["svc"], "workstream": WS, "unit": "u1", "change": 7, "head": SHA2}
        for name, body, meta, over, why in (
                ("its own target", stamped, report, {}, None), ("an unknown head", stamped, report, {"head": None}, None),
                ("a report by its slug", stamped, {**report, "repo": "svc"}, {}, None),
                ("a report naming nothing", stamped, {}, {}, None), ("no report", stamped, None, {}, None),
                ("another Unit", stamped, report, {"unit": "u2"}, "unit"),
                ("a Verify naming no Unit", stamped, report, {"unit": None}, None),
                ("a report of another Unit", stamped, {**report, "unit": "u2"}, {}, "unit"),
                ("a report of Change 8", stamped, {**report, "pr_number": 8}, {}, "change"),
                ("a report of Change 8's URL", stamped, {**report, "published_pr": PULL.format(8)}, {}, "change"),
                ("a report at another head", stamped, {**report, "head_sha": SHA3}, {}, "head"),
                ("a report of another Repository", stamped, {**report, "repo": "acme/other"}, {}, "repo"),
                ("a report of another Workstream", stamped, {**report, "workstream": OTHER_WS}, {}, "workstream"),
                ("a header of Change 8", stamped, report, {"change": 8, "head": None}, "change"),
                ("a header at another head", stamped, report, {"head": SHA3}, "head"),
                ("a report of change_id 8", stamped, {**report, "change_id": 8}, {}, "change"),
                *((f"a header with {n}", {**stamped, "body": stamped["body"].replace("## Unit", f"{line}\n## Unit")},
                   report, {"head": None}, why) for n, line, why in (
                    ("a second Expected HEAD SHA", f"- Expected HEAD SHA: `{SHA3}`", "head"),
                    ("its Expected HEAD SHA twice", f"- Expected HEAD SHA: `{SHA2}`", "head"),
                    ("a second Pull Request", f"- Pull Request: `{REPO}#8`", "change"),
                    ("a malformed Pull Request", f"- Pull Request: {REPO}#7", "change"),
                    ("a second Repository", "- Repository: `acme/other` (`/y`)", "repo")))):
            with self.subTest(build=name):
                self.assertEqual(rounds.build_handoff_conflict(body, meta, {**want, **over}), why)
        self.assertIsNone(rounds.build_handoff_conflict(card("t_c", "code", 0, unit="u2"), {"pr_number": 8}, want))
        hosted = {**want, "forge": "github", "host": "github.com"}  # the registered forge and effective host
        for name, meta, why in (("its own host's URL", {**report, "published_pr": PULL.format(7)}, None),
                                ("its slug beside its own URL", {**report, "repo": "svc", "published_pr": PULL.format(7)},
                                 None),
                                ("another host's URL", {**report, "published_pr": GHE_PULL}, "host"),
                                ("another host", {**report, "host": "ghe.example.com"}, "host"),
                                ("another forge's URL", {**report, "pr_url": "https://gitlab.com/acme/svc/-/merge_requests/7"},
                                 "forge")):
            with self.subTest(build=name):
                self.assertEqual(rounds.build_handoff_conflict(stamped, meta, hosted), why)

    def test_retry_eligibility_another_lanes_local_target_never_explains_a_code_refusal(self):
        """A current Code rejection carrying an earlier blocker forward on another host refuses for that host, not
        for an unrelated Behavior Check report's local branch (`rounds.binder` checks the lane first)."""
        for behavior, local in (({}, ()), ({"branch": "feat"}, ())):
            found = prior_round("t_c2")
            set_report(found[1], "t_c2", published_pr=GHE_PULL)
            set_report(found[1], "t_h2", **behavior)
            with self.subTest(behavior=behavior):
                self.assertEqual(eligible(*found), refused("t_c1#1", owed=("t_c1#1",), local=local))
        found = prior_round("t_c2")
        set_report(found[1], "t_c2", branch="feat")
        self.assertEqual(eligible(*found), refused("t_c1#1", owed=("t_c1#1",), local=("t_c1#1",)))  # its own lane

    def test_retry_eligibility_a_report_numbering_another_change_by_change_id_qualifies_nothing(self):
        """``change_id`` (and ``mr_number``) is part of a report's identity: one naming another Change beside
        ``pr_number: 7``, or one that is no positive Change number, qualifies no Retry and fixes no specialist debt."""
        for cid in LANES:
            for meta, want in (({"change_id": 7}, [f"{cid}#1"]), ({"change_id": 8}, []), ({"mr_number": 8}, []),
                               ({"change_id": "7"}, []), ({"change_id": True}, [])):
                tasks, runs, rows = lane_round(cid)
                set_report(runs, cid, **meta)
                with self.subTest(lane=cid, report=meta):
                    self.assertEqual(eligible(tasks, runs, rows)["reasons"], want)
        for change_id, want in ((7, "fixed"), (8, "open")):
            found = superseded("required")
            set_report(found[1], "t_s3", change_id=change_id)
            with self.subTest(specialist_fix_change_id=change_id):
                self.assertEqual(ledger_of(*found)["t_s2#1"], (want, "blocking"))

    def test_retry_eligibility_a_malformed_specialist_completion_authorizes_no_amendment_or_retry(self):
        """A specialist's findings are text: one recorded as a structure (here claiming ``kind: scenario``) is code
        kind in the ledger, never scenario or verification work, so it authorizes no scenario amendment and (either
        role) no Retry, yet still refuses one; the valid text-only rejection of a required reviewer is the control."""
        malformed = {**SEC, "findings": [{"kind": "scenario", "rule": "scenario gap"}]}
        for role in ("advisory", "required"):
            tasks, runs, rows = bound_round(None, specialist=malformed, role=role)
            groups = fl.ledger_groups(ledger(tasks, runs, rows))
            non_code = [e["id"] for e in groups[fl.GROUP_OPEN_NON_CODE]]
            with self.subTest(role=role):
                self.assertEqual(non_code, [])
                self.assertEqual([e["kind"] for e in ledger(tasks, runs, rows)["entries"]], ["code"])
                self.assertIsNotNone(ra.amendment_refusal("scenario_fix", None, non_code))
                self.assertEqual(eligible(tasks, runs, rows), refused("t_s2#1"))
                self.assertEqual(fl.non_code_recurrences(tasks, runs, unit="u1"), [])
        self.assertEqual(eligible(*bound_round(None, specialist=SEC)), admitted("t_s2#1"))

    def test_retry_eligibility_a_malformed_specialist_finding_is_never_a_mandatory_correction(self):
        """Beside a Code Check blocker that independently authorizes the Retry, a required specialist report recording
        a finding as a structure (either claimed kind) is malformed evidence: never owed, never a Mandatory finding,
        never required at completion: optional advice, as the binder reads it. A valid text rejection stays
        mandatory, and a blank text finding beside a valid one is no correction either."""
        from factonio.verification.review_correction import correction_failures, mandatory_findings_stamp

        fix = {"corrections": [{"finding_ids": ["t_c2#1"], "scope": "bound", "proof": "ran the bound check"}]}
        for kind in ("scenario", "verification"):
            found = bound_round(BLOCKER, specialist={**SEC, "findings": [{"kind": kind, "rule": f"{kind} gap"}]})
            rendered = fl.render_findings_ledger(ledger(*found), retry_number=1, max_retries=3)
            ids = ra.ledger_open_code_ids(rendered)
            with self.subTest(kind=kind):
                self.assertEqual(rounds.binder(evidence_of(*found))("t_s2", None, found[1]["t_s2"][-1], 1,
                                                                     origin=True), (None, rounds.UNBOUND))
                self.assertEqual(eligible(*found), admitted("t_c2#1"))
                self.assertEqual(ids, ["t_c2#1"])
                self.assertEqual([e["id"] for e in fl.ledger_groups(ledger(*found))[fl.GROUP_OPEN_ADVISORY]], ["t_s2#1"])
                self.assertNotIn("t_s2#1", mandatory_findings_stamp(ids))
                self.assertEqual(correction_failures(fix, ids), [])
        valid = bound_round(BLOCKER, specialist=SEC)
        self.assertEqual(eligible(*valid), admitted("t_c2#1", "t_s2#1"))
        self.assertNotEqual(correction_failures(fix, ra.ledger_open_code_ids(
            fl.render_findings_ledger(ledger(*valid), retry_number=1, max_retries=3))), [])
        self.assertEqual([rounds.specialist_text(SEC, n) for n in (0, 1, 2)], [False, True, False])  # its ordinals
        blank = bound_round(None, specialist={**SEC, "findings": ["leak", " "]})
        self.assertEqual(eligible(*blank), admitted("t_s2#1"))
        self.assertEqual([e["id"] for e in fl.ledger_groups(ledger(*blank))[fl.GROUP_OPEN_ADVISORY]], ["t_s2#2"])

    def test_retry_eligibility_an_unlisted_advisory_rejection_still_refuses_a_finding_only_retry(self):
        """With both built-ins passing, an advisory rejection whose run reports another head, or none, is left out of
        the ledger but never out of the refusal: the finding-only request stays refused, as at the target head."""
        for name, meta in (("the target", {}), ("another head", {"head_sha": SHA1}), ("no head", {"head_sha": None})):
            found = bound_round(None, verdict="pass", role="advisory",
                                specialist={k: v for k, v in {**SEC, **meta}.items() if v is not None})
            want = refused("t_s2#1")
            with self.subTest(reported=name):
                self.assertEqual(eligible(*found), want)
                self.assertEqual(ra.unbound_only_retry(want["ineligible"], [by_id(found[0], "t_b2")], unfinished=[],
                                                       decision=None), ["t_s2#1"])

    def test_retry_eligibility_an_advisory_finding_is_listed_only_under_the_head_its_run_reported(self):
        """An advisory specialist's rejection is a ledger entry at the full head its run reported, only when its Card's
        target (if any) agrees; one reporting another head, or none, is omitted (never shown under the target)."""
        def entries(found: Round) -> dict[str, Any]:
            return {e["id"]: e["head_sha"] for e in ledger(*found)["entries"]}

        def no_target(found: Round) -> None:
            edit_header(by_id(found[0], "t_s2"), lambda h: h.replace(f"- Expected HEAD SHA: `{SHA2}`\n", ""))

        for name, meta, edit, want in (("the target", {}, None, SHA2), ("another head", {"head_sha": SHA1}, None, None),
                                       ("no head", {"head_sha": None}, None, None),
                                       ("no target stamp", {"head_sha": SHA1}, no_target, SHA1)):
            found = bound_round(BLOCKER, specialist={k: v for k, v in {**SEC, **meta}.items() if v is not None},
                                role="advisory")
            if edit is not None:
                edit(found)
            with self.subTest(reported=name):
                self.assertEqual(entries(found).get("t_s2#1"), want)
                self.assertEqual(entries(found)["t_c2#1"], SHA2)  # the qualifying Code Check rejection stays
                self.assertEqual(eligible(*found)["reasons"], ["t_c2#1"])
                rendered = fl.render_findings_ledger(ledger(*found), retry_number=1, max_retries=3)
                self.assertEqual("t_s2#1" in rendered, want is not None)

    def test_retry_eligibility_a_built_in_status_is_decided_only_by_reports_bound_as_its_own(self):
        """A recorded finding whose own report binds to no Change (its Build header lost a stamp) is decided by no
        report; a legacy one no recorded round lists keeps the legacy rules; a local one only by a report the binder
        checked on a local target too; a stamped Card's missing-evidence or unknown claim never reopens a fix."""
        found = bound_round()
        add_code_check(found, 3, SHA3)
        self.assertEqual(ledger_of(*found)["t_c2#1"], ("fixed", "blocking"))  # the bound control
        tasks, runs, rows = found
        self.assertEqual(ledger_of(tasks, runs, [])["t_c2#1"], ("fixed", "blocking"))  # wholly legacy: unrecorded
        self.assertEqual(rounds.binder(evidence_of(tasks, runs, []))("t_c2", "code", runs["t_c2"][-1], origin=True),
                         (None, rounds.UNRECORDED))
        for stamp in ("change", "head"):
            found = bound_round()
            add_code_check(found, 3, SHA3)
            declare_header(by_id(found[0], "t_b2"), stamp, None)
            with self.subTest(origin_build_header_without=stamp):
                self.assertEqual(ledger_of(*found)["t_c2#1"], ("open", "blocking"))
        for name, edit, want in (("a local fix", None, "fixed"),
                                 ("a crashed local fix", lambda r: r[1]["t_c3"][-1].update(outcome="crashed"), "open"),
                                 ("an unlinked local fix", lambda r: by_id(r[0], "t_c3").update(parents=()), "open"),
                                 ("a numbered fix", None, "open")):
            found = lane_round("t_c2", local=True)
            add_code_check(found, 3, SHA3)
            if name == "a numbered fix":  # a round of Change 7 the local origin never was
                found[2][-1]["evidence"].update(target_mode="pr", pr_number=7, branch=None, base_branch=None)
            else:
                localize(found, "t_b3", "t_c3", SHA3)
            if edit is not None:
                edit(found)
            with self.subTest(local_origin=name):
                self.assertEqual(ledger_of(*found)["t_c2#1"], (want, "blocking"))
        for name, claim, want in (("no evidence", {"status": "open"}, "fixed"),
                                  ("an unknown status", {"status": "bogus", "evidence": "ran"}, "fixed"),
                                  ("an evidenced open", {"status": "open", "evidence": "re-ran: still broken"}, "open")):
            found = bound_round()
            add_code_check(found, 3, SHA3)
            add_code_check(found, 4, SHA4, prior_findings=[{"id": "t_c2#1", **claim}])
            with self.subTest(after_a_fix=name):
                self.assertEqual(ledger_of(*found)["t_c2#1"], (want, "blocking"))

    def test_retry_eligibility_refusal_ids_share_one_rule(self):
        builds, decision = [{"id": "t_b1"}], {"id": "d_x"}
        for owed, want in (((), ["t_h#1"]), (("t_c#1",), [])):
            with self.subTest(owed=owed):  # an owner extension authorizes beside non-code work only with owed repairs
                self.assertEqual(ra.non_code_refusal(["t_h#1"], owed, builds, unfinished=[], decision=decision), want)
        self.assertEqual(ra.unbound_only_retry(["t_c#1"], builds, unfinished=[], decision=decision), [])
        for refuse in (ra.unbound_only_retry, lambda ids, b, **kw: ra.non_code_refusal(ids, ["t_c#1"], b, **kw)):
            self.assertEqual(refuse(["t_c#1"], builds, unfinished=[], decision=None), ["t_c#1"])
            self.assertEqual(refuse(["t_c#1"], builds, unfinished=["t_v"], decision=None), [])
            self.assertEqual(refuse(["t_c#1"], [], unfinished=[], decision=None), [])
            self.assertEqual(refuse([], builds, unfinished=[], decision=None), [])


def localize(found: Round, build: str, cid: str, head: str) -> None:
    """Move `add_code_check`'s Build ``build`` and Code Check ``cid`` (its round the last row) to local branch ``feat``
    (base ``main``) at ``head``: their headers, reports and the round."""
    tasks, runs, rows = found
    local = LOCAL.replace(SHA2, head)
    for c in (build, cid):
        by_id(tasks, c)["body"] = by_id(tasks, c)["body"].replace(header(head), local)
        set_report(runs, c, pr_number=None, branch="feat", base_branch="main")
    rows[-1]["evidence"].update(target_mode="local", pr_number=None, branch="feat", base_branch="main")
