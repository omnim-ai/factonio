"""One proven Retry on a real board, read through every owner surface: shared by `tests.test_v2_retry_history` and the
sensitivity pair ``python3 -B tests/retry_history_probe.py --binding trusted|none`` (never discovered as a test).

Both arguments run the same action and the same assertion; ``none`` only stores the Retry without the generated header
lines that bind it to its review, so it must fail on the Unit assertion.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from factonio.projections import memo  # noqa: E402
from tests import test_non_code_findings as review  # noqa: E402
from tests.test_v2_workstreams import API, _client  # noqa: E402

UNIT_KEY = f"pr:{review.REPO}#7"
_BINDING_RE = re.compile(r"^- (?:Selected findings|Mandatory findings|Prior finding sources):.*\n", re.MULTILINE)


class RetryBoard(review.FindingRetryCase):
    """A Build on Change 7, its rejecting round and the Retry requested for the finding, as the registered tools make
    them. Use inside ``self.factory()``."""

    def rejected(self) -> str:
        cards = self.verify(self.build())
        self.reviewed(cards, code=[review.CODE])
        return cards["code"] + "#1"

    def running_retry(self, *, parents: tuple[str, ...] = ()) -> str:
        retry = str(self.retry(self.rejected(), **({"parents": list(parents)} if parents else {}))["task_id"])
        self.start(retry)
        return retry

    def later_retry(self, home: Any, *, carried: bool = True, published: bool = False, linked: bool = True,
                    review_linked: bool = True) -> tuple[str, str]:
        """``(the running second Retry, the Unit key of the round it repairs)``: round 1 is local, round 2 is on a new
        local branch or, ``published``, on Change 7. ``carried``: a finding of round 1 is still open; an unlinked Retry
        owes only that one. Not ``review_linked``: round 2 is reviewed without the optional ``impl_card_id``. Use inside ``self.factory(publish_policy="ask")``."""
        repo, head = review.TestFindingRetryBinding.local_repo(self, home)  # type: ignore[arg-type]
        first = {"branch": "feat/x", "base_branch": "main"}
        review_1 = self.rejecting_round(str(self.spawned()["task_id"]), head, first, first, ["one", "two"])
        # A replacement branch, not another head of the same change: a repeated
        # blocker on the latter would rightly stop here for assessment.
        out = self.spawned(parents=[review_1])
        branch, owed = "feat/replacement", [f"{review_1}#1", f"{review_1}#2"]
        review._git(repo, "checkout", "-q", "-b", branch, "feat/x")
        review._write(repo, "a.py", "a = 3\n")
        head = review._commit_all(repo, "round 2")
        review._git(repo, "checkout", "-q", "main")
        second = {"branch": branch, "base_branch": "main"}
        prior = [{"id": owed[0], "status": "fixed", "evidence": "ran it"},
                 {"id": owed[1], "status": "open" if carried else "fixed", "evidence": "ran it"}]
        review_2 = self.rejecting_round(
            str(out["task_id"]), head, second, {"change_id": 7} if published else second, ["three"] if linked else [],
            corrections=[{"finding_ids": owed, "scope": "s", "proof": "p"}], prior_findings=prior,
            review_linked=review_linked)
        retry = str(self.spawned(**({"parents": [review_2]} if linked else {}),
                                 **({"seed_branch": branch} if linked and review_linked and not published else {}))["task_id"])
        self.assertEqual(owed[1] in review.parse_mandatory_findings(review._bodies()[retry]), carried)
        self.start(retry)
        return retry, UNIT_KEY if published else f"local:{branch}"

    def spawned(self, **extra: Any) -> dict[str, Any]:
        out = review._call_tool(self.tools, "factonio_spawn_build", repo=review.REPO, workstream=review.WS, title="B",
                                body="b", unit="u1", **extra)
        self.assertIs(out["ok"], True, out)
        return dict(out)

    def rejecting_round(self, build: str, head: str, delivered: dict[str, Any], reviewed: dict[str, Any], issues: list[str],
                        *, corrections: Any = (), prior_findings: Any = (), review_linked: bool = True) -> str:
        """Finish ``build`` on its local branch and reject it; the Code Check's id."""
        review._complete(build, {"repo": review.REPO, "head_sha": head, "corrections": list(corrections), **delivered})
        cards = self.verify(build if review_linked else None, head_sha=head, **reviewed)
        self.report(cards["behavior"], head_sha=head)
        self.report(cards["code"], "reject", [{**review.CODE, "rule": i, "issue": i} for i in issues], head_sha=head,
                    prior_findings=list(prior_findings))
        self.edit("UPDATE tasks SET created_at = created_at - 10")
        return cards["code"]

    def start(self, card_id: str) -> None:
        self.edit("UPDATE tasks SET status = 'running' WHERE id = ?", card_id)

    def unbind(self, card_id: str) -> None:
        self.edit("UPDATE tasks SET body = ? WHERE id = ?", _BINDING_RE.sub("", review._bodies()[card_id]), card_id)

    def status(self) -> dict[str, Any]:
        rc, text = review._run_cli("status", "--workstream", review.WS, "--json")
        self.assertEqual(rc, 0, text)
        return dict(json.loads(text))

    def surfaces(self) -> dict[str, Any]:
        """What the owner reads now: the CLI's Repository and Change per Card, and list, detail and Inbox. A stored
        Card edited in place writes no board event, so every read starts without a remembered view."""
        memo.clear()
        shutil.rmtree(Path(os.environ["HOME"], ".cache", "factonio"), ignore_errors=True)  # the fixture's own fake home
        client, status = _client()[1], self.status()
        got = {}
        for name, path in (("list", "workstreams"), ("detail", f"workstreams/{review.WS}"), ("inbox", "inbox")):
            response = client.get(f"{API}/v2/{path}")
            self.assertEqual(response.status_code, 200, response.text)
            got[name] = response.json()
        [row] = [w for w in got["list"]["workstreams"] if w["workstream"] == review.WS]
        detail = got["detail"]
        self.assertEqual([(u["key"], u["badge"], u["retry_summary"]) for u in row["units"]],
                         [(u["key"], u["badge"], u["retry_summary"]) for u in detail["units"]])
        return {
            "repo": (status["workstreams"][review.WS]["repo"], detail["repo"]),
            "targets": {c["id"]: c["pr"] and f"{c['pr']['repo']}#{c['pr']['number']}" for c in status["cards"]},
            "units": {u["key"]: [[c["id"] for c in r["cards"]] for r in u["rounds"]] for u in detail["units"]},
            "retry": {u["key"]: u["retry_summary"] for u in detail["units"]},
            "states": {u["key"]: (u["state"], u["badge"]) for u in detail["units"]},
            "attention": (row["needs_you_count"], detail["needs_you_count"],
                          [i["sentence"] for i in got["inbox"]["items"] if i["lane"] != "handled"]),
        }

    def assert_one_unit(self, retry: str, seen: dict[str, Any]) -> None:
        self.assertEqual(list(seen["units"]), [UNIT_KEY], "the Retry left its Unit's history")
        rounds = seen["units"][UNIT_KEY]
        self.assertEqual((len(rounds), rounds[-1]), (2, [retry]))
        self.assertEqual(seen["retry"][UNIT_KEY]["used"], 1)
        self.assertEqual(seen["attention"], (0, 0, []))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding", choices=("trusted", "none"), required=True)
    binding = parser.parse_args().binding
    board = RetryBoard()
    board.setUp()
    with board.factory():
        retry = board.running_retry()
        if binding == "none":
            board.unbind(retry)
        board.assert_one_unit(retry, board.surfaces())
    print("PASS: the running Retry is in its Unit's history")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
