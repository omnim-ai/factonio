"""Built-in Report Parsers: zero-I/O `ports.ReportParser` adapters (bytes in, `ports.ReportSummary` out) that import
only Foundation, registered into `registries.REPORT_PARSER_REGISTRY`."""

from __future__ import annotations


def register_builtin_report_parsers() -> None:
    """Register the built-in Report Parsers once (none are built in yet); repeating it is a no-op."""
