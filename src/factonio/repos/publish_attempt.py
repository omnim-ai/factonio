"""Direct GitHub Publish after an interruption (pure): what the recorded stages of a branch prove, and the one step that may
follow. A record is evidence of an effect, never permission for one: the shell (`repos.publish_direct`) runs only after
`land_gate.publish_authorization` allowed this very call.

Each write has a record of its own before it is sent, so a write without a recorded answer may still arrive. Only the number
that the forge gave in answer to a request ties a pull request to it. Without that number the request stays pending, however
long and whatever is open meanwhile: a pull request of the same branches, commit and text can be somebody else's.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, NamedTuple, Optional

from ..foundation.validators import (
    DEFAULT_GITHUB_HOST, PRESENT, UNKNOWN, is_network_remote_url, validate_branch_field,
)
from ..foundation.vocabulary import PUBLISH_INTENT_DECISION, stored_text

RECORD_KEY = "direct_publish"  # the evidence key of every row of this route
# ``step`` of a record. Before a write, and the answer to a creation:
PUSH, CREATE, CREATED = "push", "create", "created"
# What the outcome of a call settles; ``UNSETTLED`` nothing.
PUSHED, PUSH_REFUSED, NOT_OPENED, CONFIRMED, UNSETTLED = "pushed", "push_refused", "not_opened", "confirmed", "unsettled"

_PR_URL_RE = re.compile(r"https://([^/\s]+)/([^/\s]+/[^/\s]+)/pull/([1-9][0-9]{0,17})")
LIST_LIMIT, NAME_LIMIT = 1000, 20


# --- terms --------------------------------------------------------------------------------------------------------------


class Terms(NamedTuple):
    """One request as fingerprints: they compare exactly, survive the Trail's scrubbing and name no path or text."""

    target: str  # the branch on the repository
    destination: str  # where its remote pushes
    request: str  # everything asked for
    head_sha: str


def _fingerprint(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts).encode("ascii")).hexdigest()


def request_terms(*, host: Optional[str], repo: str, branch: str, destination: str, remote: str, base: str, head_sha: str,
                  title: str, body: str, draft: bool, workstream: Optional[str]) -> Terms:
    where = f"{(host or DEFAULT_GITHUB_HOST).lower()}/{repo.lower()}"
    # A network destination was matched to the repository already; its URL can carry a credential that changes.
    pushes_to = _fingerprint("repo", where) if is_network_remote_url(destination) else _fingerprint("path", destination)
    target = _fingerprint(where, branch)
    return Terms(target, pushes_to, _fingerprint(target, pushes_to, remote, base, head_sha, title, body, draft,
                                                 (workstream or "").strip()), head_sha)


# --- history ------------------------------------------------------------------------------------------------------------


@dataclass
class Push:
    attempt_id: str
    destination: str
    head_sha: str
    state: str = UNSETTLED


@dataclass
class Creation:
    attempt_id: str
    request: str
    receipt_id: str
    change_id: Optional[int] = None
    state: str = UNSETTLED


