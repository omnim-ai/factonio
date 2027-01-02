#!/usr/bin/env python3
"""Opt-in paired benchmark of the focused global Inbox and Workstreams reads at a base and a head revision.

``steady`` seeds one synthetic Hermes home per size (`bench_scope_seed.py`), never reads it, and measures disposable
copies of it with the code of each revision (`git archive`), in fresh processes, alternating which revision goes first:

- ``inbox`` / ``workstreams``: each request alone, first in its process; ``pair``: both launched together;
- ``scope``: `load_scope` without the HTTP route;
- ``work``: `load_scope` with counting wrappers, so its timings are never deadline evidence.

Each case runs cold (new process, empty caches), warm (same process again) and restarted (new process, that copy's
persisted cache). Requests are timed from dispatch through the Dashboard route to the parsed body, in process (no
socket). A separate control per revision reads every page, membership and representative details. A request passes when
it is a complete HTTP 200 whose body equals its revision's control; revisions are compared control to control.

A completed report is not a pass, and no deadline is enforced here: a miss is a recorded negative margin. Nothing is
retried or dropped. Exit 1 means the setup failed; the report then says why.

Usage: ``python3 -B tools/bench_scope.py steady [--base SHA] --head SHA --sizes 32,322 --seed 322 --samples 3 --out F``
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest.mock import patch
from urllib.parse import quote

import bench_discovery
import bench_scope_seed as workload
from bench_discovery import SetupError, export_revision, positive, resolve_sha, spread

API = "/api/plugins/factonio"
FOCUS = workload.FOCUS
PATHS = {"inbox": f"/v2/inbox?scope=global&focus_session={FOCUS}",
         "workstreams": f"/v2/workstreams?scope=global&focus_session={FOCUS}"}
CASES = {"inbox": ("inbox",), "workstreams": ("workstreams",), "pair": ("inbox", "workstreams"),
         "scope": ("scope",), "work": ("work",)}
DEADLINE_S = 30.0
CHILD_TIMEOUT_S = 900.0  # a hung child only; a request over the deadline still runs to its end


# --- child: one process of one revision ------------------------------------------------------------------------------


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def locations(code: Path, home: Path) -> dict[str, str]:
    """Where this process's code and stores are; `SetupError` unless all are inside ``code`` and ``home``."""
    import factonio
    from dashboard import plugin_api
    from factonio.config.config import repos_store_file
    from factonio.foundation.store_kanban import resolve_kanban_db_path
    from factonio.ledger import ledger_path

    found = {"factonio": (factonio.__file__, code), "dashboard": (plugin_api.__file__, code),
             "board": (resolve_kanban_db_path(), home), "ledger": (ledger_path(), home),
             "registry": (repos_store_file(), home), "cache": (os.environ["XDG_CACHE_HOME"], home),
             "temporary": (tempfile.gettempdir(), home)}
    for name, (path, root) in found.items():
        if not Path(str(path)).resolve().is_relative_to(root.resolve()):
            raise SetupError(f"{name} is outside its disposable directory")
    return {name: str(Path(str(path)).resolve().relative_to(root.resolve())) for name, (path, root) in found.items()}


def client() -> Any:
    from dashboard import plugin_api
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(plugin_api.router, prefix=API)
    return TestClient(app, raise_server_exceptions=False)


