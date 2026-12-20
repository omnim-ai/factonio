"""Shared findings-ledger fixtures (no TestCase): the Repository, Workstream, heads, specialist stamp and the Card and
run builders that `tests.test_findings_ledger` and the cases modules it collects (`tests.retry_eligibility_cases`) both
use, so no test module imports another's TestCase classes in a cycle."""

from __future__ import annotations

import json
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