@dataclass
class History:
    """The newest push and every creation of one branch. ``announced``: every ``(attempt, write)`` with an intent.
    ``unclear``: a record is unreadable, contradicts another or names an intent that is not there."""

    push: Optional[Push] = None
    creations: dict[str, Creation] = field(default_factory=dict)
    announced: set[tuple[str, str]] = field(default_factory=set)
    unclear: bool = False
    unattributed: bool = False

    def add(self, record: Mapping[str, Any]) -> bool:
        """Apply one record; ``False`` when it cannot follow the ones before it."""
        step, attempt_id = record["step"], record["attempt_id"]
        if not self.announced.issuperset((attempt_id, write) for write in record["sent"]):
            return False
        if step in (PUSH, CREATE):
            self.announced.add((attempt_id, step))
        if step == PUSH:
            self.push = Push(attempt_id, record["destination"], record["head_sha"])
        elif step == CREATE:
            return self._requested(record)
        elif step in (PUSHED, PUSH_REFUSED):
            if self.push is not None and self.push.attempt_id == attempt_id:
                self.push.state = step
        elif step != UNSETTLED:
            return self._answered(self.creations.get(attempt_id), step, record.get("change_id"))
        return True

    def _requested(self, record: Mapping[str, Any]) -> bool:
        attempt_id, receipt_id = record["attempt_id"], record.get("receipt_id")
        if attempt_id in self.creations or not isinstance(receipt_id, str):
            return False
        # A creation is only requested once its commit was seen on the remote.
        self.push = Push(attempt_id, record["destination"], record["head_sha"], PUSHED)
        self.creations[attempt_id] = Creation(attempt_id, record["request"], receipt_id)
        return True

    @staticmethod
    def _answered(creation: Optional[Creation], step: str, change_id: Any) -> bool:
        if creation is None or creation.state == NOT_OPENED:
            return False
        if step == NOT_OPENED:
            creation.state = NOT_OPENED
            return creation.change_id is None
        if step not in (CREATED, CONFIRMED) or not _is_number(change_id) or creation.change_id not in (None, change_id):
            return False
        creation.change_id = change_id
        if step == CONFIRMED:
            creation.state = CONFIRMED
        return True


def _is_number(value: Any) -> bool:
    return type(value) is int and value > 0


def _well_formed(record: Any) -> bool:
    return isinstance(record, Mapping) and record.get("sent") in ([], [PUSH], [CREATE], [PUSH, CREATE]) and all(
        isinstance(record.get(key), str) and record[key]
        for key in ("attempt_id", "target", "destination", "request", "head_sha", "step"))


def _in_place(row: Mapping[str, Any], step: str) -> bool:
    """Whether a row of this kind can hold ``step``: intents announce, outcomes settle, either may keep the number."""
    if step != CREATED and (row["decision"] == PUBLISH_INTENT_DECISION) != (step in (PUSH, CREATE)):
        return False
    return (row["result"] == "published") == (step == CONFIRMED)


def _is_unreadable(row: Mapping[str, Any], evidence: Mapping[str, Any]) -> bool:
    """A row without a usable record that may have held one of this route: an intent for a fork names its target."""
    return RECORD_KEY in evidence or row["decision"] == PUBLISH_INTENT_DECISION and not all(
        isinstance(evidence.get(key), str) for key in ("attempt_id", "target_repo"))


def _is_unattributed(evidence: Mapping[str, Any], branch: Mapping[str, Any]) -> bool:
    """A creation that an older version saw succeed and never confirmed: it kept nothing that says which one it was."""
    gate = evidence.get("gate")
    return isinstance(gate, Mapping) and gate.get("created") is True and gate.get("published") is not True \
        and "target" not in evidence and str(evidence.get("repo")).lower() == str(branch["repo"]).lower() \
        and all(evidence.get(key) == branch[key] for key in ("branch", "base_branch", "head_sha"))


def read_history(rows: Iterable[Mapping[str, Any]], terms: Terms, branch: Mapping[str, Any]) -> History:
    """The history of the target of ``terms`` from every ``publish_intent`` and ``publish_change`` row in append order,
    whoever wrote them. ``branch`` (``repo``, ``branch``, ``base_branch``, ``head_sha``) finds the rows of older versions. An
    unreadable intent of its Repository ``slug`` can be about any branch, so it makes this one unclear too."""
    history = History()
    for row in rows:
        evidence = row["evidence"] if isinstance(row["evidence"], Mapping) else {}
        record: Any = evidence.get(RECORD_KEY)
        if _well_formed(record):
            if record["target"] == terms.target and not (_in_place(row, record["step"]) and history.add(record)):
                history.unclear = True
        elif _is_unreadable(row, evidence):
            history.unclear |= row["repo_slug"] in (None, "", stored_text(branch["slug"]))
        elif row["decision"] != PUBLISH_INTENT_DECISION and _is_unattributed(evidence, branch):
            history.unattributed = True
    return history


# --- decisions ----------------------------------------------------------------------------------------------------------


