"""Public evidence of a Mechanical Verification run: its required inventory, its Formal outcome and its error lines,
under the hook names a receipt may show (`foundation.hook_accounting.hook_label`). Pure."""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from ..foundation.hook_accounting import FORMAL_KIND, formal_outcome, hook_label
from ..foundation.vocabulary import HOLDOUT_REDACTED, fold_text, redact_holdout_text
from .runtime_parts.hook_runs import hook_failed_error, hooks_not_run_error


def required_inventory(hooks: Any) -> list[dict[str, Any]]:
    """The ``required_hooks`` of the declared ``hooks``, named and typed as they run (`validate_hooks`: a trimmed
    name, ``custom`` without a kind)."""
    return [{"name": str(h["name"]).strip(), "kind": h.get("kind") or "custom", "optional": False}
            for h in hooks or [] if isinstance(h, dict) and not h.get("optional", False) and h.get("name")]


def shown_name(name: str) -> str:
    return hook_label(name) or HOLDOUT_REDACTED


def public_error(text: str, hidden: tuple[str, ...]) -> str:
    for secret in hidden:
        text = text.replace(secret, "[scenario-dir]")
    return redact_holdout_text(text)


def withheld_names(hooks: Any) -> Optional[re.Pattern[str]]:
    """Matches every path-like name (no `hook_label`) of ``hooks`` in public text, as written, as `repr` prints it and
    as `fold_text` leaves it: as a whole word, or only between quotes for a name without letters or digits. ``None``
    without one."""
    names = [str(h["name"]).strip() for h in hooks or [] if isinstance(h, dict) and h.get("name")]
    raw = [n for n in names if hook_label(n) is None]
    spellings = {form for n in raw for text in (n, repr(n)[1:-1]) for form in (text, fold_text(text)) if form.strip()}
    if not spellings:
        return None
    return re.compile("|".join(
        rf"(?<!\w){re.escape(form)}(?!\w)" if re.search(r"\w", form) else rf"(?<=['\"]){re.escape(form)}(?=['\"])"
        for form in sorted(spellings, key=len, reverse=True)))


def withhold_names(text: str, names: Optional[re.Pattern[str]]) -> str:
    return text if names is None else names.sub(HOLDOUT_REDACTED, text)


def public_check_errors(chk: Mapping[str, Any], hidden: tuple[str, ...]) -> list[str]:
    """`check_harness`'s ``errors`` for a public result: its lines naming failed and not-run hooks keep every public
    name and show the others as `HOLDOUT_REDACTED`, so one restricted name never blanks the whole line."""
    ran = chk.get("hook_results") or {}
    failed, skipped = ran.get("failed_required") or [], ran.get("skipped") or []
    shown = {hook_failed_error(name): hook_failed_error(shown_name(name)) for name in failed}
    shown[hooks_not_run_error(skipped)] = hooks_not_run_error([shown_name(name) for name in skipped])
    names = withheld_names(chk.get("hooks"))
    return [public_error(withhold_names(shown.get(str(e), str(e)), names), hidden) for e in chk.get("errors") or []]


def formal_evidence(chk: Mapping[str, Any], in_sync: bool, hidden: tuple[str, ...]) -> dict[str, Any]:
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
