"""Check the exact objects about to leave. Never amend, or trust a stale remote-tracking ref."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable

from ..foundation.git_cli import clean_git_env, run_gh, run_git, run_git_lookup
from ..foundation.validators import is_full_sha
from ..summaries.outside import forge_operands, outgoing, require_public


def run_gh_default(args: list[str], *, cwd: Path | None = None, timeout: int = 30,
                   host: str | None = None) -> subprocess.CompletedProcess[str]:
    forge_operands(args, host)
    return run_gh(args, cwd=cwd, timeout=timeout, host=host)


def run_git_default(args: list[str], *, cwd: Path, input_text: str | None = None,
                    timeout: int = 30) -> subprocess.CompletedProcess[str]:
    """Run against this checkout only; remote lookups have no interactive transport."""
    if args[:1] in (["ls-remote"], ["fetch"]) and "--" in args:
        remote, *refs = args[args.index("--") + 1:]
        require_public(refs=refs)
        remote_address(cwd, remote, push=False)
    if args[:1] == ["ls-remote"]:
        return run_git_lookup(args, cwd=cwd, timeout=timeout, env=clean_git_env())
    return run_git(args, cwd=cwd, input_text=input_text, timeout=timeout, env=clean_git_env())


def remote_address(cwd: Path, remote: str, *, push: bool) -> str:
    args = ["remote", "get-url", *(["--push"] if push else []), "--all", "--", remote]
    proc = run_git(args, cwd=cwd, env=clean_git_env())
    if proc.returncode == 2:
        address = remote
    elif proc.returncode or len(proc.stdout.splitlines()) != 1:
        raise ValueError("Check the remote. Git must name exactly one destination.")
    else:
        address = proc.stdout.splitlines()[0]
    # Git gives an address only to the server it names. A user name or a folder in it is no reason to stop.
    return address


def push_problem(cwd: Path, destination: str, head: str, branch: str) -> str | None:
    try:
        require_public(branch=branch, commit=head)
        address = remote_address(cwd, destination, push=True)
        if problem := _inspect(cwd, head, address=address):
            return f"Push stopped. {problem} Remove it and repeat verification before publishing."
        return None
    except (OSError, ValueError, subprocess.SubprocessError):
        return "Push stopped. Check the destination, branch and commit history before trying again."


def build_problem(workspace: str | None, head: str, base: str) -> str | None:
    """An early word to the worker, before anyone reviews the Build. Nothing leaves here and every push checks again, so a
    removed workspace, a shallow clone or an unknown base stops nobody."""
    try:
        problem = _inspect(Path(workspace), head, base=base) if workspace else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return f"{problem} Rewrite the message before handing over the Build." if problem else None


def _location(original: str, shown: str) -> str:
    """Quote only safe preceding words. A barrier can hide the entire message."""
    import re
    from ..foundation.private_text import WITHHELD_BARRIER, for_record

    if shown == WITHHELD_BARRIER:
        lines = original.splitlines(keepends=True)
        for number, (line, safe) in enumerate(zip(lines, outgoing(lines), strict=True), 1):
            if line != safe:
                words = line.split()
                for index, (word, visible) in enumerate(zip(words, outgoing(words), strict=True), 1):
                    if word != visible:
                        return f"line {number}, word {index}"
                return f"line {number}"
        return "across multiple lines"
    at = next((i for i, (a, b) in enumerate(zip(original, shown, strict=False)) if a != b), min(len(original), len(shown)))
    line_no, column = shown.count("\n", 0, at) + 1, at - shown.rfind("\n", 0, at)
    before = re.sub(r"[a-fA-F0-9]{40,}", "…", shown[:at]).split("\n")[-1].strip()[-72:]
    where = f" after ‘{before}’" if before and for_record(original) == original else ""
    return f"line {line_no}, character {column}{where}"


def _known(read: Callable[..., bytes], cwd: Path, env: dict[str, str], address: str | None, base: str | None) -> list[str]:
    """The commits that are not about to leave, each as `^commit`."""
    if base is not None:
        # The local base can be behind or missing. What a remote has is not this worker's either.
        known = read("for-each-ref", "--format=^%(objectname)", "refs/heads/" + base, "refs/remotes").decode().split()
        if not known:
            raise ValueError("Unknown base")
        return known
    if not address:
        raise ValueError("Missing push destination")
    advertised = run_git_lookup(["ls-remote", "--heads", "--", address], cwd=cwd, timeout=30, env=env)
    if advertised.returncode:
        raise OSError("Cannot confirm published commits")
    tips = {line.partition("\t")[0] for line in advertised.stdout.splitlines()}
    rows = read("cat-file", "--batch-check", data="".join(t + "\n" for t in tips if is_full_sha(t)))
    return ["^" + row.split()[0] for row in rows.decode().splitlines() if row.split()[1] == "commit"]


def _inspect(cwd: Path, head: str, *, address: str | None = None, base: str | None = None) -> str | None:
    env = dict(clean_git_env(), GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")

    def read(*args: str, data: str = "") -> bytes:
        proc = run_git(list(args), cwd=cwd, env=env, input_text=data.encode(), text=False)
        if proc.returncode:
            raise OSError("Incomplete commit history")
        return bytes(proc.stdout)

    # Before review a shallow clone says nothing. At a push Git lists every commit that is here, and no other can leave.
    if not is_full_sha(head) or (base is not None and read("rev-parse", "--is-shallow-repository").strip() != b"false"):
        raise ValueError("Full history required")

    ids = read("rev-list", "--stdin", data="\n".join([head, *_known(read, cwd, env, address, base)]) + "\n").decode().splitlines()
    for i in range(0, len(ids), 128):
        batch = ids[i:i + 128]
        objects = read("cat-file", "--batch", data="\n".join(batch) + "\n")
        messages = _messages(batch, objects)
        for sha, original, shown in zip(batch, messages, outgoing(messages), strict=True):
            if original != shown:
                return f"Commit {sha[:12]} has private text in its message at {_location(original, shown)}."
    return None


def _messages(batch: list[str], objects: bytes) -> list[str]:
    at, messages = 0, []
    for sha in batch:
        end = objects.index(b"\n", at)
        oid, kind, size = objects[at:end].decode().split()
        at = end + 1 + int(size)
        _, separator, message = objects[end + 1:at].partition(b"\n\n")
        if oid != sha or kind != "commit" or not separator or objects[at:at + 1] != b"\n":
            raise ValueError("Cannot confirm commit bytes")
        messages.append(message.decode("utf-8"))
        at += 1
    return messages
