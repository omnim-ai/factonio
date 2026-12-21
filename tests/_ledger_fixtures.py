"""Shared findings-ledger fixtures (no TestCase): the Repository, Workstream, heads, specialist stamp and the Card and
run builders that `tests.test_findings_ledger` and the cases modules it collects (`tests.retry_eligibility_cases`) both
use, so no test module imports another's TestCase classes in a cycle."""

from __future__ import annotations

import contextlib
import json
import re
from typing import Any, Optional

REPO = "acme/svc"
WS = "acme-svc-ledger"
SHA1, SHA2, SHA3, SHA4 = "1" * 40, "2" * 40, "3" * 40, "4" * 40
SKILLS = {"build": "factonio:build", "code": "factonio:verify-code", "behavior": "factonio:verify-behavior",
          "specialist": "factonio:verify-specialist"}
SPECIALIST = "- Specialist reviewer: `sec` (role=`{role}`, policy=`none`, brief=`" + "a" * 64 + "`)\n"


def card(cid: str, kind: str, n: int, *, unit: Optional[str] = "u1", status: str = "done", header: str = "",
         ) -> dict[str, Any]:
    stamp = f"- Unit: `{unit}`\n" if unit is not None else ""
    return {"id": cid, "title": f"[{kind}] {cid}", "status": status, "workstream": WS, "created_at": 100 + n,
            "skills": json.dumps([SKILLS[kind]]), "body": f"## Factonio Card\n{stamp}{header}\n## Unit\nwork\n"}


def run(verdict: Optional[str] = None, findings: Optional[list[Any]] = None, **meta: Any) -> dict[str, Any]:
    data = {**({"verdict": verdict} if verdict else {}), **({"findings": findings} if findings is not None else {}),
            **meta}
    return {"metadata": json.dumps(data), "outcome": "completed"}


# --- Numbered-Change evidence a Retry binds to (`retry_assessment.retry_eligibility`) ------------------------------

BUILD_HEADER = f"- Repository: `{REPO}` (`/x`)\n- Workstream: `{WS}`\n"
# The required-policy revision a round rostering a required reviewer records, and its Card's stamp of it.
POLICY_REVISION = "c" * 64


def verify_header(head: str, pr: int = 7) -> str:
    """A Verify Card's trusted target stamps for Change ``pr`` at ``head`` (its Unit stamp comes from `card`)."""
    return (f"- Repository: `{REPO}` (`/x`)\n- Pull Request: `{REPO}#{pr}`\n- Expected HEAD SHA: `{head}`\n"
            f"- Workstream: `{WS}`\n")


def change_fields(unit: Optional[str] = "u1", pr: int = 7) -> dict[str, Any]:
    """What a Build or Verify report of Change ``pr`` states beside its full ``head_sha``."""
    return {"repo": REPO, "pr_number": pr, "workstream": WS, **({"unit": unit} if unit is not None else {})}


def record_round(build: str, head: str, *, code: Optional[str] = None, behavior: Optional[str] = None,
                 unit: Optional[str] = "u1", pr: int = 7, specialists: Optional[dict[str, Any]] = None) -> None:
    """Record Build ``build``'s Verify round of Change ``pr`` at ``head`` (Cards ``code`` / ``behavior``, roster
    ``specialists``) on the isolated Decision Trail, as `orchestrator.verify.record_spawn_verify` does."""
    from factonio import trail
    from factonio.orchestrator.common import facade

    trail.log_decision("spawn_verify", workstream=WS, repo_slug=str(facade().get_repo(REPO)["slug"]), phase="verify",
                       card_id=build, why=f"PR #{pr} opened", result="spawned",
                       evidence={"pr_number": pr, "target_mode": "pr", "branch": None, "base_branch": None,
                                 "head_sha": head, "verify_code_task_id": code, "verify_behavior_task_id": behavior,
                                 **({"unit": unit} if unit is not None else {}),
                                 **({"specialists": specialists} if specialists else {})})


_REVIEWER = re.compile(r"^- Specialist reviewer: `([^`]+)` \(role=`([^`]+)`, policy=`[^`]+`, brief=`([0-9a-f]{64})`\)$",
                       re.MULTILINE)


def _kind(task: dict[str, Any]) -> Optional[str]:
    skills = json.loads(task.get("skills") or "[]")
    return next((k for k, skill in SKILLS.items() if skill in skills), None)


