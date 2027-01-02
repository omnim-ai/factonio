"""One Board effect per admission. Only the admitting process has permission to create.

Record the new id before the board transaction commits. After interruption the dispatcher
can therefore confirm the exact Card or cancel the reservation, never make a second Card.
"""

from __future__ import annotations

from typing import Any, Callable

from .. import ledger
from ..foundation.store_kanban import board_id, board_txn, open_board_ro
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES
from ..ledger.builds import admit


class BuildCard:
    question: dict[str, Any] | None = None

    def __init__(self, request: ledger.Event, events: list[ledger.Event], *, board: str | None = None,
                 create: Callable[[], dict[str, Any]] | None = None):
        self.request = request
        self.board = board
        self.create = create
        self.result: dict[str, Any] = next((e.data["receipt"] for e in events if e.cause == request.id
                            and e.type == "observation.recorded" and e.data["kind"] == "build_card"), {})

    def look(self) -> str:
        if self.request.data["board"] != board_id(self.board):
            return "wait"
        if not self.result:
            return "create" if self.create else "refused"
        with open_board_ro(self.board) as conn:
            row = conn.execute("SELECT 1 FROM tasks WHERE id=?", (self.result["build_card_id"],)).fetchone()
        if not row:
            self.result = {}
            return "refused"
        return "done"

    def perform(self, step: str) -> None:
        assert self.create is not None
        self.result = self.create()

    def confirmed(self) -> None:
        pass

    def told(self) -> str:
        return ""


def accept_request(stream: str, events: list[ledger.Event], data: dict[str, Any]) -> ledger.New:
    """Check inside the append transaction, even if a rival passed preflight at the same time."""
    from ..ledger.plans import pending_start
    from .pause_history import check_board_claim
    if pending_start(events):
        raise ledger.LedgerUnavailable("An earlier start still needs confirmation. Try again after the next board check.")
    check_board_claim(stream, events, data["board"])
    from ..config.config.settings import private_digest
    # Define may be confirmed from a saved reservation, long after the original is gone.
    return ledger.New("request.accepted", "orchestrator", dict(data, request_mark=private_digest(data["request"])))


def reserve_define(stream: str, board: str | None, card: str, accepted: dict[str, Any]) -> ledger.Event:
    def reserve(events: list[ledger.Event]) -> list[ledger.New]:
        proposal = accept_request(stream, events, dict(accepted, board=board_id(board), card_id=card))
        return [ledger.New("observation.recorded", "system", dict(proposal.data, kind="define_start"))]
    return ledger.append(stream, reserve)[0]


def confirm_start(start: ledger.Event, board: str | None) -> bool:
    """Under the spawn lock, after the board transaction ended, also on the next turn after a crash."""
    from ..foundation.store_kanban import WORKSTREAM_SELECT
    from ..ledger.plans import pending_start

    data = dict(start.data)
    del data["kind"]
    if start.actor != "system" or not data.get("card_id") or data.get("board") != board_id(board):
        raise ledger.LedgerUnavailable("Cannot confirm the start on this board. Check the original board.")
    with open_board_ro(board) as conn:
        row = conn.execute(f"SELECT {WORKSTREAM_SELECT} FROM tasks WHERE id=?", (data["card_id"],)).fetchone()
    if row and row[0] != start.stream:
        raise ledger.LedgerUnavailable("The Card belongs to another Workstream. Check the original board.")
    end = (ledger.New("request.accepted", "orchestrator", data, cause=start.id) if row else
           ledger.New("observation.recorded", "system", {"kind": "start_cancelled"}, cause=start.id))
    ledger.append(start.stream, lambda events: [end] if pending_start(events) == start else [])
    return row is not None


def start_direct(conn: Any, stream: str, unit: str | None, board: str | None, accepted: dict[str, Any],
                 title: str, base: str, create: Callable[[], str]) -> tuple[str, bool]:
    """The receipt of this exact request, or one new delivery under the board lock."""
    from ..ledger.plans import governing_plan

    plan = governing_plan(ledger.read(stream))
    direct = dict(accepted, card_id=None, board=board_id(board), unit=unit)
    if plan.direct and plan.origin and plan.card_id:
        keys = ("identity", "board", "repository", "unit", "escaped_from", "mode", "issue_number")
        if any(plan.origin.data.get(k) != direct[k] for k in keys):
            raise ValueError("This Workstream already started with another request.")
        row = conn.execute("SELECT status FROM tasks WHERE id=?", (plan.card_id,)).fetchone()
        if not row or row[0] in INACTIVE_CARD_STATUSES:
            raise ValueError(f"This request already ran as Build Card {plan.card_id}, which is {'finished' if row else 'gone'}. Nothing was "
                             "started. Continue in its Workstream, or start it again under another title.")
        return plan.card_id, True
    facts = dict(repo=accepted["repository"], slug=accepted["repo"], kind="build", decision_id=None, charge=0,
                 reason="first_build", title=title, base=base, mandatory=[], direct=True, repro_linked=False)
    return deliver(conn, stream, unit, board, facts, create, direct=direct), False


def deliver(conn: Any, stream: str, unit: str | None, board: str | None, facts: dict[str, Any],
            perform: Callable[[], str], *, automatic: bool = False, direct: dict[str, Any] | None = None,
            check: Callable[[], None] | None = None) -> str:
    target = board_id(board)

    def reserve(events: list[ledger.Event]) -> list[ledger.New]:
        if check:
            check()  # under the ledger writer lock, also across boards
        origin = [accept_request(stream, events, direct)] if direct is not None else []
        return [*origin, *admit(events, unit=unit, board=target, facts=facts, automatic=automatic)]

    request = ledger.append(stream, reserve)[-1]

    def create() -> dict[str, Any]:
        with board_txn(conn):
            card_id = perform()
            seq, created = conn.execute("SELECT rowid, created_at FROM tasks WHERE id=?", (card_id,)).fetchone()
            receipt = {"build_card_id": card_id, "seq": seq, "created_at": created}
            seen = ledger.New("observation.recorded", "system", {"kind": "build_card", "receipt": receipt}, cause=request.id)
            if not ledger.append(stream, lambda events: [seen] if request in ledger.outstanding(events) else []):
                raise ledger.LedgerUnavailable("The Build is no longer owed.")
        return receipt

    action = BuildCard(request, [], board=board, create=create)
    if action.look() != "create":
        raise ledger.LedgerUnavailable("The Build's board changed.")
    try:
        action.perform("create")
    finally:
        # Even if commit lost its reply, confirm the receipt rather than retrying the create.
        checked = BuildCard(request, ledger.read(stream), board=board)
        outcome = checked.look()
        if outcome != "wait":
            end = ledger.New("action.settled", "system", {"outcome": outcome, "result": checked.result}, cause=request.id)
            if not ledger.append(stream, lambda events: [end] if request in ledger.outstanding(events) else []):
                raise ledger.LedgerUnavailable("Cannot confirm the Build's receipt.")
    if outcome != "done":
        raise ledger.LedgerUnavailable("The Build Card could not be confirmed.")
    return str(checked.result["build_card_id"])