def timed(name: str, read: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """``read()``'s facts with its wall and process CPU seconds; an exception is a failed attempt."""
    wall, cpu = time.perf_counter(), time.process_time()
    try:
        out = read()
    except Exception as exc:
        out = {"outcome": "error", "error": type(exc).__name__}
    wall, cpu = time.perf_counter() - wall, time.process_time() - cpu
    return {"request": name, "wall_s": round(wall, 6), "cpu_s": round(cpu, 6),
            "margin_s": round(DEADLINE_S - wall, 6), **out}


def body_facts(name: str, body: dict[str, Any]) -> dict[str, Any]:
    if name == "inbox":
        return {"items": len(body["items"]), "unique": len({i["id"] for i in body["items"]}), "summary": body.get("summary")}
    rows = body["workstreams"]
    return {"items": len(rows), "unique": len({r["workstream"] for r in rows}), "total": body["total_count"],
            "focused": sum(r["in_session"] is True for r in rows)}


def request(http: Any, name: str) -> dict[str, Any]:
    response = http.get(API + PATHS[name])
    if response.status_code != 200:
        return {"outcome": "error", "status": response.status_code, "error": str(response.json().get("detail"))[:200]}
    body = response.json()
    return {"outcome": "ok", "status": 200, "bytes": len(response.content), "digest": digest(body), **body_facts(name, body)}


def together(names: tuple[str, ...], run: Callable[[str], dict[str, Any]]) -> list[dict[str, Any]]:
    """``run(name)`` of every name, released at once (CPU time is then the whole process's)."""
    out: dict[str, dict[str, Any]] = {}
    gate = threading.Barrier(len(names))

    def one(name: str) -> None:
        gate.wait()
        out[name] = run(name)

    threads = [threading.Thread(target=one, args=(name,)) for name in names]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return [out[name] for name in names]


def scope_read() -> dict[str, Any]:
    from factonio.projections import workstreams

    read = workstreams.load_scope(None, focus_session=FOCUS)
    focus = read.focus.names if read.focus is not None else ()
    return {"outcome": "ok", "items": len(read.views), "focused": len(focus), "digest": digest([d for d, _ in read.views])}


@contextlib.contextmanager
def counted() -> Iterator[Counter[str]]:
    """Count the specialist history work of the reads inside, by Repository and family, on either revision."""
    from factonio import metrics
    from factonio.projections import specialists, workstreams
    from factonio.repos import specialist_gate as gate

    seen: Counter[str] = Counter()

    def calls(name: str, real: Any, size: Optional[Callable[..., int]] = None) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            seen[f"{name}_calls"] += 1
            if size is not None:
                seen[f"{name}_size"] += size(*args, **kwargs)
            return real(*args, **kwargs)
        return call

    class Rounds(gate._Records):
        def __init__(self) -> None:
            super().__init__()
            seen["round_index_builds"] += 1
            seen["round_index_rows"] += len(self.rounds)

    with patch.object(gate, "_Records", Rounds), \
            patch.object(gate, "reviews", calls("review_fold", gate.reviews, lambda events, **kw: len(events))), \
            patch.object(specialists, "roster_index", calls("roster_index", specialists.roster_index)), \
            patch.object(specialists, "specialist_reviews",
                         calls("decision_batch", specialists.specialist_reviews, lambda reqs, *_a, **_k: len(reqs))), \
            patch.object(metrics, "thread_cards", calls("projection", metrics.thread_cards,
                                                       lambda *_a, **k: len(k.get("workstreams") or ()))), \
            patch.object(workstreams, "_load_once", calls("scope_attempt", workstreams._load_once)):
        yield seen


def work_read() -> dict[str, Any]:
    with counted() as seen:
        out = scope_read()
    return {**out, "work": dict(sorted(seen.items()))}


def run_case(case: str, phase: str) -> dict[str, Any]:
    """The attempts of one process: cold then warm in a ``fresh`` one, one read in a ``restart``."""
    from factonio.projections import store

    names = CASES[case]
    http = client() if case in ("inbox", "workstreams", "pair") else None
    reads: dict[str, Callable[[], dict[str, Any]]] = {"scope": scope_read, "work": work_read}

    def run(name: str) -> dict[str, Any]:
        return timed(name, reads.get(name, lambda: request(http, name)))

    attempts = []
    for state in ("cold", "warm") if phase == "fresh" else ("restart",):
        for found in together(names, run) if len(names) > 1 else [run(names[0])]:
            attempts.append({"case": case, "state": state, **found})
    return {"attempts": attempts, "cache": dict(store.STATS)}


def pages(http: Any, query: str) -> list[dict[str, Any]]:
    """Every row of the list. `SetupError` when a page claims more but its cursor is missing or does not advance."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    before = ""
    while True:
        response = http.get(f"{API}/v2/workstreams?{query}{before}")
        response.raise_for_status()
        body = response.json()
        rows += body["workstreams"]
        if not body["has_more"]:
            return rows
        cursor = body.get("next_cursor")
        if not isinstance(cursor, str) or not cursor.strip() or cursor in seen or not body["workstreams"]:
            raise SetupError("a page claims more Workstreams but its next_cursor is missing or does not advance")
        seen.add(cursor)
        before = f"&before={quote(cursor, safe='')}"


def separate_reviews(details: dict[str, Any]) -> bool:
    """The same Change and head in two Workstreams: the one without a review must not borrow the other's."""
    reviewed, waiting = set(), set()
    for name, detail in details.items():
        for unit in detail["units"]:
            review = unit["specialist_review"]
            if not review or not unit.get("change"):
                continue
            target = unit["key"], unit["change"]["head_sha"]
            if current := review["round"]:
                if current["workstream"] != name:
                    return False
                reviewed.add(target)
            elif review["state"] == "blocked":
                waiting.add(target)
    return bool(reviewed & waiting)


def control(expected: dict[str, Any]) -> dict[str, Any]:
    """Untimed, from an empty cache: both request bodies, every page, session membership, the Inbox totals, details
    of the first Workstreams (every scenario turn) and the error envelopes."""
    http = client()
    bodies = {name: request(http, name) for name in PATHS}
    listed = pages(http, f"scope=global&focus_session={FOCUS}")
    session = pages(http, f"scope=session&session_id={FOCUS}")
    names = [r["workstream"] for r in listed]
    details = {name: http.get(f"{API}/v2/workstreams/{name}").json() for name in sorted(names)[:32]}
    owned = [(name, u["specialist_review"]) for name, d in details.items() for u in d["units"] if u["specialist_review"]]
    reviews = [review for _, review in owned]
    inbox = http.get(API + PATHS["inbox"]).json()["items"]
    options = [a["pins"]["option"] for item in inbox for a in item["actions"] if a["kind"] == "decide"]
    statuses = [http.get(API + path).status_code for path in ("/v2/workstreams?scope=session", "/v2/workstreams/absent")]
    focused = {r["workstream"] for r in listed if r["in_session"]}
    return {
        "bodies": bodies, "listed": len(names), "unique": len(set(names)), "focused": len(focused),
        "digests": {"pages": digest(listed), "session": digest(session), "details": digest(details)},
        "review_states": dict(Counter(r["state"] for r in reviews)),
        "review_actions": dict(Counter(options)),
        "history_rounds": sum(len(r["history"]) for r in reviews),
        "valid": {
            "requests": all(b["outcome"] == "ok" for b in bodies.values()),
            "pages": len(names) == len(set(names)) == expected["workstreams"],
            "focus": len(focused) == expected["focus"], "session": {r["workstream"] for r in session} == focused,
            "errors": statuses == [422, 404], "attention": bool(bodies["inbox"].get("items")),
            "cross_workstream": separate_reviews(details),
            "private_text_withheld": "/home/synthetic" not in json.dumps(details)}}


def child(args: argparse.Namespace) -> dict[str, Any]:
    from hermes_filter import bind_filter

    home = Path(os.environ["HOME"])
    bind_filter()
    where = locations(args.code, home)
    if args.command == "_seed":
        return {"locations": where, **workload.seed_home(args.size, args.seed)}
    if args.command == "_control":
        return {"locations": where, **control(json.loads(args.expected))}
    return {"locations": where, **run_case(args.case, args.phase)}


# --- parent: revisions, copies, order, report ------------------------------------------------------------------------


def child_env(code: Path, home: Path) -> dict[str, str]:
    """An environment confined to ``home`` and importing only ``code``. A Kanban worker's marker is kept, so its
    owner-only refusals stay in force; every other Hermes and Factonio variable is dropped."""
    keep = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_", "FACTONIO_", "XDG_"))}
    inherited = [p for p in keep.get("PYTHONPATH", "").split(os.pathsep) if p and not (Path(p) / "factonio").exists()]
    worker = {k: os.environ[k] for k in ("HERMES_KANBAN_TASK",) if k in os.environ}
    hermes = home / ".hermes"
    return {**keep, **worker, "HOME": str(home), "HERMES_HOME": str(hermes), "HERMES_KANBAN_DB": str(hermes / "kanban.db"),
            "HERMES_KANBAN_WORKSPACES_ROOT": str(hermes / "kanban" / "workspaces"), "HERMES_DISABLE_LAZY_INSTALLS": "1",
            "XDG_CACHE_HOME": str(home / "cache"), "XDG_CONFIG_HOME": str(home / "config"), "TMPDIR": str(home / "tmp"),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0",
            "PYTHONPATH": os.pathsep.join([str(code / "src"), str(code), *inherited])}


def spawn(code: Path, home: Path, *args: str) -> dict[str, Any]:
    """One child's JSON; its crash or hang is returned as ``failure``, never raised."""
    try:
        done = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), args[0], "--code", str(code), *args[1:]],
                              env=child_env(code, home), cwd=home, capture_output=True, text=True,
                              timeout=CHILD_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return {"failure": "timeout"}
    if done.returncode:
        return {"failure": "error", "stderr": done.stderr[-2000:]}
    result: dict[str, Any] = json.loads(done.stdout.splitlines()[-1])
    return result