def _head(runs: list[dict[str, Any]]) -> Optional[str]:
    return json.loads(runs[-1]["metadata"]).get("head_sha") if runs else None


def _rostered(task: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The roster entry a specialist Card's stamp names (``None``: no stamp)."""
    m = _REVIEWER.search(task["body"])
    return {"id": m[1], "role": m[2], "brief_sha256": m[3], "card_id": task["id"]} if m else None


def _stamp(task: dict[str, Any], header: str) -> None:
    """``task``'s header gains each line of ``header`` whose label it lacks."""
    missing = "".join(line + "\n" for line in header.splitlines() if line.split("`")[0] not in task["body"])
    task["body"] = task["body"].replace("## Factonio Card\n", "## Factonio Card\n" + missing, 1)


def numbered(tasks: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]], *, unit: Optional[str] = "u1",
             pr: int = 7) -> list[dict[str, Any]]:
    """Give a board fixture the evidence a normal numbered producer records, in place: each Build Card its header
    scope (a verified one also its Change at its round's head, `orchestrator.build.stamp_build_target`), each Verify Card its Change stamps at its newest run's head (else its Build's; else the Build's own
    ``N…`` head) and a link to the Build it verified (its parent, else the newest Build created before it), each
    specialist its roster entry, each verified Build without a run one completed run, and every Build and Verify
    report the Change's fields (explicit ones kept). Returns
    the `record_round` arguments: one round per Build naming its newest Cards."""
    def fill(cid: str, **extra: Any) -> None:
        for r in runs.get(cid, []):
            r["metadata"] = json.dumps({**change_fields(unit, pr), **extra, **json.loads(r["metadata"])})

    builds: dict[str, str] = {}
    rounds: dict[str, dict[str, Any]] = {}
    for task in sorted(tasks, key=lambda t: (t["created_at"], t.get("seq") or 0)):
        kind, cid = _kind(task), task["id"]
        if kind == "build":
            builds[cid] = _head(runs.get(cid, [])) or str(len(builds) + 1) * 40
            _stamp(task, BUILD_HEADER)
        elif kind is not None and builds and runs.get(cid):
            build = next((p for p in task.get("parents") or () if p in builds), list(builds)[-1])
            task["parents"] = task.get("parents") or (build,)
            head = _head(runs[cid]) or builds[build]
            _stamp(task, verify_header(head, pr))
            got = rounds.setdefault(build, {"build": build, "unit": unit, "pr": pr, "head": head})
            if kind == "specialist" and (entry := _rostered(task)):
                fill(cid, head_sha=head, reviewer_id=entry["id"], reason="found")
                task["body"] = task["body"].replace("policy=`none`", f"policy=`{POLICY_REVISION}`", 1)
                got.setdefault("specialists", {"schema_version": 1, "policy_revision": POLICY_REVISION,
                                               "base_branch": "main", "reviewers": []})["reviewers"].append(entry)
            elif kind in ("code", "behavior"):
                fill(cid, head_sha=head)
                got.update({kind: cid, "head": head})
    for build, head in builds.items():
        runs[build] = runs.get(build) or ([run()] if build in rounds else [])  # a verified Build reported its Change
        fill(build, head_sha=rounds[build]["head"] if build in rounds else head)
    for task in (t for t in tasks if t["id"] in rounds):  # its numbered handoff stamped the Change it verified
        _stamp(task, verify_header(rounds[task["id"]]["head"], pr))
    return list(rounds.values())


def seed_numbered(tasks: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]], **kw: Any) -> None:
    """Seed a board fixture made `numbered` and record its rounds (`record_round`) on the isolated stores."""
    from tests.test_findings_ledger import _seed

    rounds = numbered(tasks, runs, **kw)
    _seed(tasks, runs)
    _stamp_prior_sources()
    for r in rounds:
        record_round(r["build"], r["head"], code=r.get("code"), behavior=r.get("behavior"), unit=r["unit"], pr=r["pr"],
                     specialists=r.get("specialists"))


