"""Shard planning seconds of measured and unmeasured targets (`tools/run_tests.py`)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from tests.test_run_tests import rt

CLASS = "tests.test_split.Big"
SIZES = {"tests.test_split": 30000}


def _loaded(seconds: dict[str, float]) -> dict[str, float]:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "durations.json"
        path.write_text(json.dumps({"seconds": seconds}), encoding="utf-8")
        return rt.load_durations(path)


class TestMeasuredMethods(unittest.TestCase):
    def test_a_method_measurement_is_kept_exactly_also_when_it_is_zero(self):
        measured = {f"{CLASS}.test_free": 0, f"{CLASS}.test_slow": 7.125}
        for enclosing in ({}, {CLASS: 12.0}, {"tests.test_split": 40.0}):
            with self.subTest(enclosing=enclosing):
                seconds = rt.estimate_seconds(list(measured), SIZES, dict.fromkeys(measured, 1), _loaded({**measured, **enclosing}))
                self.assertEqual(seconds, {f"{CLASS}.test_free": 0.0, f"{CLASS}.test_slow": 7.125})

    def test_unmeasured_methods_share_their_measured_class_by_case_count(self):
        counts = {f"{CLASS}.test_free": 1, f"{CLASS}.test_slow": 1, f"{CLASS}.test_a": 1, f"{CLASS}.test_b": 3}
        table = _loaded({CLASS: 12.0, f"{CLASS}.test_free": 0, f"{CLASS}.test_slow": 7.125})
        self.assertEqual(rt.estimate_seconds(list(counts), SIZES, counts, table), {
            f"{CLASS}.test_free": 0.0, f"{CLASS}.test_slow": 7.125, f"{CLASS}.test_a": 2.0, f"{CLASS}.test_b": 6.0})


SPLIT, LONE = "tests.test_split", "tests.test_lone.Only.test_new"
# Every case appends its ID to $CASE_LOG: `--timings` lists are sets, so they cannot show a repeated case.
_LOGGED = """import os, unittest
class Logged(unittest.TestCase):
    def setUp(self):
        with open(os.environ["CASE_LOG"], "a", encoding="utf-8") as fh:
            fh.write(self.id() + "\\n")
"""
_DISCOVER = """import json, unittest
def ids(suite):
    for item in suite:
        yield from ids(item) if isinstance(item, unittest.TestSuite) else [item.id()]
