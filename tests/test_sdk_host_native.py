"""What the registered native observer does with the inputs that the SDK observers cannot take (#770).

These pins were made on `5937578` before anything was compared with them, and are what ``tests/check_sdk_host.py`` and its
suites compare a real SDK host with. They need no SDK: every test drives the registered callbacks through Hermes's own hook
dispatch and reads what was stored. Change neither them nor the native behavior to make a comparison agree.
"""

from __future__ import annotations

import unittest
from typing import Any

from tests import test_insights_observation as native
from tests.test_insights_observation import MAIN, TURN, _call, _turn

HISTORIES: dict[str, Any] = {"text": "PROMPT-TEXT-123", "NaN": float("nan"), "bytes": b"PROMPT-TEXT-123"}
PROVIDERS: dict[str, Any] = {"named": "anthropic", "null": None}


def turn_payload(history: str, turn: str = TURN) -> dict[str, Any]:
    """A turn start that differs from the others only in the content of its one history message."""
    return {**_turn(MAIN, turn), "conversation_history": [{"role": "user", "content": HISTORIES[history]}]}


class TestNativeObserver(native._HookCase):
    def completed(self, name: str, provider: str = "named", turn: str = TURN) -> None:
        self.assertEqual(self.fire({**_call(name, turn=turn, ago=900, now=self.now), "provider": PROVIDERS[provider]}), [])

    def counted(self) -> tuple[int, int, int, bool]:
        self.settle()
        run = native._by_run(self.home)[1]
        return run.calls, run.lost, run.unclassified, run.complete

    def test_native_turn_start_is_neutral_and_observed_whatever_the_history_holds(self) -> None:
        for calls, history in enumerate(HISTORIES, 1):
            with self.subTest(history):
                self.assertEqual(self.fire(turn_payload(history, history), hook="pre_llm_call"), [], "no veto, no context")
                self.completed(history, turn=history)  # counts only if the callback saw this turn start
                self.assertEqual(self.counted(), (calls, 0, 0, True))

    def test_native_completion_needs_its_observed_turn_start(self) -> None:
        self.assertEqual(self.fire(turn_payload("text"), hook="pre_llm_call"), [])
        self.completed("started")
        self.completed("unstarted", turn="never-started")
        self.assertEqual(self.counted(), (1, 0, 0, True))

    def _one(self, provider: str, route: str) -> None:
        self.assertEqual(self.fire(turn_payload("text"), hook="pre_llm_call"), [])
        self.completed(provider, provider)
        self.assertEqual(self.counted(), (1, 0, 0, True))
        self.assertEqual(native._by_run(self.home)[1].route, route)

    def test_native_completion_from_a_named_provider_counts_once(self) -> None:
        self._one("named", "anthropic")

    def test_native_completion_from_a_null_provider_counts_once(self) -> None:
        self._one("null", "unknown")

    def test_native_run_with_both_providers_counts_both_and_is_complete(self) -> None:
        self.assertEqual(self.fire(turn_payload("text"), hook="pre_llm_call"), [])
        self.completed("a", "named")
        self.completed("b", "null")
        self.assertEqual(self.counted(), (2, 0, 0, True))
        run = native._by_run(self.home)[1]
        self.assertEqual((run.route, run.model, run.duration_calls, run.duration_sum, run.output_calls, run.output_sum),
                         ("mixed", "claude-opus-4", 2, 4.0, 2, 240))


if __name__ == "__main__":
    unittest.main()
