"""Public evidence of a Mechanical Verification run: its required inventory, its Formal outcome and its error lines,
under the hook names a receipt may show (`foundation.hook_accounting.hook_label`). Pure."""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Optional, Sequence

from ..foundation.hook_accounting import FORMAL_KIND, formal_outcome, hook_label
from ..foundation.vocabulary import HOLDOUT_REDACTED, fold_text
from .runtime_parts.hook_runs import hook_failed_error, hooks_not_run_error, not_run_reason as not_run_reason


def required_inventory(hooks: Any) -> list[dict[str, Any]]:
    """The ``required_hooks`` of the declared ``hooks``, exactly as receipt validation and the fast path judge them: a
    typed hook under its name as written (a padded one stays invalid there), and one without a ``kind`` as the
    ``custom`` hook it runs as, under the trimmed name of its result, so listing it decides nothing."""
    return [{"name": h["name"] if h.get("kind") else str(h["name"]).strip(), "kind": h.get("kind") or "custom",
             "optional": False}
            for h in hooks or [] if isinstance(h, dict) and not h.get("optional", False) and h.get("name")]


def shown_name(name: str) -> str:
    return hook_label(name) or HOLDOUT_REDACTED


def public_error(text: str, hidden: Optional[Sequence[str]], names: Optional[re.Pattern[str]] = None,
                 *, limit: int | None = None) -> str:
    """``text`` folded and barrier-safe, then without the `withheld_names` ``names``: only in this order can neither a
    replaced name hide what redacts the whole text nor a terminal sequence hide a name."""
    from ..trail.reader_text import excerpt
    from .diagnostics import diagnostic
    if names is None:
        return diagnostic(text, hidden, limit)
    return format_error(excerpt(text, hidden, None), names, limit)


def projected_streams(result: Mapping[str, Any], hidden: Optional[Sequence[str]]) -> dict[str, str]:
    """Keep the context of multi-line credentials until after projection, then rank diagnostics."""
    from ..trail.reader_text import excerpt
    return {key: excerpt(str(result[key]), hidden, None) for key in ("stderr", "stdout") if result.get(key)}


def format_error(text: str, names: Optional[re.Pattern[str]], limit: int | None) -> str:
    from ..trail.reader_text import clip
    text = fold_text(text)
    if names is not None:
        text = names.sub(HOLDOUT_REDACTED, text)
    return text if limit is None else clip(text, limit)


def withheld_names(names: Iterable[Any]) -> Optional[re.Pattern[str]]:
    """Matches every path-like hook name (no `hook_label`) of ``names`` in folded text, as written or as `repr` prints
    it: as a whole word, or only between quotes for a name without letters or digits; never a spelling that is also a
    public name of ``names``. ``None`` without one."""
    known = {n.strip() for n in names if isinstance(n, str)}
    raw = {n for n in known if hook_label(n) is None}
    spellings = {fold_text(form) for n in raw for form in (n, repr(n)[1:-1])} - {fold_text(n) for n in known - raw}
    spellings = {form for form in spellings if form.strip()}
    if not spellings:
        return None
    return re.compile("|".join(
        rf"(?<!\w){re.escape(form)}(?!\w)" if re.search(r"\w", form) else rf"(?<=['\"]){re.escape(form)}(?=['\"])"
        for form in sorted(spellings, key=len, reverse=True)))


def declared_names(hooks: Any) -> list[Any]:
    return [h.get("name") for h in hooks or [] if isinstance(h, Mapping)]


def public_check_errors(chk: Mapping[str, Any], hidden: Optional[tuple[str, ...]]) -> list[str]:
    """`check_harness`'s ``errors`` for a public result: its lines naming failed and not-run hooks keep every public
    name and show the others as `HOLDOUT_REDACTED`, so one restricted name never blanks the whole line."""
    ran = chk.get("hook_results") or {}
    failed, skipped = ran.get("failed_required") or [], ran.get("skipped") or []
    shown = {hook_failed_error(name): hook_failed_error(shown_name(name)) for name in failed}
    shown[hooks_not_run_error(skipped)] = hooks_not_run_error([shown_name(name) for name in skipped])
    names = withheld_names(declared_names(chk.get("hooks")))
    return [public_error(shown.get(str(e), str(e)), hidden, names) for e in chk.get("errors") or []]