print(json.dumps(list(ids(unittest.TestLoader().discover("tests", top_level_dir=".")))))
"""


def _source(size: int, *classes: tuple[str, tuple[str, ...]], extra: str = "") -> str:
    body = "from tests import _logged\n" + extra + "".join(
        f"class {name}(_logged.Logged):\n" + "".join(f"    def {case}(self): pass\n" for case in cases)
        for name, cases in classes)
    return body + "#" * (size - len(body))


class TestUnmeasuredPlanning(unittest.TestCase):
    """Two authors extend one measured baseline, alone and together, and never touch its timing table."""

    TABLE = {"tests.test_plain": 2.0, f"{CLASS}.test_0": 7.125, f"{CLASS}.test_1": 0, f"{SPLIT}.Other": 3.0}

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.log = Path(tmp.name) / "checkout", Path(tmp.name) / "cases.log"
        (self.root / "tests").mkdir(parents=True)
        table = Path(tmp.name) / "durations.json"
        table.write_text(json.dumps({"seconds": self.TABLE}), encoding="utf-8")
        for patch in (mock.patch.object(rt, "DURATIONS_FILE", table),
                      mock.patch.object(rt, "_EXPAND_MODULES", frozenset({SPLIT, "tests.test_lone"})),
                      mock.patch.object(rt, "_EXPAND_CLASSES", frozenset({CLASS, "tests.test_lone.Only"})),
                      mock.patch.dict(os.environ, {"CASE_LOG": str(self.log)})):
            patch.start()
            self.addCleanup(patch.stop)

    def _checkout(self, *, first: bool, second: bool) -> None:
        """``first`` adds a class and a whole module, ``second`` adds a method and a module split into one method."""
        big = ("test_0", "test_1", *(["test_2"] if second else []))
        added = [("Added", ("test_0", "test_1", "test_2"))] if first else []
        files = {"__init__": "", "_logged": _LOGGED, "test_plain": _source(300, ("Plain", ("test_0",))),
                 "test_split": _source(30000, ("Big", big), ("Other", ("test_0", "test_1")), *added)}
        if first:  # it imports Other, so discovery finds those two cases twice
            files["test_new"] = _source(6000, ("New", ("test_0",)), extra=(
                "from tests.test_split import Other\nclass Skips(_logged.Logged):\n"
                "    def test_skip(self): self.skipTest('x')\n"))
        if second:
            files["test_lone"] = _source(10000, ("Only", ("test_new",)))
        for path in (self.root / "tests").iterdir():
            path.unlink()
        for name, body in files.items():
            (self.root / "tests" / f"{name}.py").write_text(body, encoding="utf-8")

    def _discovered(self) -> Counter[str]:
        run = subprocess.run([sys.executable, "-c", _DISCOVER], cwd=self.root, env=rt._build_env(self.root),
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=True)
        return Counter(json.loads(run.stdout))

    def _estimates(self) -> dict[str, float]:
        modules = rt.discover_modules(self.root)
        targets, counts = rt.expand_targets(self.root, modules, strict=True)
        return rt.estimate_seconds(targets, rt._module_sizes(self.root, modules), counts, rt.load_durations(rt.DURATIONS_FILE))

    def _shards(self) -> list[list[str]]:
        parse = rt.build_parser().parse_args
        return [rt._resolve_target_modules(parse(["--root", str(self.root), "--shard", f"{i}/6"])) for i in range(1, 7)]

    def _run(self, *args: str) -> tuple[Counter[str], dict[str, list[str]]]:
        """The cases one real run executed (with repeats) and its ``--timings`` record."""
        self.log.write_text("", encoding="utf-8")
        out = self.log.with_name("timing.json")
        with contextlib.redirect_stdout(io.StringIO()) as shown, contextlib.redirect_stderr(shown):
            code = rt.main(["--root", str(self.root), "-j", "1", "--timings", str(out), *args])
        self.assertEqual(code, 0, shown.getvalue())
        return Counter(self.log.read_text(encoding="utf-8").split()), json.loads(out.read_text(encoding="utf-8"))

    def test_each_addition_and_their_union_get_proportional_seconds_and_real_shards(self):
        # test_split weighs 30000 bytes = 10 s, shared over its 7, 5 or 8 cases, measured ones included.
        first = {"tests.test_new": 2.0, f"{SPLIT}.Added": 30 / 7}
        second = {LONE: 10000 / 3000, f"{CLASS}.test_2": 2.0}
        both = {"tests.test_new": 2.0, f"{SPLIT}.Added": 30 / 8, LONE: 10000 / 3000, f"{CLASS}.test_2": 10 / 8}
        slow, free, other, plain = f"{CLASS}.test_0", f"{CLASS}.test_1", f"{SPLIT}.Other", "tests.test_plain"
        plans = (
            (True, False, first, [[slow], [f"{SPLIT}.Added"], [other], ["tests.test_new"], [plain], [free]]),
            (False, True, second, [[slow], [LONE], [other], [plain], [f"{CLASS}.test_2"], [free]]),
            (True, True, both, [[slow], [f"{SPLIT}.Added"], [LONE], [other], ["tests.test_new", f"{CLASS}.test_2"],
                                [plain, free]]),
        )
        for has_first, has_second, missing, placed in plans:
            with self.subTest(first=has_first, second=has_second):
                self._checkout(first=has_first, second=has_second)
                estimates = self._estimates()
                self.assertEqual({t: estimates[t] for t in self.TABLE}, self.TABLE)
                self.assertEqual(estimates.keys() - self.TABLE.keys(), missing.keys())
                for target, seconds in missing.items():
                    self.assertAlmostEqual(estimates[target], seconds, msg=target)
                self.assertEqual(self._shards(), placed)

    def test_six_shards_run_the_discovered_cases_once_each_with_skips_and_omissions_on_record(self):
        self._checkout(first=True, second=True)
        discovered, omitted = self._discovered(), f"{CLASS}.test_2"
        self.assertEqual(discovered[f"{SPLIT}.Other.test_0"], 2)
        ran: Counter[str] = Counter()
        records = []
        for i in range(1, 7):
            cases, record = self._run("--shard", f"{i}/6")
            ran += cases
            records.append(record)
        self.assertEqual(ran, discovered)
        skipped = "tests.test_new.Skips.test_skip"
        self.assertEqual([case for r in records for case in r["skipped"]], [skipped])
        self.assertEqual({case for r in records for case in r["ran"]}, discovered.keys() - {skipped})
        self.assertEqual([case for r in records for case in r["omitted"]], [])
        with mock.patch.object(rt, "_changed_paths", return_value=["README.md"]), \
                mock.patch.object(rt, "_BROWSER_TESTS", frozenset({omitted})):
            cases, record = self._run("--shard", "5/6", "--affected-base", "main")
        self.assertEqual((record["omitted"], cases[omitted], cases["tests.test_new.New.test_0"]), ([omitted], 0, 1))
        for target in (omitted, LONE):  # an unmeasured method still runs alone
            self.assertEqual(self._run(target)[0], Counter([target]))

    def test_the_nearest_measurement_wins_and_unknown_sizes_stay_zero(self):
        counts = {f"{CLASS}.test_a": 1, f"{CLASS}.test_b": 3, f"{SPLIT}.Other": 4}
        for table, expected in (
            ({}, (1.25, 3.75, 5.0)), ({SPLIT: 40.0}, (5.0, 15.0, 20.0)), ({SPLIT: 0.0}, (0.0, 0.0, 0.0)),
            ({CLASS: 12.0}, (3.0, 9.0, 5.0)), ({CLASS: 0.0, SPLIT: 40.0}, (0.0, 0.0, 20.0)),
            ({f"{SPLIT}.Other": 9.0}, (1.25, 3.75, 9.0)),
        ):
            with self.subTest(table=table):
                # Asking for the class as well gives it a size entry of 0, which says nothing about its methods.
                seconds = rt.estimate_seconds([*counts, *counts], {**SIZES, CLASS: 0}, counts, table)
                self.assertEqual(seconds, dict(zip(counts, expected, strict=True)))
        self.assertEqual(rt.estimate_seconds([*counts, "tests.test_gone.C"], {}, counts, {}),
                         dict.fromkeys([*counts, "tests.test_gone.C"], 0.0))


if __name__ == "__main__":
    unittest.main()
