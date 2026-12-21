"""Shared findings-ledger fixtures (no TestCase): the Repository, Workstream, heads, specialist stamp and the Card and
run builders that `tests.test_findings_ledger` and the cases modules it collects (`tests.retry_eligibility_cases`) both
use, so no test module imports another's TestCase classes in a cycle."""

from __future__ import annotations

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


def numbered(tasks: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]], *, unit: Optional[str] = "u1",
             pr: int = 7) -> list[dict[str, Any]]:
    """Give a board fixture the evidence a normal numbered producer records, in place: each Build Card its header
    scope, each Verify Card its Change stamps at its newest run's head (else its Build's; else the Build's own
    ``N…`` head) and a link to the Build it verified (its parent, else the newest Build created before it), each
    specialist its roster entry, each verified Build without a run one completed run, and every Build and Verify
    report the Change's fields (explicit ones kept). Returns
    the `record_round` arguments: one round per Build naming its newest Cards."""
    def stamp(task: dict[str, Any], header: str) -> None:
        missing = "".join(line + "\n" for line in header.splitlines() if line.split("`")[0] not in task["body"])
        task["body"] = task["body"].replace("## Factonio Card\n", "## Factonio Card\n" + missing, 1)

    def fill(cid: str, **extra: Any) -> None:
        for r in runs.get(cid, []):
            r["metadata"] = json.dumps({**change_fields(unit, pr), **extra, **json.loads(r["metadata"])})

    builds: dict[str, str] = {}
    rounds: dict[str, dict[str, Any]] = {}
    for task in sorted(tasks, key=lambda t: (t["created_at"], t.get("seq") or 0)):
        kind, cid = _kind(task), task["id"]
        if kind == "build":
            builds[cid] = _head(runs.get(cid, [])) or str(len(builds) + 1) * 40
            stamp(task, BUILD_HEADER)
        elif kind is not None and builds and runs.get(cid):
            build = next((p for p in task.get("parents") or () if p in builds), list(builds)[-1])
            task["parents"] = task.get("parents") or (build,)
            head = _head(runs[cid]) or builds[build]
            stamp(task, verify_header(head, pr))
            got = rounds.setdefault(build, {"build": build, "unit": unit, "pr": pr, "head": head})
            if kind == "specialist" and (entry := _rostered(task)):
                fill(cid, head_sha=head, reviewer_id=entry["id"], reason="found")
                got.setdefault("specialists", {"schema_version": 1, "policy_revision": None, "base_branch": "main",
                                               "reviewers": []})["reviewers"].append(entry)
            elif kind in ("code", "behavior"):
                fill(cid, head_sha=head)
                got.update({kind: cid, "head": head})
    for build, head in builds.items():
        runs[build] = runs.get(build) or ([run()] if build in rounds else [])  # a verified Build reported its Change
        fill(build, head_sha=rounds[build]["head"] if build in rounds else head)
    return list(rounds.values())


def seed_numbered(tasks: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]], **kw: Any) -> None:
    """Seed a board fixture made `numbered` and record its rounds (`record_round`) on the isolated stores."""
    from tests.test_findings_ledger import _seed

    rounds = numbered(tasks, runs, **kw)
    _seed(tasks, runs)
    for r in rounds:
        record_round(r["build"], r["head"], code=r.get("code"), behavior=r.get("behavior"), unit=r["unit"], pr=r["pr"],
                     specialists=r.get("specialists"))


def mechanical_failure(build: str, *, unit: Optional[str] = "u1") -> str:
    """Record a failing Mechanical Verification receipt of Build ``build`` (an independent Retry reason); returns the
    ledger id of its one finding."""
    from factonio import trail

    return str(trail.log_decision("mechanical_verify", workstream=WS, repo_slug=REPO, phase="verify", card_id=build,
                       evidence={"status": "fail", "public_errors": ["ruff failed"],
                                 **({"unit": unit} if unit is not None else {})})["id"]) + "#1"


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