def required(result: dict[str, Any], what: str) -> dict[str, Any]:
    if "failure" in result:
        raise SetupError(f"{what} failed ({result['failure']}): {result.get('stderr', '')}")
    return result


def image_digest(home: Path) -> str:
    """SHA-256 over every file's relative path and bytes."""
    out = hashlib.sha256()
    for path in sorted(p for p in home.rglob("*") if p.is_file()):
        out.update(f"{path.relative_to(home)}\0{path.stat().st_size}\0".encode())
        out.update(path.read_bytes())
    return out.hexdigest()


def new_home(home: Path) -> Path:
    """A new private home (an existing one is never adopted) with the empty directories a child expects."""
    home.mkdir(mode=0o700)
    for part in (".hermes/kanban/workspaces", "cache", "config", "tmp"):
        (home / part).mkdir(parents=True)
    return home


def host_state() -> dict[str, Any]:
    """Load, affinity and CPU quota with its throttling counters (``None`` where the host exposes none)."""
    group = next((line[3:].strip() for line in _read("/proc/self/cgroup").splitlines() if line.startswith("0::")), "")
    base = f"/sys/fs/cgroup{group}"
    return {"load": os.getloadavg(), "affinity": len(os.sched_getaffinity(0)),
            "cpu_max": _read(f"{base}/cpu.max") or None, "cpu_stat": _read(f"{base}/cpu.stat") or None}


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def failed_attempts(case: str, phase: str, failure: dict[str, Any]) -> list[dict[str, Any]]:
    """Every attempt a dead child owed, recorded as failed."""
    return [{"case": case, "state": state, "request": name, "outcome": failure["failure"], "error": failure.get("stderr")}
            for state in (("cold", "warm") if phase == "fresh" else ("restart",)) for name in CASES[case]]


