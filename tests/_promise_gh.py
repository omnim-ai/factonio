"""A stateful stand-in for the external ``gh`` program, run as a real process from ``PATH`` by the promise tests.

State is one JSON file; heads and merges are real commits in the bare origin it names. `Forge` is the test's handle."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

STATE = "PROMISE_FORGE_STATE"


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
    head = pr["head_sha"] if pr["state"] == "MERGED" else _git(state["origin"], "rev-parse", f"refs/heads/{pr['head']}")
    base = _git(state["origin"], "rev-parse", f"refs/heads/{pr['base']}")
    threads = [{"id": f"th{i}", "isResolved": False, "isOutdated": False, "path": "app.py", "line": 1,
                "comments": _conn([{"author": {"login": "reviewer"}, "body": body, "url": "u"}])}
               for i, body in enumerate(pr["threads"])]
    return {"number": number, "url": f"https://github.com/{state['repo']}/pull/{number}", "title": pr["title"],
            "body": pr["body"], "state": pr["state"], "isDraft": pr["draft"], "headRefName": pr["head"], "headRefOid": head,
            "baseRefName": pr["base"], "baseRefOid": base, "baseRef": {"name": pr["base"], "target": {"oid": base}},
            "headRef": {"name": pr["head"], "target": {"oid": head}},
            "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "reviewDecision": pr["review"],
            "isCrossRepository": False, "headRepository": {"nameWithOwner": state["repo"], "name": name},
            "headRepositoryOwner": {"login": owner}, "author": {"login": "owner"},
            "mergedAt": "2026-12-30T00:00:00Z" if pr["state"] == "MERGED" else None,
            "mergeCommit": {"oid": pr["merged_sha"]} if pr["merged_sha"] else None, "closingIssuesReferences": _conn([]),
            "reviewThreads": _conn(threads), "reviews": _conn([]), "labels": _conn([]), "files": _conn([]),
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
    return [node(state, int(n)) for n, pr in state["prs"].items()
            if head in (None, pr["head"]) and wanted in ("all", pr["state"].lower())]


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
    return ""


def _pr_view(state: dict[str, Any], argv: list[str], opt: dict[str, str], fields: dict[str, str]) -> str:
    number = argv[2].rsplit("/", 1)[-1]
    if number not in state["prs"]:
        raise _Failed("no pull requests found")
    return json.dumps(node(state, int(number)))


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
    ("api", "graphql"): _graphql, ("pr", "create"): _pr_create, ("pr", "merge"): _pr_merge, ("pr", "close"): _pr_close,
    ("pr", "view"): _pr_view,
    ("pr", "list"): lambda state, argv, opt, fields: json.dumps(_listed(state, opt)),
    ("repo", "view"): lambda state, argv, opt, fields: json.dumps({
        "nameWithOwner": state["repo"], "defaultBranchRef": {"name": "main"}, "url": f"https://github.com/{state['repo']}"}),
}


def main(argv: list[str]) -> int:
    path = Path(os.environ[STATE])
    state = json.loads(path.read_text(encoding="utf-8"))
    state["calls"].append(argv)
    opt = {a: argv[i + 1] for i, a in enumerate(argv[:-1]) if a.startswith("-")}
    fields = dict(argv[i + 1].split("=", 1) for i, a in enumerate(argv[:-1]) if a in ("-f", "-F") and "=" in argv[i + 1])
    command = COMMANDS.get(tuple(argv[:2])) or (_rest if argv[0] == "api" else None)
    asked = _asked_for(argv, opt, fields)
    try:
        if state["down"]:
            raise _Failed("could not reach the forge")
        if asked not in (None, state["repo"]):
            raise _Failed(f"Could not resolve to a Repository with the name '{asked}'.")
        if command is None:
            state["unexpected"].append(argv)
            raise _Failed(f"unexpected gh call: {argv}")
        print(command(state, argv, opt, fields))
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
        self.save({"repo": repo, "origin": str(origin), "prs": {}, "calls": [], "unexpected": [], "answered": [], "down": False, "lose_reply": False,
                   "ignore_merge": False, "ignore_create": False})

    def load(self) -> dict[str, Any]:
        return dict(json.loads(self.path.read_text(encoding="utf-8")))

    def save(self, state: dict[str, Any]) -> None:
        self.path.write_text(json.dumps(state), encoding="utf-8")

    def set(self, **fields: Any) -> None:
        self.save({**self.load(), **fields})

    def pr(self, number: int, **fields: Any) -> dict[str, Any]:
        """Pull request ``number`` after changing ``fields`` of it, as someone on the forge would."""
        state = self.load()
        state["prs"][str(number)].update(fields)
        self.save(state)
        return dict(state["prs"][str(number)])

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
