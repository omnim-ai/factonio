"""Shard planning seconds of measured and unmeasured targets (`tools/run_tests.py`)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
