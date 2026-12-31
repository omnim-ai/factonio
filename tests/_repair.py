"""Exercise the shared decision path after a test supplies a worker's handoff directly."""

from typing import Any


def question(stream: str, card: str) -> Any:
    from factonio import ledger
    from factonio.ledger.questions import questions
    from factonio.orchestrator.decisions import handoff_question

    handoff_question(task_id=card)
    found = [q for q in questions(ledger.read(stream)).values() if q.asked.data.get("facts", {}).get("card_id") == card]
    return found[-1] if found else None


def answer(stream: str, card: str, option: str, note: str = "", *, worker: bool = False) -> dict[str, Any]:
    from factonio import ledger
    from factonio.orchestrator.decisions import decide
    from factonio.verification.decision_host import Caller

    q = question(stream, card)
    assert q, f"No question for {card} in {stream}"
    result = decide(stream, q.asked.id, option, note, q.asked.data["digest"], Caller("desktop", worker, (), True))
    history = ledger.read(stream)
    [request] = [e for e in history if e.type == "action.requested" and e.cause == result["decision_id"] and e.data["kind"] != "tell_session"]
    end = next((e for e in history if e.type == "action.settled" and e.cause == request.id), None)
    if end:
        assert end.data["outcome"] == "done", end
        result["task_id"] = end.data.get("result", {}).get("card_id")
    return result