def sample(side: str, code: Path, image: Path, case: str, root: Path) -> Iterator[dict[str, Any]]:
    """Cold, warm and restarted attempts of ``case`` on one new copy of ``image``. Every copy lives at the same path,
    so bodies never differ by location. Each phase is yielded before the next starts, so a later failure loses none."""
    home = root / "trial"
    shutil.copytree(image, home)
    try:
        for phase in ("fresh", "restart"):
            before = host_state()
            result = spawn(code, home, "_run", "--case", case, "--phase", phase)
            found = failed_attempts(case, phase, result) if "failure" in result else result["attempts"]
            shared = {"side": side, "host": before, "cache": result.get("cache"), "locations": result.get("locations")}
            yield from ({**attempt, **shared} for attempt in found)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def judged(attempt: dict[str, Any], controls: dict[str, Any]) -> dict[str, Any]:
    """An HTTP attempt whose body is not its revision's control body is ``wrong``, whatever it took."""
    bodies = controls[attempt["side"]]["bodies"]
    if attempt["outcome"] == "ok" and attempt["request"] in bodies:
        if attempt["digest"] != bodies[attempt["request"]].get("digest"):
            return {**attempt, "outcome": "wrong"}
    return attempt


def measure_size(size: int, args: argparse.Namespace, code: dict[str, Path], root: Path, out: dict[str, Any]) -> None:
    """Fill ``out`` as the results arrive, so a later setup failure loses no attempt."""
    image = new_home(root / f"seed-{size}")
    seeder = code.get("base", code["head"])
    seeded = required(spawn(seeder, image, "_seed", "--size", str(size), "--seed", str(args.seed)), "seeding")
    before = image_digest(image)
    controls: dict[str, Any] = {}
    attempts: list[dict[str, Any]] = []
    out.update(size=size, input=seeded, image_sha256=before, controls=controls, attempts=attempts)
    for side, tree in code.items():
        home = root / "trial"
        shutil.copytree(image, home)
        controls[side] = required(spawn(tree, home, "_control", "--expected", json.dumps(seeded)), f"{side} control")
        shutil.rmtree(home)
    for index in range(-1, args.samples):  # -1: the recorded warmup
        order = list(code) if index % 2 == 0 else list(reversed(code))
        for case in CASES:
            for position, side in enumerate(order):
                for found in sample(side, code[side], image, case, root):
                    attempts.append({"size": size, "sample": index, "warmup": index < 0, "position": position,
                                     **judged(found, controls)})
        print(f"size {size}: sample {index + 1}/{args.samples}", file=sys.stderr, flush=True)
    out.update(image_untouched=image_digest(image) == before, parity=parity(controls), summary=summarize(attempts))