class Stop(NamedTuple):
    check: str
    reason: str
    failed: bool = False  # something could not be read, rather than forbids the write


_NEW_BRANCH = "To go on without it, publish the commit from a branch with another name."
UNCLEAR = Stop("state_unknown", "state_unknown: the recorded publications of this branch contradict each other or cannot be "
                                "read, so what they did is unknown. Nothing was sent. Restore the Decision Trail first.")
PENDING = Stop("change_unconfirmed", "An earlier request for a pull request from this branch got no answer that names one. It "
                                     "may still open one, so no second one is requested, and a pull request that looks the "
                                     f"same is not taken for it. Nothing was sent. {_NEW_BRANCH}")
UNATTRIBUTED = Stop("change_unconfirmed", "An earlier publication opened a pull request for this commit without recording "
                                          f"which one. No second one is requested. Nothing was sent. {_NEW_BRANCH}")


def _other_request(number: Optional[int]) -> Stop:
    return Stop("change_unconfirmed", f"Pull request #{number} of this branch, opened by an earlier publication with another "
                                      "commit, text or target, is not confirmed yet. Publish that one again with exactly its "
                                      "terms first. Nothing was sent. Or publish this commit from a branch with another name.")


def resume(history: History, terms: Terms) -> Stop | Creation | None:
    """Why nothing may be sent, or the creation to confirm instead (``CONFIRMED``: it has its receipt already), or ``None``
    when no earlier creation stands in the way."""
    if history.unclear:
        return UNCLEAR
    unsettled = [c for c in history.creations.values() if c.state == UNSETTLED]
    if any(c.change_id is None for c in unsettled):
        return PENDING
    foreign = next((c for c in unsettled if c.request != terms.request), None)
    if foreign is not None:
        return _other_request(foreign.change_id)
    known = unsettled or [c for c in history.creations.values() if c.state == CONFIRMED and c.request == terms.request]
    if known:
        return known[-1]
    return UNATTRIBUTED if history.unattributed else None


def push_step(push: Optional[Push], terms: Terms, state: str, tip: Optional[str]) -> Stop | bool:
    """Whether to push, given the newest recorded ``push`` of the branch and what the remote has now (`lookup_state`)."""
    if push is None:
        return True
    if state == UNKNOWN:
        return Stop("push_check_failed", "The branch could not be read on the remote, so whether an earlier push arrived is "
                                         "unknown. Nothing was pushed.", failed=True)
    here = push.destination == terms.destination
    if push.state == UNSETTLED and not (here and tip == push.head_sha):
        return Stop("push_unconfirmed", "An earlier push of this branch got no answer and its commit is not on the remote. It "
                                        "may still arrive, so nothing was pushed. Publish again once it is there, or push that "
                                        "commit by hand first.")
    if tip == terms.head_sha:
        return False
    if push.state == PUSHED and here and push.head_sha == terms.head_sha and tip is not None:
        return Stop("push_conflict", "The branch was moved on the remote after this commit was pushed to it. It was left as it "
                                     "is and nothing was pushed.")
    return True


def create_stop(terms: Terms, head: tuple[str, Optional[str]], base_state: str) -> Optional[Stop]:
    """Why the remote does not allow the creation now: the branch must be at the commit and the base must be there."""
    asked = "No pull request was requested."
    if head[0] == UNKNOWN:
        return Stop("push_check_failed", f"The pushed branch could not be read on the remote. {asked}", failed=True)
    if head[1] != terms.head_sha:
        return Stop("push_conflict", f"The branch is not at the verified commit on the remote. {asked}")
    if base_state == UNKNOWN:
        return Stop("base_check_failed", f"The base branch could not be read on the remote. {asked}", failed=True)
    return None if base_state == PRESENT else Stop("base_missing", f"The base branch is not on the remote any more. {asked}")


def names_to_check(listed: Any, branch: str, base: str) -> Optional[list[str]]:
    """The branch names in ``listed`` that Git has not accepted yet; ``None`` for a listing that is malformed, or too long to
    be complete or to be checked."""
    if not isinstance(listed, list) or len(listed) > LIST_LIMIT or not all(map(_is_listed, listed)):
        return None
    names = {pr[key] for pr in listed for key in ("headRefName", "baseRefName")} - {branch, base}
    return sorted(names) if len(names) <= NAME_LIMIT else None


