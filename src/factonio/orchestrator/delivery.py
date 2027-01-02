"""Match an owner command to an open offer; never infer authority from a surface name."""

from typing import Any, Callable

from .. import ledger
from ..config.config import resolve_merge_policy, resolve_publish_policy
from ..ledger import New
from ..ledger.questions import Conflict, questions
from .common import digest_of
from ..repos import Publication
from .land_questions import same_land
from .publish_questions import same_publish

Row = dict[str, Any]
SAME: dict[str, Callable[[Row, Row], bool]] = {"land": same_land, "publish": same_publish}
FIELD: dict[str, str] = {"land": "landing", "publish": "publication"}
POLICY: dict[str, str] = {"land": "merge_policy", "publish": "publish_policy"}


def bound(data: Row) -> Row:
    """The fields whose equality lets a direct command answer an open proposal."""
    from ..ledger.questions import delivery_terms
    return dict(data, delivery_mark=digest_of(delivery_terms(data)))


def recorded_offer(data: Row) -> Row:
    """The owner may approve projected prose but must be able to act on the original destination."""
    from ..ledger.events import recorded
    offer = recorded(bound(data))
    if any(offer.get(k) != data.get(k) for k in (
            "repo", "slug", "host", "target", "remote", "source", "branch", "head", "base", "base_sha", "change_id", "card_id", "fetch")):
        raise ValueError("The destination, branch or commit cannot be recorded intact. Check the delivery target.")
    return offer


def related(kind: str, prior: Row, new: Row) -> bool:
    if prior["slug"] != new["slug"]:
        return False
    if kind == "land":
        return bool(prior["change_id"] == new["change_id"])
    return bool(prior["branch"] == new["branch"] or prior["head"] == new["head"])


def stream_of(data: Row) -> str:
    stream = data["workstream"] or data.get("verified_stream") or f"repo:{data['slug']}"
    try:
        ledger.events.check_stream(stream)
    except ValueError:
        return "factory"
    return str(stream)


def command(stream: str, data: Row) -> tuple[str, str]:
    kind = data["kind"]
    if not data["initial"]["refused"]:
        for q in questions(ledger.read(stream)).values():
            if q.end or q.asked.data["kind"] != kind:
                continue
            proposal = q.asked.data[FIELD[kind]]
            if SAME[kind](proposal, bound(data)):
                return q.asked.id, q.asked.data["digest"]
            if (proposal["repo"], proposal["head"]) == (data["repo"], data["head"]):
                raise Conflict(f"Answer the open {FIELD[kind]} question {q.asked.id} first.")
    return "", digest_of(data)


def propose(data: Row) -> Row | None:
    kind = data["kind"]
    field = POLICY[kind]
    policy = (resolve_publish_policy if kind == "publish" else resolve_merge_policy)(repo_slug=data["slug"])
    if data["agent"] and kind == "publish" and policy != data["consent"][field]:
        return dict(data["initial"], refused=True, check=field, error="Publication policy changed.")
    data.update(agent=True, consent={field: policy, "approval": "none"})
    if policy != "ask":
        return None
    data["workstream"] = data["workstream"] or data.get("verified_stream")
    if not data["workstream"] and kind == "land":
        data["workstream"] = f"repo:{data['slug']}"
    if not data["workstream"]:
        raise ValueError("Give the Workstream whose verified change should be published.")
    if kind == "publish":
        proposal = Publication(New("action.requested", "orchestrator", data), [])
        if proposal.look() not in ("push", "create"):
            return dict(proposal.result, refused=True, waiting_for_owner=False)
    return None