def _stamp_prior_sources() -> None:
    """Each seeded Verify Card listing prior findings without a sources stamp gains the one its producer writes in the
    same read (`verify_prior`, `rounds.prior_sources_stamp`): each id's source Card's newest run ended by then and its
    stamped head."""
    import os
    import sqlite3

    from factonio.verification import rounds as rd
    from factonio.verification.panel_parts.stamps import card_header_block

    with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
        bodies = dict(conn.execute("SELECT id, body FROM tasks"))
        created = dict(conn.execute("SELECT id, created_at FROM tasks"))
        for cid, body in bodies.items():
            # the run each source Card had when this Card was created (its producer's read)
            newest = dict(conn.execute("SELECT task_id, MAX(id) FROM task_runs WHERE ended_at <= ? GROUP BY task_id",
                                       (created[cid],)))
            listed = rd.parse_prior_findings_stamp(body)
            if not listed or rd.PRIOR_SOURCES_LABEL in card_header_block(body):
                continue
            sources = {}
            for fid in listed:
                src = fid.split("#")[0]
                head = re.search(r"- Expected HEAD SHA: `([0-9a-f]{40})`", card_header_block(bodies.get(src, "")))
                sources[fid] = (str(newest.get(src)), head.group(1) if head else None)
            stamp = rd.prior_sources_stamp(sources)
            label = rd.PRIOR_FINDINGS_LABEL
            line = next(x for x in body.splitlines() if x.startswith(label))
            conn.execute("UPDATE tasks SET body = ? WHERE id = ?", (body.replace(line + "\n", line + "\n" + stamp, 1), cid))


def mechanical_failure(build: str, *, unit: Optional[str] = "u1") -> str:
    """Record a failing Mechanical Verification receipt of Build ``build`` (an independent Retry reason); returns the
    ledger id of its one finding."""
    from factonio import trail

    return str(trail.log_decision("mechanical_verify", workstream=WS, repo_slug=REPO, phase="verify", card_id=build,
                       evidence={"status": "fail", "public_errors": ["ruff failed"],
                                 **({"unit": unit} if unit is not None else {})})["id"]) + "#1"


def assert_unbound_then_retry(tc: Any, refusal: str, build: str, *, unit: Optional[str] = "u1") -> str:
    """The shared refusal-then-retry contract: a Build of ``unit`` whose open findings give no reason refuses
    (``refusal``) on TestCase ``tc``, then a failing Mechanical Verification receipt of ``build`` (an independent
    reason, `mechanical_failure`) lets the same request start the Retry: its Card body."""
    import os
    import sqlite3

    from factonio.orchestrator import spawn_build_card

    def build_card() -> str:
        return str(spawn_build_card(REPO, WS, "Unit", "Fix", **({"unit": unit} if unit is not None else {}))["task_id"])
    with tc.assertRaisesRegex(ValueError, refusal):
        build_card()
    mechanical_failure(build, unit=unit)
    task_id = build_card()
    with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn:
        return str(conn.execute("SELECT body FROM tasks WHERE id = ?", (task_id,)).fetchone()[0])


def reviewer(role: str, *, head: str = SHA1, pr: int = 7) -> str:
    """Specialist ``sec``'s Card header (``role``) on Change ``pr`` at ``head``: a valid decider (`reviewed`)."""
    return SPECIALIST.format(role=role) + verify_header(head, pr)


def reviewed(verdict: str, findings: list[Any], **meta: Any) -> dict[str, Any]:
    """Reviewer ``sec``'s result at ``SHA1`` (`reviewer`), ``reason`` set on a reject."""
    return run(verdict, findings, **{"reviewer_id": "sec", "head_sha": SHA1,
                                     **({"reason": "found"} if verdict == "reject" else {}), **meta})


def seed_with_mechanical_failure(tasks: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]]) -> str:
    """Seed a legacy board fixture (records naming no numbered Change) with a failing Mechanical Verification receipt
    of its newest Build (`mechanical_failure`): the independent reason a Retry carrying its findings needs. Returns
    the receipt's finding id."""
    from tests.test_findings_ledger import _seed

    _seed(tasks, runs)
    builds = [t for t in tasks if _kind(t) == "build"]
    return mechanical_failure(max(builds, key=lambda t: (t["created_at"], t.get("seq") or 0))["id"])


def FIXED(fid: str) -> dict[str, Any]:  # noqa: N802  (reads as the status it builds)
    """An evidenced ``fixed`` status report on ``fid``."""
    return {"id": fid, "status": "fixed", "evidence": "re-ran the probe"}
