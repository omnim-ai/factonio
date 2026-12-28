"""Select public, bounded context for advisory runs. No model access in Actions."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PREFIXES = (
    "skills/",
    "tools/",
    "src/factonio/entrypoints/",
    "src/factonio/orchestrator/",
    "src/factonio/evals/",
    "src/factonio/config/config/workers",
)


def relevant(path):
    # Never include expected answers from the evaluation corpus in a model prompt.
    if path.startswith("tests/fleet/"):
        return path == "tests/fleet/context.json"
    return (
        path.startswith(PREFIXES)
        or "prompt" in path.lower()
        or Path(path).name in {"plugin.yaml", "AGENTS.md", "CLAUDE.md", "SOUL.md", "__init__.py"}
    )


def select(paths, full):
    if full:
        return "full"
    return "smoke" if any(map(relevant, paths)) else ""


def git(git_dir, *args):
    # No host Git configuration, credential helpers, .netrc, or inherited checkout.
    env = dict(
        PATH=os.defpath,
        HOME=str(git_dir),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
    )
    return subprocess.check_output(
        ["git", "--no-optional-locks", *args],
        cwd=git_dir,
        env=env,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )


def snapshot(git_dir, head, base, paths=()):
    # Only public Git blobs. Never follow links on the runner. Include changed instructions
    # rather than silently testing the first page of a long skill every time.
    project = git(git_dir, "cat-file", "blob", head + ":AGENTS.md").decode()[:1600]
    if git(git_dir, "ls-tree", head, "--", "CLAUDE.md"):
        claude = git(git_dir, "cat-file", "blob", head + ":CLAUDE.md").decode().strip()
        if claude != "@AGENTS.md":
            project += "\n" + claude[:800]
    if base:
        if not paths:
            raise ValueError("missing smoke paths")
        # Even literal pathspecs match descendants if a file became a directory.
        tree = git(git_dir, "ls-tree", "-rz", "--full-tree", head)
        blobs = set()
        for entry in tree.split(b"\0"):
            if not entry:
                continue
            metadata, raw_path = entry.split(b"\t", 1)
            if metadata.split()[1] == b"blob":
                blobs.add(os.fsdecode(raw_path))
        paths = [path for path in paths if path in blobs]
        if not paths:
            return project  # An empty pathspec would diff the whole tree.
        diff = git(
            git_dir,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "-U0",
            "--merge-base",
            base,
            head,
            "--no-renames",
            "--",
            *(":(literal)" + path for path in paths),
        )
        additions = [
            line[1:]
            for line in diff.decode(errors="replace").splitlines()
            if line.startswith("+") and not line.startswith("+++")
        ]
        return project + "\n" + "\n".join(additions)[:1200]
    return project + "\n" + git(git_dir, "cat-file", "blob", head + ":skills/orchestrator/SKILL.md").decode()[:1200]


def main():
    sys.path.append(str(ROOT / "tools"))
    from pr_changed_files import pr_changed_files

    full = os.environ["FULL_SUITE"] == "true"
    base, head = os.environ.get("BASE", ""), os.environ["REVISION"]
    paths = [] if full else pr_changed_files(ROOT, base, head)
    lane = select(paths, full)
    if lane:
        Path(os.environ["RUNNER_TEMP"], "fleet.txt").write_text("requested\n", encoding="utf-8")
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            print("lane=" + lane, file=out)
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            print(
                f"Fleet {lane} requested for `{head}`. Advisory only. The trusted host records the result separately. A request is not a pass.",
                file=out,
            )


if __name__ == "__main__":
    main()
