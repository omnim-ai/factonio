"""Real-store seeds of every production obligation a Decision Request opens from, and the disposable owner host.

Each seed writes only what the work itself leaves behind (Cards, runs, block events, Trail rows, gate snapshots, a
Harness): never a request. `OwnerHost` stands in for a Hermes that holds an owner's confirmation; none exists yet.
"""

from __future__ import annotations

import contextlib
import itertools
import sys
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from tests import test_v2_inbox as ti
from tests import test_v2_interventions as tiv
from tests import test_v2_retry_limit as rl
from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.entrypoints import decision_reconcile  # noqa: E402
from factonio.projections import memo  # noqa: E402
from factonio.projections import workstreams as ws  # noqa: E402
from factonio.verification.decision_proof import Interaction, Principal  # noqa: E402

REPO_BODY = "- Repository: `acme/sample`\n"
PRINCIPAL = Principal("owner-1", "session-1", "dashboard")
_PROOFS = itertools.count(1)


def confirmation(rid: str, payload: Any, *, principal: Principal = PRINCIPAL, ttl: float = 60, **over: Any) -> Interaction:
    """The host's record of the owner confirming exactly ``payload`` (``over``: a confirmation of something else)."""
    p = payload if isinstance(payload, dict) else {}
    inputs = p.get("inputs")
    fields = {"proof_id": f"proof-{next(_PROOFS)}", "principal": principal, "request_id": rid,
              "version": p.get("version"), "choice": p.get("choice"),
              "inputs": dict(inputs) if isinstance(inputs, dict) else {},
              "expires_at": datetime.now(timezone.utc) + timedelta(seconds=ttl), **over}
    return Interaction(**fields)


class OwnerHost:
    """A host that attests ``principal`` and holds one confirmation beside the request (never in its body)."""

    def __init__(self) -> None:
        self.who: Optional[Principal] = PRINCIPAL
        self.held: Optional[Interaction] = None

    def principal(self, _request: Any) -> Optional[Principal]:
        return self.who

    def interaction(self, _request: Any) -> Optional[Interaction]:
        return self.held


def trigger(**kwargs: Any) -> None:
    """One delivery of a Kanban transition or tick to the production observer."""
    decision_reconcile.observer(ws.load_scope)(**kwargs)


def _verified(meta: dict[str, Any], body: str) -> list[dict[str, Any]]:
    rows = [{"id": "t_b", "title": "[build] Unit", "status": "done", "skill": "factonio:build", "offset": 1,
             "meta": meta, "body": body}]
    return rows + [{"id": f"t_v{kind[0]}", "title": f"[verify:{kind}] Unit", "status": "done", "offset": n,
                    "skill": f"factonio:verify-{kind}", "meta": {**meta, "verdict": "pass"}, "body": body}
                   for n, kind in ((2, "code"), (3, "behavior"))]


_LINKS = [("t_b", "t_vc"), ("t_b", "t_vb")]


def rejection(home: Any) -> None:
    ti._seed_rejection(home)
    ti._capture(ti._gate_result())


def newer_build(home: Any, status: str = "running") -> None:
    """A Retry of the rejected Unit: #642 retires its old round."""
    ti._insert(home, "ws-r", [{"id": "t_retry", "title": "[build] Unit", "status": status, "skill": "factonio:build",
                               "offset": 9, "meta": ti._PR7, "body": REPO_BODY}])
    memo.clear()  # rows inserted directly carry no Kanban event to move the memo


def design(home: Any) -> None:
    ti._register(home)
    ti._insert(home, "ws-d", [
        {"id": "t_b", "title": "[build] F", "status": "done", "skill": "factonio:build", "offset": 0,
         "meta": {"repo": "acme/sample", "pr_number": 9}, "body": REPO_BODY},
        {"id": "t_ds", "title": "[design] Flow", "status": "done", "skill": "factonio:design", "offset": 1,
         "body": REPO_BODY}])


def blocked(home: Any, *, structured: bool = True) -> None:
    from factonio import trail
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    ti._register(home)
    with connect_closing(db_path=home / "kanban.db") as conn:
        run = tiv._seed(home, conn, "t_ask")
        if structured:
            trail.log_decision("intervention_request", card_id="t_ask", workstream="ws-iv", actor="worker", why="ask",
                               result="recorded", evidence=tiv._request(run))
        with conn:
            conn.execute("UPDATE tasks SET body = ? WHERE id = 't_ask'", (REPO_BODY,))
        assert kanban_db.block_task(conn, "t_ask", reason="Which cold cases?", kind="needs_input")


def harness_idle(home: Any) -> Any:
    return ti.fx_harness_repo(home)


def harness_link(home: Any, name: str) -> None:
    """One more active Workstream on the Harness Repository."""
    ti._insert(home, name, [{"id": f"t_{name}", "title": "[build] z", "status": "running", "skill": "factonio:build",
                             "offset": 1, "meta": {"repo": "acme/svc", "pr_number": 3}}])


def harness_active(home: Any) -> None:
    harness_idle(home)
    harness_link(home, "ws-h1")


def land(home: Any) -> None:
    ti._register(home, merge_policy="ask")
    ti._insert(home, "ws-l", _verified({"repo": "acme/sample", "pr_number": 7, "head_sha": ti.GATE_HEAD}, REPO_BODY),
               links=_LINKS)
    ti._capture(ti._gate_result())


def publish(home: Any) -> None:
    ti._register(home, publish_policy="ask")
    target = f"- Local branch target: `feat-x` (base=`main`, head=`{ti.SHA}`)\n"
    ti._insert(home, "ws-p", _verified({"repo": "acme/sample", "branch": "feat-x", "head_sha": ti.SHA},
                                       REPO_BODY + target), links=_LINKS)


def retry_limit(_home: Any) -> None:
    from tests._repo_fixtures import _tools

    card = rl._assessed(_tools())
    rl._complete(card, rl._full_fix(card))


@contextlib.contextmanager
def retry_home() -> Iterator[Any]:
    with rl._home() as home:
        yield home


# kind -> (its isolated home, the seed of one obligation of that kind). `plan_review` has no production source yet.
SOURCES: dict[str, tuple[Callable[[], Any], Callable[[Any], Any]]] = {
    "blocker_answer": (ti._home, blocked), "design_review": (ti._home, design), "retry_limit": (retry_home, retry_limit),
    "countersign": (ti._home, rejection), "harness_grant": (ti._home, harness_active), "publish": (ti._home, publish),
    "land": (ti._home, land)}
