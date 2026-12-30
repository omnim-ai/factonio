"""The typed Define input (Pure Core, zero I/O): `decode_definition` turns one `definition.json` into checked facts or
refuses it whole, and every document of it is a view of those facts. Nothing reads a view back. An outcome's words, a
heading or an order never decide a kind, an owner or a dependency: only the declared fields do. `submission` says which run
delivered a definition and which one counts, `assignment` which Card and run got which view of it.
"""

from __future__ import annotations

from .assignment import Admission as Admission
from .assignment import Assignment as Assignment
from .assignment import CardFacts as CardFacts
from .assignment import Request as Request
from .assignment import Terms as Terms
from .assignment import check_card as check_card
from .assignment import check_consumption as check_consumption
from .assignment import check_current as check_current
from .assignment import check_finished as check_finished
from .assignment import check_request as check_request
from .assignment import consumption as consumption
from .assignment import decode_assignment as decode_assignment
from .assignment import encode_assignment as encode_assignment
from .assignment import issue_terms as issue_terms
from .assignment import role_view as role_view
from .assignment import stamp_line as stamp_line
from .assignment import stamped_terms as stamped_terms
from .decode import decode_definition as decode_definition
from .model import Definition as Definition
from .model import DefinitionRefused as DefinitionRefused
from .rules import check_lineage as check_lineage
from .submission import AMBIGUOUS as AMBIGUOUS
from .submission import CONFLICT as CONFLICT
from .submission import FOREIGN as FOREIGN
from .submission import MISSING as MISSING
from .submission import STALE as STALE
from .submission import SUBMISSION_KEY as SUBMISSION_KEY
from .submission import UNAVAILABLE as UNAVAILABLE
from .submission import CheckedResult as CheckedResult
from .submission import Completion as Completion
from .submission import Documents as Documents
from .submission import EvidenceRefused as EvidenceRefused
from .submission import Origin as Origin
from .submission import PastResult as PastResult
from .submission import Submission as Submission
from .submission import bind_submission as bind_submission
from .submission import check_running as check_running
from .submission import credit as credit
from .submission import damaged as damaged
from .submission import decode_submission as decode_submission
from .submission import encode_submission as encode_submission
from .submission import may_be_altered as may_be_altered
from .submission import named_version as named_version
from .submission import open_result as open_result
from .submission import past_result as past_result
from .submission import proven_chain as proven_chain
from .submission import recover as recover
from .submission import unprovable as unprovable
from .views import acceptance_view as acceptance_view
from .views import specification_view as specification_view
from .views import unit_acceptance_view as unit_acceptance_view
