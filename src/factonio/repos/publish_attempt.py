"""Direct GitHub Publish after an interruption (pure): what the recorded stages of a branch prove, and the one step that may
follow. A record is evidence of an effect, never permission for one: the shell (`repos.publish_direct`) runs only after
`land_gate.publish_authorization` allowed this very call.

Each write has a record of its own before it is sent, so a write without a recorded answer may still arrive. Two things tie a
pull request to the request for it: the number that the forge answered with or, when no answer came, the marker that only
this request carried, on the only pull request its branch ever had. Without either the request stays pending, however long
and whatever is open meanwhile: a pull request of the same branches, commit and text can be somebody else's.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, NamedTuple, Optional

from ..foundation.validators import (
    DEFAULT_GITHUB_HOST, PRESENT, UNKNOWN, is_network_remote_url, validate_branch_field,
)
from ..foundation.vocabulary import PUBLISH_INTENT_DECISION, stored_text
from .publish_rules import NOT_OPENED as REFUSALS, Cause, create_failed_error, failed_cause

RECORD_KEY = "direct_publish"  # the evidence key of every row of this route
# ``step`` of a record. Before a write, and the answer to a creation:
PUSH, CREATE, CREATED = "push", "create", "created"
# What the outcome of a call settles; ``UNSETTLED`` nothing.
PUSHED, PUSH_REFUSED, NOT_OPENED, CONFIRMED, UNSETTLED = "pushed", "push_refused", "not_opened", "confirmed", "unsettled"
MISNAMED = "misnamed"  # the answer named something else than one pull request of this repository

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


# --- marker -------------------------------------------------------------------------------------------------------------

# The marker of a creation is public and no permission. Its random link is recorded before the request is sent.
_LINK_RE = re.compile(r"[0-9a-f]{32}")
_MARKERS_RE = re.compile(r"<!--[ \t]*factonio-publish\b[^\n]*?-->", re.IGNORECASE)


def _marker(link: str) -> str:
    return f"<!-- factonio-publish: {link} -->"


def outgoing_body(body: str, link: str) -> str:
    """The description as sent: the marker as an HTML comment of its own, a blank line, and ``body`` untouched. The marker
    comes first because a code fence that ``body`` leaves open would display anything after it."""
    return f"{_marker(link)}\n\n{body}"


def carries_link(live: Any, link: str, body: str) -> bool:
    """Whether the description ``live`` holds the marker of ``link`` once and intact, and no other marker than those that the
    published ``body`` had itself. The text around it may have been edited."""
    if not isinstance(live, str) or live.lower().count(link) != 1:
        return False
    return Counter(_MARKERS_RE.findall(live)) - Counter(_MARKERS_RE.findall(body)) == Counter([_marker(link)])


# --- history ------------------------------------------------------------------------------------------------------------


@dataclass
class Push:
    attempt_id: str
    destination: str
    head_sha: str
    state: str = UNSETTLED
    before: Optional[Push] = None


@dataclass
class Creation:
    attempt_id: str
    request: str
    receipt_id: str
    link: Optional[str] = None
    change_id: Optional[int] = None
    state: str = UNSETTLED


@dataclass
class History:
    """The newest push and every creation of one branch. ``announced``: every ``(attempt, write)`` with an intent; ``sent``:
    those a later row says were sent. ``unclear``: a record is unreadable, contradicts another or names an intent that is not
    there."""

    push: Optional[Push] = None
    creations: dict[str, Creation] = field(default_factory=dict)
    announced: set[tuple[str, str]] = field(default_factory=set)
    sent: set[tuple[str, str]] = field(default_factory=set)
    unclear: bool = False
    unattributed: bool = False

    def add(self, record: Mapping[str, Any]) -> bool:
        """Apply one record; ``False`` when it cannot follow the ones before it."""
        step, attempt_id = record["step"], record["attempt_id"]
        self.sent.update((attempt_id, write) for write in record["sent"])
        if not self.announced >= self.sent:
            return False
        if step in (PUSH, CREATE):
            self.announced.add((attempt_id, step))
        if step == PUSH:
            self.push = Push(attempt_id, record["destination"], record["head_sha"], before=self.push)
        elif step == CREATE:
            return self._requested(record)
        if step in (UNSETTLED, PUSHED):
            self._withdraw(attempt_id)
        if step in (PUSHED, PUSH_REFUSED):
            if self.push is not None and self.push.attempt_id == attempt_id:
                self.push.state = step
        elif step not in (PUSH, UNSETTLED):
            return self._answered(self.creations.get(attempt_id), step, record.get("change_id"))
        return True

    def _withdraw(self, attempt_id: str) -> None:
        """The outcome of a call names every write it sent. One that it only announced (the row was written, but the Trail did
        not say so) was never sent and never will be."""
        creation, unsent = self.creations.get(attempt_id), self.announced - self.sent
        if (attempt_id, PUSH) in unsent and self.push is not None \
                and (self.push.attempt_id, self.push.state) == (attempt_id, UNSETTLED):
            self.push = self.push.before
        if (attempt_id, CREATE) in unsent and creation is not None and creation.state == UNSETTLED:
            creation.state = NOT_OPENED

    def _requested(self, record: Mapping[str, Any]) -> bool:
        attempt_id, receipt_id, link = record["attempt_id"], record.get("receipt_id"), record.get("link")
        if attempt_id in self.creations or not isinstance(receipt_id, str) or not self._is_new(link):
            return False
        # A creation is only requested once its commit was seen on the remote.
        self.push = Push(attempt_id, record["destination"], record["head_sha"], PUSHED)
        self.creations[attempt_id] = Creation(attempt_id, record["request"], receipt_id, link)
        return True

    def _is_new(self, link: Any) -> bool:
        return link is None or isinstance(link, str) and _LINK_RE.fullmatch(link) is not None \
            and all(creation.link != link for creation in self.creations.values())

    @staticmethod
    def _answered(creation: Optional[Creation], step: str, change_id: Any) -> bool:
        if creation is None or creation.state == NOT_OPENED:
            return False
        if step == NOT_OPENED:
            creation.state = NOT_OPENED
            return creation.change_id is None
        if step == MISNAMED:
            creation.link = None  # an answer that contradicts the marker leaves nothing to go by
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


def _is_unattributed(row: Mapping[str, Any], evidence: Mapping[str, Any], branch: Mapping[str, Any]) -> bool:
    """A creation that an older version sent and never confirmed, unless its error says that none was opened: that version
    kept nothing that says which one it was."""
    gate = evidence.get("gate")
    return isinstance(gate, Mapping) and gate.get("published") is not True \
        and "target" not in evidence and str(evidence.get("repo")).lower() == str(branch["repo"]).lower() \
        and all(evidence.get(key) == branch[key] for key in ("branch", "base_branch", "head_sha")) \
        and (gate.get("created") is True or gate.get("check") == "create_failed" and not _says_refused(row, evidence))


def _says_refused(row: Mapping[str, Any], evidence: Mapping[str, Any]) -> bool:
    """Whether the error of a failed creation is, word for word, one that Factonio gives only when none was opened."""
    names = {key: str(evidence.get(key)) for key in ("repo", "remote", "branch")}
    status = re.search(r"\(HTTP (4\d\d)\)\.$", str(row.get("why")))
    return any(row.get("why") == stored_text(create_failed_error(
        (code, int(status[1]) if status else None), github=True, base=str(evidence.get("base_branch")), **names))
        for code in REFUSALS)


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
        elif row["decision"] != PUBLISH_INTENT_DECISION and _is_unattributed(row, evidence, branch):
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
                                     "may still open one, so no second one is requested. Nothing was sent. Only repeating "
                                     "exactly that request can confirm it, once the marker it sent shows which one it opened. "
                                     f"{_NEW_BRANCH}")
UNPROVEN = Stop("change_unconfirmed", "An earlier request for a pull request from this branch got no answer that names one. What "
                                      "GitHub shows does not prove which pull request it opened: exactly one may ever have "
                                      "come from this branch, and only that one may carry the unchanged marker of the request. "
                                      f"No second one is requested. Nothing was sent. {_NEW_BRANCH}")
UNATTRIBUTED = Stop("change_unconfirmed", "An earlier publication may have opened a pull request for this commit without "
                                          f"recording which one. No second one is requested. Nothing was sent. {_NEW_BRANCH}")


def _other_request(number: Optional[int]) -> Stop:
    return Stop("change_unconfirmed", f"Pull request #{number} of this branch, opened by an earlier publication with another "
                                      "commit, text or target, is not confirmed yet. Publish that one again with exactly its "
                                      "terms first. Nothing was sent. Or publish this commit from a branch with another name.")


def resume(history: History, terms: Terms) -> Stop | Creation | None:
    """Why nothing may be sent, or the creation to confirm instead (``CONFIRMED``: it has its receipt already; without a
    number: `linked_change` has to find it), or ``None`` when no earlier creation stands in the way."""
    if history.unclear:
        return UNCLEAR
    unsettled = [c for c in history.creations.values() if c.state == UNSETTLED]
    if any(c.change_id is None for c in unsettled):
        only = unsettled[0]
        return only if len(unsettled) == 1 and only.link is not None and only.request == terms.request else PENDING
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
    """The branch names in ``listed`` that Git has not accepted yet; ``None`` for a listing that is malformed, too long to be
    complete or to be checked, or that shows a number twice: which of the two rows is true is unknown."""
    if not isinstance(listed, list) or len(listed) > LIST_LIMIT or not all(map(_is_listed, listed)) \
            or len({pr["number"] for pr in listed}) != len(listed):
        return None
    names = {pr[key] for pr in listed for key in ("headRefName", "baseRefName")} - {branch, base}
    return sorted(names) if len(names) <= NAME_LIMIT else None


def listing_stop(listed: Optional[list[dict[str, Any]]], branch: str, base: Optional[str]) -> Optional[Stop]:
    """Why the open pull requests ``listed`` for ``branch`` (``None``: not all usable) do not prove that none leads from it to
    ``base``, or to any base (``None``): a push changes every one of them."""
    if listed is None:
        return Stop("change_check_failed", "The open pull requests of this branch could not all be read, so whether there is "
                                           "one already is unknown. No pull request was requested.", failed=True)
    found = next((pr["number"] for pr in listed if pr["state"] == "OPEN" and not pr["isCrossRepository"]
                  and pr["headRefName"] == branch and base in (None, pr["baseRefName"])), None)
    if found is None:
        return None
    if base is None:
        return Stop("change_conflict", f"Pull request #{found} is open from this branch, and a push would change it. No pull "
                                       "request was requested.")
    return Stop("change_conflict", f"Pull request #{found} is already open between these branches, and nothing recorded shows "
                                   "that this request opened it. It was not taken for it, and no second one was requested.")


def linked_change(listed: Optional[list[dict[str, Any]]], link: str, body: str, branch: str, base: str) -> Stop | int:
    """The number of the pull request that the request with ``link`` opened, given every one ``listed`` for ``branch`` in any
    state and to any base (``None``: not all usable). The marker alone proves nothing, since anybody can copy it: the pull
    request must also be the only one that ever came from the branch."""
    if listed is None or not all(isinstance(pr.get("body"), str) for pr in listed):
        return Stop("change_check_failed", "The pull requests of this branch could not all be read, so which one an earlier "
                                           "request opened is unknown. Nothing was sent.", failed=True)
    own = [pr for pr in listed if not pr["isCrossRepository"] and pr["headRefName"] == branch]
    marked = [pr for pr in listed if link in pr["body"].lower()]
    if not own and not marked:
        return PENDING
    if len(own) != 1 or marked != own or not carries_link(own[0]["body"], link, body):
        return UNPROVEN
    number, state, live_base = own[0]["number"], own[0]["state"], own[0]["baseRefName"]
    if (state, live_base) != ("OPEN", base):
        return Stop("readback_mismatch", f"Pull request #{number}, opened by an earlier request, does not match the verified "
                                         f"publish (base {live_base} vs {base}, state {state} vs OPEN). Nothing was sent.")
    return int(number)


def _is_listed(pr: Any) -> bool:
    if not isinstance(pr, dict) or not _is_number(pr.get("number")) or not isinstance(pr.get("isCrossRepository"), bool) \
            or pr.get("state") not in ("OPEN", "CLOSED", "MERGED"):
        return False
    try:
        return all(validate_branch_field(pr.get(key), key) == pr[key] for key in ("headRefName", "baseRefName"))
    except ValueError:
        return False


# --- the pull request ---------------------------------------------------------------------------------------------------

# Refusals that GitHub gives in these words, for the mutation as a whole. Anything around them leaves the outcome open.
_REFUSED_TERMS = tuple(
    (re.compile(rf"(?:pull request create failed: )?(?:GraphQL: )?{said} \(createPullRequest\)"), code)
    for said, code in ((r"Draft pull requests are not supported in this repository\.", "no_drafts"),
                       (r"(?:Title|Body) is too long \(maximum is \d+ characters\)", "too_long")))


def creation_cause(returncode: int, stdout: str, stderr: str) -> Cause:
    """`publish_rules.failed_cause` of ``gh pr create``, plus the refusals of the terms that only this route tells apart."""
    refused = next((code for said, code in _REFUSED_TERMS if said.fullmatch(stderr.strip())), None)
    if returncode == 1 and not stdout.strip() and refused is not None:
        return refused, None
    return failed_cause(returncode, f"{stderr}\n{stdout}".strip())


def names_address(printed: str) -> bool:
    return "://" in printed


def _named(url: str, host: Optional[str], repo: str) -> Optional[int]:
    found = _PR_URL_RE.fullmatch(url)
    if found is None or (found[1].lower(), found[2].lower()) != ((host or DEFAULT_GITHUB_HOST).lower(), repo.lower()):
        return None
    return int(found[3])


def created_number(printed: str, host: Optional[str], repo: str) -> Optional[int]:
    """The pull request ``gh pr create`` printed: ``None`` unless it names exactly one, on this host and repository."""
    urls = {line.strip() for line in printed.splitlines() if names_address(line)}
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
