"""Give TestHost the same secret check as a hosted SDK call, without borrowing native registration."""

from typing import Any

from hermes_sdk.testing import FakeRedaction, FakeServices

from tests._env import bind_filter


class _HermesRedaction(FakeRedaction):
    def __init__(self) -> None:
        super().__init__()
        bind_filter(self)

    def redact(self, text: str) -> str:
        # Keep the SDK's lifetime check. The real service always forces the host filter.
        return self.redact_text(super().redact(text), force=True)


def trial_services(**options: Any) -> FakeServices:
    if "redaction" not in options:
        options["redaction"] = _HermesRedaction()
    return FakeServices(**options)