def parity(controls: dict[str, Any]) -> Optional[dict[str, bool]]:
    """Whether both revisions serve the same bodies, pages, membership and details (``None`` without a base)."""
    if "base" not in controls:
        return None
    base, head = controls["base"], controls["head"]
    return {**{name: base["bodies"][name].get("digest") == head["bodies"][name].get("digest") for name in PATHS},
            **{name: base["digests"][name] == head["digests"][name] for name in head["digests"]}}


def summarize(attempts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per case, state, request and side: successes over attempts and the spread of the successful ones; plus the
    base minus head difference of each sample where both succeeded. Warmups are left out (they stay in the raw list)."""
    groups: dict[tuple[str, str, str], dict[str, list[dict[str, Any]]]] = {}
    for attempt in attempts:
        if not attempt["warmup"]:
            key = (attempt["case"], attempt["state"], attempt["request"])
            groups.setdefault(key, {}).setdefault(attempt["side"], []).append(attempt)
    return [{"case": case, "state": state, "request": name, **{side: _side(found) for side, found in sides.items()},
             "matched": _matched(sides)} for (case, state, name), sides in groups.items()]


def _side(found: list[dict[str, Any]]) -> dict[str, Any]:
    good = [a for a in found if a["outcome"] == "ok"]
    out: dict[str, Any] = {"attempts": len(found), "ok": len(good), "outcomes": dict(Counter(a["outcome"] for a in found)),
                           "deadline_misses": sum(a.get("margin_s", 0) < 0 for a in found),
                           "unmeasured": sum("margin_s" not in a for a in found)}  # a dead child timed nothing
    if good:
        out.update(wall_s=spread([a["wall_s"] for a in good]), cpu_s=spread([a["cpu_s"] for a in good]),
                   worst_margin_s=min(a["margin_s"] for a in good))
    if good and "work" in good[0]:
        out["work"] = [a["work"] for a in good]
    return out


def _matched(sides: dict[str, list[dict[str, Any]]]) -> Optional[dict[str, Any]]:
    good = {side: {a["sample"]: a["wall_s"] for a in found if a["outcome"] == "ok"} for side, found in sides.items()}
    both = sorted(good.get("base", {}).keys() & good.get("head", {}).keys())
    if not both:
        return None
    deltas = [good["base"][n] - good["head"][n] for n in both]
    return {"samples": both, "saved_s": deltas, "median_saved_s": statistics.median(deltas),
            "median_ratio": statistics.median(good["head"][n] / good["base"][n] for n in both)}


def environment() -> dict[str, Any]:
    import hermes_cli

    tools = Path(__file__).parent
    parts = (__file__, workload.__file__, bench_discovery.__file__, tools / "verify_fixture_store.py",
             tools / "verify_fixture_seed.py")
    probe = hashlib.sha256(b"".join(Path(str(part)).read_bytes() for part in parts)).hexdigest()
    return {"probe_sha256": probe, "host": platform.node(), "platform": platform.platform(), "python": sys.version,
            "sqlite": sqlite3.sqlite_version, "hermes": getattr(hermes_cli, "__version__", None), "cpus": os.cpu_count(),
            "worker": "HERMES_KANBAN_TASK" in os.environ, "deadline_s": DEADLINE_S, **host_state()}


def steady(args: argparse.Namespace, report: dict[str, Any]) -> None:
    shas = {side: resolve_sha(ref)
            for side, ref in (("base", args.base), ("head", args.head)) if ref}
    report.update(revisions=shas, seed=args.seed, samples=args.samples, environment=environment(), sizes=[])
    memory = "/dev/shm" if os.access("/dev/shm", os.W_OK) else None  # fsync would dominate seeding on disk
    with tempfile.TemporaryDirectory(prefix="factonio-bench-", dir=memory) as tmp:
        root = Path(tmp)
        code = {side: root / f"code-{side}" for side in shas}
        for side, sha in shas.items():
            export_revision(sha, code[side])
        for size in args.sizes:
            report["sizes"].append({})
            measure_size(size, args, code, root, report["sizes"][-1])
    report["environment_after"] = host_state()


def write_private(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
        os.fchmod(out.fileno(), 0o600)  # an existing file keeps its own mode through `os.open`
        json.dump(report, out, indent=1)


def parser() -> argparse.ArgumentParser:
    out = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    out.add_argument("command", choices=("steady", "_seed", "_control", "_run"), metavar="steady",
                     help="cold, warm and restarted reads of an unchanging store")
    out.add_argument("--base", help="revision to compare with (omit for a head-only check)")
    out.add_argument("--head")
    out.add_argument("--sizes", type=lambda text: [positive(n) for n in text.split(",")])
    out.add_argument("--seed", type=int, default=322)
    out.add_argument("--samples", type=positive, default=3)
    out.add_argument("--out", type=Path)
    out.add_argument("--code", type=Path, help=argparse.SUPPRESS)
    out.add_argument("--size", type=int, help=argparse.SUPPRESS)
    out.add_argument("--expected", help=argparse.SUPPRESS)
    out.add_argument("--case", choices=CASES, help=argparse.SUPPRESS)
    out.add_argument("--phase", choices=("fresh", "restart"), help=argparse.SUPPRESS)
    return out


def main(argv: Optional[list[str]] = None) -> int:
    options = parser()
    args = options.parse_args(argv)
    if args.command != "steady":
        print(json.dumps(child(args)))
        return 0
    if None in (args.head, args.sizes, args.out):
        options.error("steady requires --head, --sizes and --out")
    report: dict[str, Any] = {"schema_version": 1, "command": "steady"}
    try:
        steady(args, report)
    except (SetupError, OSError, subprocess.CalledProcessError) as exc:
        write_private(args.out, {**report, "setup_error": f"{type(exc).__name__}: {exc}"})
        print(f"bench_scope: {exc}", file=sys.stderr)
        return 1
    write_private(args.out, report)
    print(json.dumps([{"size": s["size"], "image_untouched": s["image_untouched"], "parity": s["parity"],
                       "outcomes": dict(Counter(a["outcome"] for a in s["attempts"]))} for s in report["sizes"]]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
