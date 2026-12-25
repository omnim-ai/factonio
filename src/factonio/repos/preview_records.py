"""The one store of publish preview records (#473): `config.preview_store` with the codec of `verification.preview`."""

from __future__ import annotations

from ..config.preview_store import PreviewStore
from ..verification.preview import Review, decode, encode

STORE: PreviewStore[Review] = PreviewStore(decode, encode)
