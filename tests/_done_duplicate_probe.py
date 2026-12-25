"""Sensitivity probe for ``tests/test_done_duplicate_side_card.py`` (never collected by the suite): one Done request
over one fixture, the complete duplicate record or the same record without the ``--drop`` field.

    python3 -B -m tests._done_duplicate_probe                   # exits 0
    python3 -B -m tests._done_duplicate_probe --drop pr_opened  # fails on the 200 assertion
"""

from __future__ import annotations

import argparse
import unittest
from typing import Optional

from tests.test_done_duplicate_side_card import API, DELIVERY, RECORD, WS, _client, _home, _merged, _seed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--drop", choices=sorted(RECORD))
    drop: Optional[str] = parser.parse_args().drop
    record = {k: v for k, v in RECORD.items() if k != drop}
    with _home():
        _seed([DELIVERY, ("t_side", "[build] Check types", WS, "done", record)])
        _merged(5)
        res = _client().post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
        unittest.TestCase().assertEqual(res.status_code, 200, res.text)


if __name__ == "__main__":
    main()
