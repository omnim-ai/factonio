"""The typed Define input (Pure Core, zero I/O): `decode_definition` turns one `definition.json` into checked facts or
refuses it whole, and every document of it is a view of those facts. Nothing reads a view back. An outcome's words, a
heading or an order never decide a kind, an owner or a dependency: only the declared fields do.
"""

from __future__ import annotations

from .decode import decode_definition as decode_definition
from .model import Definition as Definition
from .model import DefinitionRefused as DefinitionRefused
from .rules import check_lineage as check_lineage
from .views import acceptance_view as acceptance_view
from .views import specification_view as specification_view
from .views import unit_acceptance_view as unit_acceptance_view
