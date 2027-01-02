"""`definition.json` bytes to a checked `Definition`: a closed shape at every level, exact types and no repair."""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable
from typing import Any, NoReturn, Optional, TypeVar

from ...foundation.run_files import document_text
from ...foundation.validators import UNIT_SLUG_RE, no_duplicate_keys
from ...foundation.vocabulary import WITHHELD_BARRIER, fold_text, for_record, is_utf8_text
from .model import (
    FORGE_OUTCOMES, LOCAL, SCHEMA_VERSION, Criterion, Definition, DefinitionRefused, Scope, Unit, UnitScope, UseCase,
    WorkstreamScope,
)
from .rules import check_definition

T = TypeVar("T")
_FIELDS = ("schema_version", "title", "has_ui", "units", "criteria", "non_goals", "approach")
_MODE_FIELDS = ("regression", "gap_analysis", "synthesis")
_TEXT_CONTROLS = frozenset("\t\n\r")
_BREAKING = ("Cc", "Zl", "Zp")  # controls and the Unicode line and paragraph separators


def _constant(_: str) -> NoReturn:
    raise ValueError("not a JSON number")


def decode_definition(raw: bytes) -> Definition:
    """The one definition ``raw`` declares; `DefinitionRefused` for anything else."""
    try:
        text = document_text(raw)
    except ValueError as exc:  # a fixed predicate
        raise DefinitionRefused(f"definition_unreadable: the definition {exc}.") from None
    try:
        value = json.loads(text, object_pairs_hook=no_duplicate_keys, parse_constant=_constant)
    except (ValueError, RecursionError):
        raise DefinitionRefused("definition_json: the definition is not one JSON object with each member named once and "
                                "standard numbers only.") from None
    definition = _definition(value)
    check_definition(definition)
    return definition


def _refuse(at: str, needs: str) -> NoReturn:
    raise DefinitionRefused(f"definition_field: {at} {needs}.")


def _object(value: Any, at: str, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> dict[str, Any]:
    if not isinstance(value, dict):
        _refuse(at, "must be an object")
    missing = [name for name in required if name not in value]
    if missing:
        _refuse(at, f"must declare {', '.join(f'`{name}`' for name in missing)}")
    if value.keys() - {*required, *optional}:
        _refuse(at, "has a field this schema version does not know")
    return value


def _array(value: Any, at: str, item: Callable[[Any, str], T], *, empty: bool = False) -> tuple[T, ...]:
    if not isinstance(value, list) or not (value or empty):
        _refuse(at, "must be an array" if empty else "must be a nonempty array")
    return tuple(item(entry, f"{at}[{i}]") for i, entry in enumerate(value))


def _string(value: Any, at: str, allowed: frozenset[str] = frozenset()) -> str:
    if not is_utf8_text(value) or not fold_text(value).strip():
        _refuse(at, "must be a nonblank string of valid Unicode")
    if any(unicodedata.category(ch) in _BREAKING and ch not in allowed for ch in value):
        _refuse(at, "must not hold NUL or another control character" if allowed
                else "must be a single line without control characters")
    if for_record(value) == WITHHELD_BARRIER:
        raise DefinitionRefused(f"definition_references_private_material: {at} refers to private verification material; "
                                "describe the behaviour instead.")
    return value


def _text(value: Any, at: str) -> str:
    return _string(value, at, _TEXT_CONTROLS)


def _case_value(value: Any, at: str) -> str:
    text = _string(value, at)
    if not any(ch.isalnum() for ch in text):
        _refuse(at, "must hold a letter or digit")
    return text


def _slug(value: Any, at: str) -> str:
    slug = _string(value, at)
    if not UNIT_SLUG_RE.fullmatch(slug):
        _refuse(at, "must be a lowercase kebab-case ID of at most 64 characters")
    return slug


def _slugs(value: Any, at: str, *, empty: bool = False) -> frozenset[str]:
    slugs = _array(value, at, _slug, empty=empty)
    if len(set(slugs)) != len(slugs):
        _refuse(at, "names an ID twice")
    return frozenset(slugs)


def _unit(value: Any, at: str) -> Unit:
    fields = _object(value, at, ("id", "title", "depends_on"))
    return Unit(_slug(fields["id"], f"{at}.id"), _string(fields["title"], f"{at}.title"),
                _slugs(fields["depends_on"], f"{at}.depends_on", empty=True))


def _scope(value: Any, at: str) -> Scope:
    if not isinstance(value, dict) or value.keys() not in ({"units"}, {"workstream"}):
        _refuse(at, "must declare exactly one of `units` or `workstream`; clarify who owns the criterion")
    if "units" in value:
        return UnitScope(_slugs(value["units"], f"{at}.units"))
    if value["workstream"] is not True:
        _refuse(f"{at}.workstream", "must be true")
    return WorkstreamScope()


def _case(value: Any, at: str) -> UseCase:
    fields = _object(value, at, ("start", "action", "expected"))
    return UseCase(*(_case_value(fields[name], f"{at}.{name}") for name in ("start", "action", "expected")))


def _criterion(value: Any, at: str) -> Criterion:
    fields = _object(value, at, ("id", "kind", "outcome", "scope", "cases", "checks"))
    kind = _string(fields["kind"], f"{at}.kind")
    if kind != LOCAL and kind not in FORGE_OUTCOMES:
        _refuse(f"{at}.kind", f"must be one of {', '.join(f'`{known}`' for known in (LOCAL, *FORGE_OUTCOMES))}")
    outcome = _string(fields["outcome"], f"{at}.outcome")
    if kind != LOCAL and outcome != FORGE_OUTCOMES[kind]:
        _refuse(f"{at}.outcome", f"must be exactly \"{FORGE_OUTCOMES[kind]}\" for this kind")
    return Criterion(_slug(fields["id"], f"{at}.id"), kind, outcome, _scope(fields["scope"], f"{at}.scope"),
                     _array(fields["cases"], f"{at}.cases", _case), _array(fields["checks"], f"{at}.checks", _string))


def _definition(value: Any) -> Definition:
    fields = _object(value, "the definition", _FIELDS, _MODE_FIELDS)
    version = fields["schema_version"]
    if type(version) is not int or version != SCHEMA_VERSION:
        _refuse("schema_version", f"must be the integer {SCHEMA_VERSION}")
    if not isinstance(fields["has_ui"], bool):
        _refuse("has_ui", "must be true or false")
    modes: dict[str, Optional[str]] = {name: _text(fields[name], name) for name in _MODE_FIELDS if name in fields}
    return Definition(title=_string(fields["title"], "title"), has_ui=fields["has_ui"],
                      units=_array(fields["units"], "units", _unit),
                      criteria=_array(fields["criteria"], "criteria", _criterion),
                      non_goals=_array(fields["non_goals"], "non_goals", _string),
                      approach=_text(fields["approach"], "approach"), **modes)
