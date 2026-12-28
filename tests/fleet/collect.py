"""Consume advisory requests from a trusted checkout. Never check out a pull request."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import request_eval

REPO = "omnim-ai/factonio"


def api(path):
    return subprocess.check_output(["gh", "api", f"repos/{REPO}/actions/{path}"], timeout=45)


def pr_base(run):
    match run.get("pull_requests"):
        case [{"head": {"sha": head}, "base": {"sha": str(base)}}] if head == run["head_sha"]:
            if re.fullmatch("[0-9a-f]{40}", base):
                return base
    return None


def eligible(lane, run):
    if (run["head_repository"] or {}).get("full_name") != REPO or not re.fullmatch("[0-9a-f]{40}", run["head_sha"]):
        return False
    path, sep, ref = run["path"].partition("@")
    if sep and not ref:
        return False
    if lane == "smoke":
        return run["event"] == "pull_request" and path == ".github/workflows/ci.yml" and pr_base(run) is not None
    return (
        lane == "full"
        and run["event"] == "workflow_dispatch"
        and run["head_branch"] == "main"
        and path in {".github/workflows/release.yml", ".github/workflows/ci.yml"}
    )


def project_context(head, base):
    with tempfile.TemporaryDirectory() as repo:
        request_eval.git(repo, "init", "--quiet", "--bare", "--template=")
        revisions = [head, base] if base else [head]
        request_eval.git(
            repo,
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-recurse-submodules",
            "--depth=64" if base else "--depth=1",
            "https://github.com/omnim-ai/factonio.git",
            *revisions,
        )
        if base:
            # Independently recheck selection; a missing merge base fails the request.
            paths = request_eval.git(
                repo,
                "diff",
                "--name-only",
                "--no-renames",
                "-z",
                "--merge-base",
                base,
                head,
                "--",
            )
            selected = [p for p in os.fsdecode(paths).split("\0") if request_eval.relevant(p)]
            if not selected:
                return None
            return request_eval.snapshot(repo, head, base, selected)
        return request_eval.snapshot(repo, head, None)


def consume(state, lane, item):
    source = item["workflow_run"]
    sha = source["head_sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha) or source["head_repository_id"] != source["repository_id"]:
        return
    target = state / f"{lane}-{sha}.json"
    if target.exists():
        return
    run = json.loads(api(f"runs/{int(source['id'])}"))
    if run["id"] != source["id"] or run["head_sha"] != sha or not eligible(lane, run):
        return
    project = project_context(sha, pr_base(run) if lane == "smoke" else None)
    if project is None:
        return
    from live import run as evaluate, validate_project

    validate_project(project)
    # Reserve once before spending. A crash leaves explicit incomplete evidence, not a retry loop.
    provenance = dict(sha=sha, run=run["id"], artifact=item["id"], lane=lane, complete=False)
    try:
        with target.open("x", encoding="utf-8") as out:
            json.dump(provenance, out)
    except FileExistsError:
        return
    report = {**provenance, **evaluate(lane, project)}
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=2), encoding="utf-8")
    tmp.replace(target)
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}), flush=True)


def requests(lane):
    name = "fleet-" + lane
    page = 1
    while True:
        data = json.loads(api(f"artifacts?name={name}&per_page=100&page={page}"))
        for item in data["artifacts"]:
            if item["name"] == name and not item["expired"]:
                yield item
        if page * 100 >= data["total_count"]:
            return
        page += 1


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", type=Path, required=True)
    p.add_argument("--sha", help="Only evaluate this exact head")
    a = p.parse_args()
    os.umask(0o077)
    a.state.mkdir(parents=True, exist_ok=True)
    errors = False
    for lane in ("full", "smoke"):
        for item in requests(lane):
            if a.sha and item["workflow_run"]["head_sha"] != a.sha:
                continue
            try:
                consume(a.state, lane, item)
            except Exception as exc:
                print("inconclusive", lane, item["id"], type(exc).__name__, flush=True)
                errors = True
    return int(errors)


if __name__ == "__main__":
    raise SystemExit(main())
