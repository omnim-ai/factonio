"""A stateful stand-in for the external ``gh`` program, run as a real process from ``PATH`` by the promise tests.

State is one JSON file; heads and merges are real commits in the bare origin it names. `Forge` is the test's handle."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import signal
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

STATE = "PROMISE_FORGE_STATE"
VICTIM = "PROMISE_VICTIM"  # the process that `Forge.dies` ends, as a crash or a power cut would
# What the server does with a push: it counts it, and may end the sender before or after the branch moves.
HOOKS = {hook: f"""#!/bin/sh
cat >> "$GIT_DIR/{log}"
[ -e "$GIT_DIR/die-{when}" ] && rm "$GIT_DIR/die-{when}" && kill -9 "${VICTIM}" && exit 1
exit 0
""" for hook, log, when in (("pre-receive", "sent", "before"), ("post-receive", "moved", "after"))}


def _git(origin: str, *args: str, check: bool = True, **env: str) -> str:
    who = {f"GIT_{r}_{f}": v for r in ("AUTHOR", "COMMITTER") for f, v in (("NAME", "Forge"), ("EMAIL", "f@example.com"))}
    return subprocess.run(["git", "--git-dir", origin, *args], capture_output=True, text=True, check=check,
                          env={**os.environ, **who, **env}).stdout.strip()


def commit_on(git_dir: str, branch: str, path: str, text: str) -> str:
    """One more commit on ``branch`` that sets ``path`` to ``text``, made without any checkout; its id."""
    def fed(*args: str, given: str) -> str:
        return subprocess.run(["git", "--git-dir", git_dir, *args], input=given, capture_output=True, text=True,
                              check=True).stdout.strip()
    parent = _git(git_dir, "rev-parse", f"refs/heads/{branch}")
    blob = fed("hash-object", "-w", "--stdin", given=text)
    kept = [row for row in _git(git_dir, "ls-tree", parent).splitlines() if row.split("\t")[1] != path]
    tree = fed("mktree", given="\n".join([*kept, f"100644 blob {blob}\t{path}"]) + "\n")
    made = _git(git_dir, "commit-tree", tree, "-p", parent, "-m", "one more thing")
    _git(git_dir, "update-ref", f"refs/heads/{branch}", made, parent)
    return made


def _conn(nodes: list[Any]) -> dict[str, Any]:
    return {"totalCount": len(nodes), "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}


def _checks(pr: dict[str, Any]) -> dict[str, Any]:
    nodes = [{"__typename": "CheckRun", "name": n, "status": "COMPLETED" if c else "IN_PROGRESS", "conclusion": c}
             for n, c in pr["checks"].items()]
    bad = [c for c in pr["checks"].values() if c not in (None, "SUCCESS")]
    state = "FAILURE" if bad else "PENDING" if None in pr["checks"].values() else "SUCCESS"
    return {"state": state, "contexts": _conn(nodes)}


def node(state: dict[str, Any], number: int) -> dict[str, Any]:
    """Pull request ``number`` as the forge describes it now, its head read live from the bare origin."""
    pr = state["prs"][str(number)]
    owner, name = state["repo"].split("/")
    elsewhere = pr["state"] != "OPEN" or pr.get("fork")  # its branch is gone, or was never in this repository
    head = pr["head_sha"] if elsewhere and pr["head_sha"] else _git(state["origin"], "rev-parse", f"refs/heads/{pr['head']}")
    base = _git(state["origin"], "rev-parse", f"refs/heads/{pr['base']}")
    threads = [{"id": f"th{i}", "isResolved": False, "isOutdated": False, "path": "app.py", "line": 1,
                "comments": _conn([{"author": {"login": "reviewer"}, "body": body, "url": "u"}])}
               for i, body in enumerate(pr["threads"])]
    return {"number": number, "url": f"https://github.com/{state['repo']}/pull/{number}", "title": pr["title"],
            "body": pr["body"], "state": pr["state"], "isDraft": pr["draft"], "headRefName": pr["head"], "headRefOid": head,
            "baseRefName": pr["base"], "baseRefOid": base, "baseRef": {"name": pr["base"], "target": {"oid": base}},
            "headRef": {"name": pr["head"], "target": {"oid": head}},
            "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "reviewDecision": pr["review"],
            "isCrossRepository": bool(pr.get("fork")),
            "headRepository": {"nameWithOwner": f"{pr['fork']}/{name}" if pr.get("fork") else state["repo"], "name": name},
            "headRepositoryOwner": {"login": pr.get("fork") or owner}, "author": {"login": "owner"},
            "mergedAt": "2026-12-30T00:00:00Z" if pr["state"] == "MERGED" else None,
            "mergeCommit": {"oid": pr["merged_sha"]} if pr["merged_sha"] else None, "closingIssuesReferences": _conn([]),
            "reviewThreads": _conn(threads), "reviews": _conn([]), "labels": _conn([]), "files": _conn([]),
            "statusCheckRollup": _checks(pr)["contexts"]["nodes"],
            "commits": {"totalCount": 1, "nodes": [{"commit": {"oid": head, "statusCheckRollup": _checks(pr)}}]}}


def _merge(state: dict[str, Any], number: int) -> None:
    pr, origin = state["prs"][str(number)], state["origin"]
    base, head = (_git(origin, "rev-parse", f"refs/heads/{b}") for b in (pr["base"], pr["head"]))
    tree = _git(origin, "merge-tree", "--write-tree", base, head).splitlines()[0]
    merged = _git(origin, "commit-tree", tree, "-p", base, "-m", f"{pr['title']} (#{number})")
    _git(origin, "update-ref", f"refs/heads/{pr['base']}", merged, base)
    pr.update(state="MERGED", merged_sha=merged, head_sha=head)


def _create(state: dict[str, Any], argv: list[str], opt: dict[str, str]) -> str:
    number = str(max([40, *map(int, state["prs"])]) + 1)
    body = Path(opt["--body-file"]).read_text(encoding="utf-8") if "--body-file" in opt else opt.get("--body", "")
    state["prs"][number] = {
        "head": opt["--head"].split(":")[-1], "base": opt["--base"], "title": opt["--title"], "body": body,
        "draft": "--draft" in argv, "state": "OPEN", "checks": {"ci": "SUCCESS"}, "review": "APPROVED", "threads": [],
        "merged_sha": None, "head_sha": None}
    return number


def _listed(state: dict[str, Any], opt: dict[str, str]) -> list[dict[str, Any]]:
    head, wanted = opt.get("--head"), opt.get("--state", "open")
    return [node(state, int(n)) for n, pr in state["prs"].items() if int(n) not in state["hidden"]
            and head in (None, pr["head"]) and wanted in ("all", pr["state"].lower())]


def _asked_for(argv: list[str], opt: dict[str, str], fields: dict[str, str]) -> str | None:
    """The repository this call names, or ``None`` when it leaves that to the checkout."""
    if "owner" in fields and ("name" in fields or "repo" in fields):
        return f"{fields['owner']}/{fields.get('name') or fields['repo']}"
    named = argv[2] if argv[:2] == ["repo", "view"] and len(argv) > 2 and "/" in argv[2] else None
    return opt.get("--repo") or opt.get("-R") or named


class _Failed(Exception):
    """What `gh` says when it fails."""


def _graphql(state: dict[str, Any], argv: list[str], opt: dict[str, str], fields: dict[str, str]) -> str:
    repo: dict[str, Any] = {"defaultBranchRef": {"name": "main"}, "nameWithOwner": state["repo"],
                            "pullRequests": _conn([node(state, int(n)) for n in state["prs"]])}
    if (number := fields.get("number")) is not None:
        repo["pullRequest"] = node(state, int(number)) if number in state["prs"] else None
    return json.dumps({"data": {"repository": repo}})


def _pr_create(state: dict[str, Any], argv: list[str], opt: dict[str, str], fields: dict[str, str]) -> str:
    head, base = opt["--head"].split(":")[-1], opt["--base"]
    for number, pr in state["prs"].items():
        if (pr["head"], pr["base"], pr["state"], pr.get("fork")) == (head, base, "OPEN", None):
            raise _Failed(f'a pull request for branch "{head}" into branch "{base}" already exists:\n'
                          f"https://github.com/{state['repo']}/pull/{number}")
    if not _git(state["origin"], "rev-parse", "--verify", "--quiet", f"refs/heads/{head}", check=False):
        raise _Failed("pull request create failed: GraphQL: Head sha can't be blank, Head ref must be a branch (createPullRequest)")
    kept = json.loads(json.dumps(state["prs"]))
    number = _create(state, argv, opt)
    if state["ignore_create"]:
        state["prs"] = kept
    if state["lose_reply"]:
        raise _Failed("connection reset")
    return f"https://github.com/{state['repo']}/pull/{number}"


def _pr_merge(state: dict[str, Any], argv: list[str], opt: dict[str, str], fields: dict[str, str]) -> str:
    if opt.get("--match-head-commit") not in (None, node(state, int(argv[2]))["headRefOid"]):
        raise _Failed("head commit does not match")
    if not state["ignore_merge"]:
        _merge(state, int(argv[2]))
    if state["lose_reply"]:
        raise _Failed("connection reset")
    return ""


def _pr_view(state: dict[str, Any], argv: list[str], opt: dict[str, str], fields: dict[str, str]) -> str:
    number = argv[2].rsplit("/", 1)[-1]
    if number not in state["prs"] or int(number) in state["hidden"]:
        raise _Failed("no pull requests found")
    return json.dumps(node(state, int(number)))


def _pr_edit(state: dict[str, Any], argv: list[str], opt: dict[str, str], fields: dict[str, str]) -> str:
    """Only what Factonio changes: the branch a pull request is made for."""
    if opt.keys() - {"--repo", "--base"} or not _git(state["origin"], "rev-parse", "--verify", "--quiet", f"refs/heads/{opt['--base']}", check=False):
        raise _Failed("pull request edit failed")
    state["prs"][argv[2]]["base"] = opt["--base"]
    return ""


def _pr_close(state: dict[str, Any], argv: list[str], opt: dict[str, str], fields: dict[str, str]) -> str:
    state["prs"][argv[2]]["state"] = "CLOSED"
    return ""


def _rest(state: dict[str, Any], argv: list[str], opt: dict[str, str], fields: dict[str, str]) -> str:
    """The two REST reads about ``main``, a branch with no protection and no rules."""
    if argv[1] == f"repos/{state['repo']}/rules/branches/main":
        return "[]"
    if argv[1] == f"repos/{state['repo']}/branches/main/protection/required_status_checks":
        raise _Failed("gh: Branch not protected (HTTP 404)")
    state["unexpected"].append(argv)
    raise _Failed(f"unexpected gh call: {argv}")


COMMANDS: dict[tuple[str, ...], Any] = {
    ("api", "graphql"): _graphql, ("pr", "create"): _pr_create, ("pr", "merge"): _pr_merge, ("pr", "close"): _pr_close, ("pr", "edit"): _pr_edit,
    ("pr", "view"): _pr_view,
    ("pr", "list"): lambda state, argv, opt, fields: json.dumps(_listed(state, opt)),
    ("repo", "view"): lambda state, argv, opt, fields: json.dumps({
        "nameWithOwner": state["repo"], "defaultBranchRef": {"name": "main"}, "isPrivate": True,
        "url": f"https://github.com/{state['repo']}"}),
}


@contextlib.contextmanager
def _turn(path: Path) -> Iterator[None]:
    """One reader or writer at a time. A `gh` whose caller died may still be writing when the test looks."""
    with open(path.with_suffix(".lock"), "w") as turn:
        fcntl.flock(turn, fcntl.LOCK_EX)
        yield


def main(argv: list[str]) -> int:
    path = Path(os.environ[STATE])
    with _turn(path):
        return _answer(path, argv)


def _ledger_held(ledger: str) -> bool:
    """Whether someone keeps the ledger from being written for as long as this call lasts."""
    if not os.path.exists(ledger):
        return False
    with contextlib.closing(sqlite3.connect(f"file:{ledger}?mode=rw", uri=True, timeout=3)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
            db.rollback()
        except sqlite3.OperationalError as exc:
            return "locked" in str(exc)
        except sqlite3.DatabaseError:
            return False
    return False


# What `gh` 2.97 can be asked for with ``--json``. It refuses the whole call for any other name.
PR_FIELDS = frozenset("""assignees author autoMergeRequest baseRefName baseRefOid body changedFiles closed closedAt closingIssuesReferences comments
    commits createdAt deletions additions files fullDatabaseId headRefName headRefOid headRepository headRepositoryOwner id isCrossRepository
    isDraft labels latestReviews maintainerCanModify mergeCommit mergeStateStatus mergeable mergedAt mergedBy milestone number
    potentialMergeCommit projectCards projectItems reactionGroups reviewDecision reviewRequests reviews state statusCheckRollup title
    updatedAt url""".split())
REPO_FIELDS = frozenset("defaultBranchRef description id isArchived isFork isPrivate name nameWithOwner owner parent url visibility".split())


def _requested(state: dict[str, Any], argv: list[str], opt: dict[str, str], answer: str) -> str:
    """The answer with the fields that were asked for and no others."""
    if "--json" not in opt:
        return answer
    names, known = opt["--json"].split(","), REPO_FIELDS if argv[0] == "repo" else PR_FIELDS
    for name in names:
        if name not in known:
            raise _Failed(f'Unknown JSON field: "{name}"')
    full = json.loads(answer)
    for item in full if isinstance(full, list) else [full]:
        if missing := set(names) - item.keys():
            state["unexpected"].append([*argv, f"not imitated: {sorted(missing)}"])
    return json.dumps([{n: i.get(n) for n in names} for i in full] if isinstance(full, list) else {n: full.get(n) for n in names})


def _answer(path: Path, argv: list[str]) -> int:
    state = json.loads(path.read_text(encoding="utf-8"))
    if _ledger_held(state["ledger"]):
        state["held"].append(argv[:3])
    creates = argv[:2] == ["pr", "create"]
    verb, when = state["die"] or ("", "")
    dies = when if argv[:2] == ["pr", verb] else ""
    state["calls"].append(argv)
    opt = {a: argv[i + 1] for i, a in enumerate(argv[:-1]) if a.startswith("-")}
    fields = dict(argv[i + 1].split("=", 1) for i, a in enumerate(argv[:-1]) if a in ("-f", "-F") and "=" in argv[i + 1])
    command = COMMANDS.get(tuple(argv[:2])) or (_rest if argv[0] == "api" else None)
    asked = _asked_for(argv, opt, fields)
    try:
        if state["down"] or state["blind"] and not creates:
            raise _Failed("could not reach the forge")
        if dies == "before":
            state["die"] = None
            os.kill(int(os.environ[VICTIM]), signal.SIGKILL)
            return 1
        if asked not in (None, state["repo"]):
            raise _Failed(f"Could not resolve to a Repository with the name '{asked}'.")
        if command is None:
            state["unexpected"].append(argv)
            raise _Failed(f"unexpected gh call: {argv}")
        answer = _requested(state, argv, opt, command(state, argv, opt, fields))
        if dies == "after":
            state["die"] = None
            os.kill(int(os.environ[VICTIM]), signal.SIGKILL)
        print(answer)
        state["answered"].append(len(state["calls"]) - 1)
    except _Failed as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        path.write_text(json.dumps(state), encoding="utf-8")
    return 0


class Forge:
    """The hosted side of a promise test: its pull requests, their checks and reviews, and what `gh` was asked to do."""

    def __init__(self, home: Path, repo: str, origin: Path) -> None:
        self.path, self.repo, self.origin = home / "forge.json", repo, origin
        self.bin = home / "bin"
        self.bin.mkdir()
        shim = self.bin / "gh"
        shim.write_text(f"#!{sys.executable} -B\nimport runpy\nrunpy.run_path({__file__!r}, run_name='__main__')\n",
                        encoding="utf-8")
        shim.chmod(0o755)
        self.path.write_text(json.dumps({
            "repo": repo, "origin": str(origin), "prs": {}, "calls": [], "unexpected": [], "answered": [], "down": False, "lose_reply": False,
            "ignore_merge": False, "ignore_create": False, "blind": False, "die": None, "hidden": [], "held": [], "ledger": ""}), encoding="utf-8")
        for name, text in HOOKS.items():
            hook = origin / "hooks" / name
            hook.parent.mkdir(exist_ok=True)
            hook.write_text(text, encoding="utf-8")
            hook.chmod(0o755)

    @contextlib.contextmanager
    def changing(self) -> Iterator[dict[str, Any]]:
        """What the forge has now, kept as it is left."""
        with _turn(self.path):
            state = dict(json.loads(self.path.read_text(encoding="utf-8")))
            yield state
            self.path.write_text(json.dumps(state), encoding="utf-8")

    def load(self) -> dict[str, Any]:
        with _turn(self.path):
            return dict(json.loads(self.path.read_text(encoding="utf-8")))

    def set(self, **fields: Any) -> None:
        with self.changing() as state:
            state.update(fields)

    def pr(self, number: int, **fields: Any) -> dict[str, Any]:
        """Pull request ``number`` after changing ``fields`` of it, as someone on the forge would."""
        with self.changing() as state:
            state["prs"][str(number)].update(fields)
            return dict(state["prs"][str(number)])

    def dies(self, step: str, when: str) -> None:
        """The next ``push``, ``create`` or ``merge`` ends its sender ``before`` or ``after`` it took effect (`World.owner_dies`)."""
        if step == "push":
            (self.origin / f"die-{when}").touch()
        else:
            self.set(die=[step, when])

    def pushes(self, branch: str, *, sent: bool = False) -> int:
        """How often a push moved ``branch``, or with ``sent`` how often one arrived at all."""
        log = self.origin / ("sent" if sent else "moved")
        return sum(line.endswith(f" refs/heads/{branch}") for line in log.read_text().splitlines()) if log.exists() else 0

    def merged_by_hand(self, number: int) -> None:
        """Somebody pressed Merge on GitHub."""
        with self.changing() as state:
            _merge(state, number)

    def opened(self) -> list[int]:
        """Every pull request there ever was, whatever became of it."""
        return sorted(int(n) for n in self.load()["prs"])

    def did(self, *verb: str) -> int:
        """How many times `gh` was called with this verb, such as ``pr``, ``merge``."""
        return sum(call[:len(verb)] == list(verb) for call in self.load()["calls"])

    def commit(self, branch: str, path: str, text: str) -> str:
        """Someone else adds a commit that sets ``path`` to ``text`` to ``branch`` on the forge; its id."""
        return commit_on(str(self.origin), branch, path, text)

    def looked_after(self, number: int, *verb: str) -> bool:
        """Whether the forge showed pull request ``number`` after the last call with this verb."""
        state = self.load()
        last = max(i for i, call in enumerate(state["calls"]) if call[:len(verb)] == list(verb))
        reads = [call for i, call in enumerate(state["calls"]) if i > last and i in state["answered"]
                 and call[:2] in (["pr", "view"], ["api", "graphql"])]
        return any({str(number), f"number={number}"} & set(call) for call in reads)

    def branch(self, name: str) -> str:
        """The commit the forge has for branch ``name``, or an empty string."""
        return _git(str(self.origin), "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", check=False)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
