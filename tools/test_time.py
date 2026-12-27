#!/usr/bin/env python3
"""Advisory test-time table: ``python3 tools/test_time.py BASE_SHA BASE PR M1 M2 M3 M4 M5``.

One PR against five recent ``main`` runs for time, and against the run of ``BASE_SHA``, the ``main`` commit it was tested
on, for lost checks. Each directory holds ``timing-1.json`` .. ``timing-6.json`` (``tools/run_tests.py --timings``),
directly or nested. Always exits 0. Missing or damaged input prints "timing unavailable", never a partial comparison;
without a usable ``BASE`` the total flags unverified parent scope and lost checks are unknown."""

from __future__ import annotations

import json
import sys
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from statistics import median

SHARD_FILES = [f"timing-{n}.json" for n in range(1, 7)]
# A fixed point that shows growth too gradual for the moving median: the median of the first five green runs on coverage's
# compiled tracer, 51977100559, 51978709152 (`main`), 51978733479, 51978735814 and 51978774500. They ran the same suite, give
# or take a few cases, in 8487 to 10270 s. It is not a limit, and no feature change needs to edit it.
REFERENCE_DATE, REFERENCE_SECONDS, REFERENCE_CASES = "2026-12-26", Decimal("9327.3"), "9,297"
_BAD_INPUT = (OSError, ValueError, ArithmeticError, RecursionError)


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


def _up(now: Decimal, before: Decimal | None) -> bool:
    return before is not None and now - before >= 60 and 2 * (now - before) >= before


def _median(name: str, tables: list[dict[str, Decimal]]) -> Decimal | None:
    seen = [table[name] for table in tables if name in table]
    return median(seen) if seen else None


def _modules(run: Run) -> dict[str, Decimal]:
    """Each module's whole time, however many class or method targets it is split into."""
    totals: dict[str, Decimal] = {}
    for target, seconds in run.seconds.items():
        module = ".".join(target.split(".")[:2])
        totals[module] = totals.get(module, Decimal(0)) + seconds
    return totals


def _module_rows(pr: Run, mains: list[Run]) -> list[str]:
    rows, module_runs, target_runs = [], [_modules(m) for m in mains], [m.seconds for m in mains]
    for module, now in sorted(_modules(pr).items(), key=lambda item: (-item[1], item[0])):
        before = _median(module, module_runs)
        targets = {t: s for t, s in pr.seconds.items() if f"{t}.".startswith(f"{module}.")}
        history = {t: _median(t, target_runs) for t in targets}
        if before is None:
            result = "new module over 60 s" if now > 60 else ""
        elif _up(now, before):
            result = "module up 60 s and 50% or more"
        elif any(_up(s, history[t]) for t, s in targets.items()):
            result = "one target up 60 s and 50% or more"
        else:  # a split alone also gives new target names, but adds no time
            new = now - before >= 60 and any(s > 60 and history[t] is None for t, s in targets.items())
            result = "new target over 60 s" if new else ""
        if result:
            size = f" ({len(targets)} targets, longest {max(targets.values()) / 60:.1f} min)" if len(targets) > 1 else ""
            rows.append(_row(_code(module) + size, now, before, result))
    return rows


def _lost(before: Run, pr: Run) -> set[str]:
    """Cases ``before`` ran that this run did not, or that it skipped (even in part) where ``before`` did not."""
    return before.ran - pr.ran | (before.ran - before.skipped) & pr.skipped


def _filtered(case: str, run: Run) -> bool:
    # Dotted boundary: an omitted `T.test_a` or `Probe` must not excuse `T.test_ab` or `ProbeOther`.
    return any(f"{case}.".startswith(f"{probe}.") for probe in run.omitted)


def _lost_rows(pr: Run, base: Run | None, mains: list[Run]) -> tuple[list[str], Counter[str]]:
    """Only a case the tested base ran is lost by this PR. One that only other ``main`` runs ran was added or removed
    there, and without the base's own result nobody can tell."""
    own = _lost(base, pr) if base else set()
    rows, found = [], Counter[str]()
    for case in sorted(own.union(*(_lost(m, pr) for m in mains)), key=lambda c: (c not in own, c)):
        if case not in pr.skipped and _filtered(case, pr):
            result = "not needed for this change"
        elif case in own:
            result = "lost check"
        else:
            result = "unknown" if base is None or _filtered(case, base) else "historical"
        found[result] += 1
        rows.append(f"| {_code(case)} | {'skipped' if case in pr.skipped else 'not run'} | ran | {result} |")
    return rows, found


def _notes(pr: Run, base: Run | None, base_sha: str, mains: list[Run], now: Decimal, before: Decimal,
           found: Counter[str]) -> list[str]:
    def since(seconds: Decimal) -> str:
        return f"{100 * (seconds / REFERENCE_SECONDS - 1):+.0f}%"

    cases = f"{len(pr.ran | pr.skipped):,} here, " + (f"{len(base.ran | base.skipped):,} on the tested base" if base else
                                                     "unknown on the tested base")
    omitted = [f"{len(r.omitted)} {where}" for r, where in ((pr, "here"), *((m, "in a `main` run") for m in mains)) if r.omitted]
    return [
        f"- **Since {REFERENCE_DATE}:** `main` {since(before)}, this PR {since(now)}. The reference is "
        f"{REFERENCE_SECONDS / 60:.1f} min for {REFERENCE_CASES} reported cases, not a limit.",
        f"- **Scope:** {cases}." + (f" Scope differs, targets left out: {', '.join(omitted)}." if omitted else ""),
        f"- **Lost checks:** {found['lost check']} against the tested base {_code(base_sha[:9])}, {found['historical']} "
        f"historical (not run on that base), {found['unknown']} unknown." +
        ("" if base else " That base has no usable timings.")]


def report(pr: Run, base: Run | None, base_sha: str, mains: list[Run]) -> str:
    now, before = sum(pr.seconds.values(), Decimal(0)), median(sum(m.seconds.values(), Decimal(0)) for m in mains)
    verdict = "faster" if 100 * now < 85 * before else "slower" if 100 * now > 115 * before else "no clear change"
    lost_rows, found = _lost_rows(pr, base, mains)
    total = "Total test minutes" if base is not None else "Total test minutes (parent scope unverified)"
    return "\n".join(["| Check | This PR | `main` median | Result |", "| --- | --- | --- | --- |",
                      _row(total, now, before, verdict), *_module_rows(pr, mains), *lost_rows, "",
                      *_notes(pr, base, base_sha, mains, now, before, found)])


def _load_base(directory: str) -> Run | None:
    try:
        return load_run(Path(directory))
    except _BAD_INPUT as exc:
        print(f"test_time: tested base: {exc}", file=sys.stderr)
        return None


def main(argv: list[str]) -> int:
    try:
        if len(argv) != 8:
            raise ValueError(f"need the tested base, its run, this PR and five main runs, got {len(argv)} arguments")
        pr, *mains = [load_run(Path(arg)) for arg in argv[2:]]
        text = report(pr, _load_base(argv[1]), argv[0], mains)
    except _BAD_INPUT as exc:
        print(f"test_time: {exc}", file=sys.stderr)
        text = "timing unavailable"
    print(f"### Test time (advisory)\n\n{text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
