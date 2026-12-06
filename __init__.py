"""Factonio Hermes plugin entry point: a thin shim over the `src/factonio/` package."""

from __future__ import annotations

from .src.factonio import register

__all__ = ["register"]
