"""Built-in Report Parsers: zero-I/O `ports.ReportParser` adapters (bytes in, `ports.ReportSummary` out) that import
only Foundation, registered into `registries.REPORT_PARSER_REGISTRY`."""

from __future__ import annotations

from ...foundation.registries import REPORT_PARSER_REGISTRY, validate_report_parser
from .code_health import CodeHealthReportParser
from .coverage_py import CoveragePyReportParser
from .flag_audit import FlagAuditReportParser
from .junit import JunitReportParser
from .lcov import LcovReportParser
from .mutation_v2 import MutationV2ReportParser
from .sarif import SarifReportParser


def register_builtin_report_parsers() -> None:
    """Register ``sarif``, ``mutation_v2``, ``code_health``, ``junit``, ``lcov``, ``coverage_py`` and ``flag_audit``
    once, in that order; repeating it is a no-op."""
    for parser in (SarifReportParser(), MutationV2ReportParser(), CodeHealthReportParser(), JunitReportParser(),
                   LcovReportParser(), CoveragePyReportParser(), FlagAuditReportParser()):
        REPORT_PARSER_REGISTRY.register_once(parser.id, validate_report_parser(parser))