def listing_stop(listed: Optional[list[dict[str, Any]]], branch: str, base: str) -> Optional[Stop]:
    """Why the open pull requests ``listed`` for ``branch`` (``None``: not all usable) do not prove that none leads from it to
    ``base``."""
    if listed is None:
        return Stop("change_check_failed", "The open pull requests of this branch could not all be read, so whether there is "
                                           "one already is unknown. No pull request was requested.", failed=True)
    found = next((pr["number"] for pr in listed if pr["state"] == "OPEN" and not pr["isCrossRepository"]
                  and (pr["headRefName"], pr["baseRefName"]) == (branch, base)), None)
    return None if found is None else Stop(
        "change_conflict", f"Pull request #{found} is already open between these branches, and nothing recorded shows that this "
                           "request opened it. It was not taken for it, and no second one was requested.")


def _is_listed(pr: Any) -> bool:
    if not isinstance(pr, dict) or not _is_number(pr.get("number")) or not isinstance(pr.get("isCrossRepository"), bool) \
            or pr.get("state") not in ("OPEN", "CLOSED", "MERGED"):
        return False
    try:
        return all(validate_branch_field(pr.get(key), key) == pr[key] for key in ("headRefName", "baseRefName"))
    except ValueError:
        return False


# --- the pull request ---------------------------------------------------------------------------------------------------


def _named(url: str, host: Optional[str], repo: str) -> Optional[int]:
    found = _PR_URL_RE.fullmatch(url)
    if found is None or (found[1].lower(), found[2].lower()) != ((host or DEFAULT_GITHUB_HOST).lower(), repo.lower()):
        return None
    return int(found[3])


def created_number(printed: str, host: Optional[str], repo: str) -> Optional[int]:
    """The pull request ``gh pr create`` printed: ``None`` unless it names exactly one, on this host and repository."""
    urls = {line.strip() for line in printed.splitlines() if "://" in line}
    return _named(urls.pop(), host, repo) if len(urls) == 1 else None


def _comes_from(live: Mapping[str, Any], repo: str) -> bool:
    """Whether the forge names ``repo`` as the source: in full or by owner and name, with nothing it supplies against it.
    Older versions of ``gh`` leave ``nameWithOwner`` out or empty."""
    head, owner = live.get("headRepository"), live.get("headRepositoryOwner")
    if live.get("isCrossRepository") is not False or not isinstance(head, Mapping) or not isinstance(owner, Mapping | None):
        return False
    login, name = repo.lower().split("/", 1)
    said = [(head.get("nameWithOwner"), repo.lower()), ((owner or {}).get("login"), login), (head.get("name"), name)]
    agrees = [None if value in (None, "") else isinstance(value, str) and value.lower() == want for value, want in said]
    return False not in agrees and (agrees[0] is True or agrees[1:] == [True, True])


def readback_problem(live: Mapping[str, Any], number: int, *, host: Optional[str], repo: str, branch: str, base: str,
                     head_sha: str, draft: bool) -> Optional[str]:
    """How ``live`` differs from the open pull request ``number`` that was asked for, its source included."""
    head, live_base, state = str(live.get("headRefOid") or "").lower(), live.get("baseRefName"), live.get("state")
    if (head, live_base, state) != (head_sha, base, "OPEN"):
        return f"head {head or '?'} vs {head_sha}, base {live_base or '?'} vs {base}, state {state or '?'} vs OPEN"
    if not _is_number(live.get("number")) or live["number"] != number or _named(str(live.get("url")), host, repo) != number:
        return f"it does not identify itself as #{number} of this repository"
    if live.get("isDraft") is not draft:
        return f"draft {live.get('isDraft')} vs {draft}"
    if live.get("headRefName") != branch or not _comes_from(live, repo):
        return "it does not come from this branch of this repository"
    return None