_HOOK_LISTS = ("required_hooks", "hook_results", "optional_hook_results")
_NAMING_FIELDS = (*_HOOK_LISTS, "journey_results", "public_errors", "formal_spec", "gate_loosening")
_QUOTED = r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*\""""
_NAMED_HOOK_RE = re.compile(
    rf"\b(?:hook|formal_spec) ({_QUOTED})|\bnot run after the failed batch: ((?:{_QUOTED})(?:, (?:{_QUOTED}))*)")


def _quoted_names(line: str) -> list[str]:
    """The hook names this package's own error lines and findings quote (`repr`, or plain between quotes)."""
    found = [q for one, many in _NAMED_HOOK_RE.findall(line) for q in ([one] if one else re.findall(_QUOTED, many))]
    return [form for q in found for form in (q[1:-1], re.sub(r"\\(.)", r"\1", q[1:-1]))]


def public_receipt(evidence: Mapping[str, Any]) -> dict[str, Any]:
    """A recorded Mechanical Verification ``evidence`` as a read shows it: no path-like hook name in its hook and
    journey entries nor in its diagnostics, which older writers left there. The stored row is never changed."""
    def entries(holder: Any, key: str) -> list[Any]:
        value = holder.get(key) if isinstance(holder, Mapping) else None
        return value if isinstance(value, list) else []

    formal, gate = evidence.get("formal_spec"), evidence.get("gate_loosening")
    hooks = [e for key in _HOOK_LISTS for e in entries(evidence, key)]
    journeys = [*entries(evidence, "journey_results"), *entries(gate, "loosened_journeys")]
    lines = [*entries(evidence, "public_errors"), *entries(formal, "errors"), *entries(gate, "findings")]
    names = withheld_names([*declared_names(hooks), *(j.get("hook") for j in journeys if isinstance(j, Mapping)),
                            *(name for line in lines if isinstance(line, str) for name in _quoted_names(line))])
    if names is None:
        return dict(evidence)

    def clean(value: Any) -> Any:
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, Mapping):
            return {k: None if k == "name" and isinstance(v, str) and hook_label(v.strip()) is None else clean(v)
                    for k, v in value.items()}
        return public_error(value, (), names) if isinstance(value, str) else value

    return {k: clean(v) if k in _NAMING_FIELDS else v for k, v in evidence.items()}


def formal_evidence(chk: Mapping[str, Any], in_sync: bool, hidden: Optional[tuple[str, ...]]) -> dict[str, Any]:
    """The receipt's ``formal_spec`` block: `formal_outcome` of what each `formal_spec` hook of this run did (never of
    synchronization alone), failed whenever the specs are not ``in_sync``; ``duration_s`` totals those that ran."""
    formal, ran = chk.get("formal_invariants") or {}, chk.get("hook_results") or {}
    results = [r for r in ran.get("results") or [] if isinstance(r, dict) and r.get("kind") == FORMAL_KIND]
    states = {**dict.fromkeys(ran.get("skipped") or [], "skipped"),
              **{r.get("name"): "pass" if r.get("ok") is True else "fail" for r in results}}
    hooks = [(h.get("optional") is True, states.get(str(h.get("name") or "").strip()))
             for h in chk.get("hooks") or [] if isinstance(h, dict) and h.get("kind") == FORMAL_KIND]
    durations = [r["duration_s"] for r in results if type(r.get("duration_s")) in (int, float)]
    return {"status": formal_outcome(hooks) if in_sync else "fail", "in_sync": in_sync,
            "checked": bool(formal.get("checked")), "hook_count": len(hooks),
            "stale_count": len(formal.get("stale_formal_specs") or []),
            "errors": [public_error(str(e), hidden) for e in formal.get("errors") or []],
            **({"duration_s": round(sum(durations), 3)} if durations else {})}
