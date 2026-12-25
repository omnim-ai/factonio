"""The owner's feedback on a plan, checked before anything is recorded (Domain Operations): it goes to Define exactly as
given, so it must be plain visible text (`verification.plan_review.feedback_failure`) that names no private scenario."""

from __future__ import annotations

from typing import Any

from ..arena.arena.manifests import runs_root
from ..foundation.run_files import scan_scenarios
from ..foundation.validators import safe_workstream_dirname
from ..verification.define_outputs import references_scenarios
from ..verification.plan_review import PlanRefused, PlanUnavailable, feedback_failure


def require_feedback(workstream: str, why: Any) -> None:
    """`PlanRefused` unless ``why`` can go to Define exactly as given and names no hidden scenario; `PlanUnavailable`
    when that cannot be checked."""
    failure = feedback_failure(why)
    if failure is None:
        scenarios = runs_root() / safe_workstream_dirname(workstream) / "holdout"
        try:
            hidden = references_scenarios(why, scenarios, scan_scenarios(scenarios))
        except OSError:
            raise PlanUnavailable("The feedback could not be checked against private verification material. Nothing was "
                                  "recorded.") from None
        failure = "--why must not name private verification material." if hidden else None
    if failure is not None:
        raise PlanRefused(f"{failure} Nothing was recorded.")
