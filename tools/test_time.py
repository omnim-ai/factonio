#!/usr/bin/env python3
"""Advisory test-time table: ``python3 tools/test_time.py PR M1 M2 M3 M4 M5``, one PR against five ``main`` runs.

Each directory holds ``timing-1.json`` .. ``timing-6.json`` (``tools/run_tests.py --timings``), directly or nested.
Always exits 0; missing or damaged input prints "timing unavailable", never a partial comparison."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from statistics import median

SHARD_FILES = [f"timing-{n}.json" for n in range(1, 7)]


@dataclass
class Run:
    seconds: dict[str, Decimal]
    ran: set[str]
    skipped: set[str]
    omitted: set[str]


def _names(value: object) -> set[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() and v.isprintable() for v in value):
        raise ValueError("expected a list of names")
    return set(value)


def load_run(directory: Path) -> Run:
    """Merge one run's six shard files; ValueError when any is missing, repeated or malformed."""
    files = sorted(directory.rglob("timing-*.json"), key=lambda p: p.name)
    if [p.name for p in files] != SHARD_FILES:
        raise ValueError(f"{directory} does not hold exactly {SHARD_FILES[0]} .. {SHARD_FILES[-1]}")
    run = Run({}, set(), set(), set())
    for path in files:
        raw = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal, parse_int=Decimal)
        seconds = raw.get("seconds") if isinstance(raw, dict) else None
        if not isinstance(seconds, dict) or not all(isinstance(s, Decimal) and s >= 0 for s in seconds.values()):
            raise ValueError(f"{path} needs finite non-negative 'seconds'")
        if _names(list(seconds)) & set(run.seconds):
            raise ValueError(f"{path} repeats another shard's target")
        run.seconds.update(seconds)
        for key in ("ran", "skipped", "omitted"):
            getattr(run, key).update(_names(raw.get(key)))
    return run


def _code(name: str) -> str:
    return "`" + name.replace("`", "'").replace("|", "\\|") + "`"


def _row(name: str, now: Decimal, before: Decimal | None, result: str) -> str:
    return f"| {name} | {now / 60:.1f} min | {'-' if before is None else f'{before / 60:.1f} min'} | {result} |"


def _target_rows(pr: Run, mains: list[Run]) -> list[str]:
    rows = []
    for target, now in sorted(pr.seconds.items(), key=lambda item: (-item[1], item[0])):
        seen = [m.seconds[target] for m in mains if target in m.seconds]
        before = median(seen) if seen else None
        if before is None and now > 60:
            rows.append(_row(_code(target), now, None, "new target over 60 s"))
        elif before is not None and now - before >= 60 and 2 * (now - before) >= before:
            rows.append(_row(_code(target), now, before, "target up 60 s and 50% or more"))
    return rows


def _lost_rows(pr: Run, mains: list[Run]) -> list[str]:
    """Cases a baseline ran that this run did not, or that it skipped (even in part) where a baseline did not."""
    lost = set().union(*(m.ran - pr.ran | (m.ran - m.skipped) & pr.skipped for m in mains))
    rows = []
    for case in sorted(lost):
        # Dotted boundary: an omitted `T.test_a` or `Probe` must not excuse `T.test_ab` or `ProbeOther`.
        filtered = case not in pr.skipped and any(f"{case}.".startswith(f"{probe}.") for probe in pr.omitted)
        now = "skipped" if case in pr.skipped else "not run"
        rows.append(f"| {_code(case)} | {now} | ran | {'not needed for this change' if filtered else 'lost check'} |")
    return rows


def report(pr: Run, mains: list[Run]) -> str:
    now, before = sum(pr.seconds.values(), Decimal(0)), median(sum(m.seconds.values(), Decimal(0)) for m in mains)
    verdict = "faster" if 100 * now < 85 * before else "slower" if 100 * now > 115 * before else "no clear change"
    return "\n".join(["| Check | This PR | `main` median | Result |", "| --- | --- | --- | --- |",
                      _row("Total test minutes", now, before, verdict), *_target_rows(pr, mains), *_lost_rows(pr, mains)])


def main(argv: list[str]) -> int:
    try:
        if len(argv) != 6:
            raise ValueError(f"need this PR and five main runs, got {len(argv)} directories")
        pr, *mains = [load_run(Path(arg)) for arg in argv]
        text = report(pr, mains)
    except (OSError, ValueError, ArithmeticError, RecursionError) as exc:
        print(f"test_time: {exc}", file=sys.stderr)
        text = "timing unavailable"
    print(f"### Test time (advisory)\n\n{text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
