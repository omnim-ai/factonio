"""Blind A/B packets: transcript sanitization and candidate normalization."""

from __future__ import annotations

import hashlib
import json
import re
from contextvars import ContextVar
from pathlib import PurePosixPath
from typing import Any, Callable, Mapping, Optional

from ..foundation.vocabulary import ROUTER_PROVIDERS as _ROUTER_PROVIDERS, VENDOR_ALIASES as _VENDOR_ALIASES


SLOTS: tuple[str, str] = ("X", "Y")

# --- Sanitization -----------------------------------------------------------------------

# Aliases that are also common English / Factonio words are only redacted in a model-id
# shape (`phi-4`, `command-r`, `hermes-3`) or as a `vendor/` path prefix.
_AMBIGUOUS_ALIASES = frozenset({"command", "hermes", "meta", "nova", "phi", "palm", "azure", "nous"})
_AMBIGUOUS_ROUTERS = frozenset({"together", "custom", "vertex", "nvidia", "vercel"})
_TAIL = r"(?:[-_.:@/][A-Za-z0-9](?:[\w.:@/+-]*[A-Za-z0-9])?)?"
# JSON-serialized transcripts carry newlines/tabs as the two characters `\n` / `\t`, so a
# token right after one of those escapes still starts a word.
_ESC_LEFT = r"(?<=\\[nrt])"
_LEFT = r"(?:(?<![A-Za-z0-9_])|" + _ESC_LEFT + ")"
_WORD_LEFT = r"(?:(?<![\w])|" + _ESC_LEFT + ")"
_RIGHT = r"(?![A-Za-z0-9_])"


def _alt(words: Any) -> str:
    return "|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True))


_PLAIN_ALIASES = [a for a in _VENDOR_ALIASES if a not in _AMBIGUOUS_ALIASES]
_PLAIN_ROUTERS = [r for r in _ROUTER_PROVIDERS if r not in _AMBIGUOUS_ROUTERS]
_MODEL_RE = re.compile(
    _LEFT
    + "(?:"
    + rf"(?:{_alt(_PLAIN_ROUTERS)}|{_alt(_PLAIN_ALIASES)}){_TAIL}"
    + rf"|(?:{_alt(_AMBIGUOUS_ROUTERS)}|{_alt(_AMBIGUOUS_ALIASES)})/[A-Za-z0-9][\w.:@/+-]*[A-Za-z0-9]"
    + rf"|(?:{_alt(_AMBIGUOUS_ALIASES)})[-_.:]?\d{_TAIL}"
    + rf"|command-r{_TAIL}"
    + ")"
    + _RIGHT,
    re.IGNORECASE,
)
_CARD_RE = re.compile(_LEFT + r"t_[0-9a-f]{6,32}" + _RIGHT)

REDACTION_PLACEHOLDERS = {
    "card_id": "[REDACTED_CARD]",
    "candidate_label": "[REDACTED_LABEL]",
    "model_vendor": "[REDACTED_MODEL]",
}


_LABEL_CONTEXT = (
    "candidate", "option", "variant", "version", "arm", "label", "run", "model", "skill",
    "response", "answer", "submission", "transcript", "agent", "worker", "approach", "solution", "branch",
    "output",
)


def _is_weak_label(label: str) -> bool:
    """Single characters and short numbers are only redacted in label context ("Candidate A")."""
    return len(label) == 1 or (label.isdigit() and len(label) <= 4)


def _short_label_res(labels: list[str]) -> list[re.Pattern[str]]:
    # Bare "A" / "a" is an English article, so a weak label is redacted only after a context
    # word ("Candidate A", "variant: B", "candidate_a"), when quoted/bracketed ("A", (B), [A]),
    # or as a line-leading speaker header ("A: ...", "**B:**").
    alt = _alt(labels)
    context = _WORD_LEFT + r"(?i:" + "|".join(_LABEL_CONTEXT) + r")s?"
    return [
        re.compile(
            r"(?P<pre>" + context + r"[ \t_:#=-]{0,3})(?:" + alt + r")(?![\w])"
            r"|(?P<q>(?<=[\"'`(\[]))(?:" + alt + r")(?=[\"'`)\]])"
        ),
        re.compile(r"(?P<pre>" + context + r"[_-])(?i:" + alt + r")(?![\w])"),
        re.compile(
            r"(?P<pre>(?:^|(?<=[\"'])|(?<=\\n))[ \t]*(?:[#>*-]+[ \t]*)?(?:\*\*)?)(?:" + alt
            + r")(?=(?:\*\*)?[ \t]*:)",
            re.MULTILINE,
        ),
    ]


def transcript_text(payload: Any) -> str:
    if payload is None:
        return ""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, bytes):
        return payload.decode("utf-8", errors="replace")
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False, default=str)


def _fixture(value: Any) -> Any:
    # The standalone, Hermes-free evaluator has no Workstreams or registered checkouts.
    from ..foundation.private_text import for_outside
    return for_outside(value, (), None)


projection: ContextVar[Callable[[Any], Any]] = ContextVar("projection", default=_fixture)


def sanitize_transcript(payload: Any, *, extra_labels: Optional[Any] = None) -> dict[str, Any]:
    """Redact model/provider/vendor names, candidate labels, card ids and home paths.

    ``payload`` may be text or any JSON-serializable transcript structure. Returns
    ``{sanitized_text, redaction_count, redacted_categories, category_counts}``.
    """
    raw = payload.decode("utf-8", errors="replace") if isinstance(payload, bytes) else payload
    text = transcript_text(projection.get()(raw))
    counts: dict[str, int] = {}

    def apply(category: str, pattern: re.Pattern[str], current: str) -> str:
        placeholder = REDACTION_PLACEHOLDERS[category]
        if "pre" in pattern.groupindex:
            out, n = pattern.subn(lambda m: (m.group("pre") or "") + placeholder, current)
        else:
            out, n = pattern.subn(placeholder, current)
        if n:
            counts[category] = counts.get(category, 0) + n
        return out

    text = apply("card_id", _CARD_RE, text)
    labels = sorted({str(x).strip() for x in (extra_labels or []) if x is not None and str(x).strip()})
    long_labels = [x for x in labels if not _is_weak_label(x)]
    short_labels = [x for x in labels if _is_weak_label(x)]
    if long_labels:
        label_re = re.compile(_WORD_LEFT + r"(?:" + _alt(long_labels) + r")(?![\w])", re.IGNORECASE)
        text = apply("candidate_label", label_re, text)
    if short_labels:
        for pattern in _short_label_res(short_labels):
            text = apply("candidate_label", pattern, text)
    text = apply("model_vendor", _MODEL_RE, text)
    return {
        "sanitized_text": text,
        "redaction_count": sum(counts.values()),
        "redacted_categories": sorted(counts),
        "category_counts": dict(sorted(counts.items())),
    }


# --- Blinding ---------------------------------------------------------------------------

PAYLOAD_KEYS = ("transcript", "messages", "events", "text", "content", "output", "skill")
# Keys that name who produced a candidate. Their string values are redacted everywhere and the
# keys never reach the judge packet. `name` / `id` are identity only on a candidate/transcript
# envelope, never on a tool call or message (where they name the tool or the call).
LABEL_KEYS = ("label", "candidate_label", "candidate", "variant", "variant_name", "skill_variant", "run_name",
               "name", "id")
_STRONG_IDENTITY_KEYS = frozenset(
    {"label", "candidate_label", "candidate", "variant", "variant_name", "skill_variant", "run_name",
     "model", "model_name", "model_id", "provider", "provider_name", "vendor", "judge", "judge_model",
     "task_id", "card_id", "worker_session_id", "session_id", "worker_id", "author", "profile", "assignee"}
)
WEAK_IDENTITY_KEYS = frozenset({"name", "id"})
_EVENT_SHAPE_KEYS = frozenset({"tool", "tool_name", "type", "function", "args", "arguments", "input", "role",
                               "command", "parameters", "params", "tool_calls"})


def looks_like_event(obj: Mapping[str, Any]) -> bool:
    return any(k in obj for k in _EVENT_SHAPE_KEYS)


def _identity_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [str(value)]
    if isinstance(value, Mapping):
        return [s for k in ("provider", "model", "name", "label") for s in _identity_strings(value.get(k))]
    return []


def _strip_identity(value: Any, terms: list[str], *, top: bool) -> Any:
    """Drop identity keys (recursively for strong keys, top-level only for `name`/`id`)."""
    if isinstance(value, Mapping):
        weak = top and not looks_like_event(value)
        out: dict[str, Any] = {}
        for k, v in value.items():
            low = str(k).lower()
            if low in _STRONG_IDENTITY_KEYS or (weak and low in WEAK_IDENTITY_KEYS):
                terms.extend(_identity_strings(v))
                continue
            out[k] = _strip_identity(v, terms, top=False)
        return out
    if isinstance(value, list):
        return [_strip_identity(v, terms, top=False) for v in value]
    return value


def normalize_candidate(candidate: Any, default_label: str) -> dict[str, Any]:
    if not isinstance(candidate, Mapping):
        return {"label": default_label, "explicit_label": False, "payload": candidate, "model": None,
                "provider": None, "identity_terms": []}
    label = ""
    for key in LABEL_KEYS:
        if key in WEAK_IDENTITY_KEYS and looks_like_event(candidate):
            continue
        value = candidate.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            label = str(value).strip()
            break
    model = candidate.get("model") or candidate.get("model_name") or candidate.get("model_id")
    provider = candidate.get("provider") or candidate.get("provider_name") or candidate.get("vendor")
    if isinstance(model, Mapping):
        provider = provider or model.get("provider")
        model = model.get("model")
    terms: list[str] = []
    envelope = _strip_identity(candidate, terms, top=True)
    primary_key = next((k for k in PAYLOAD_KEYS if k in envelope), None)
    if primary_key is None or looks_like_event(envelope):
        payload: Any = envelope
    else:
        primary = envelope[primary_key]
        if isinstance(primary, Mapping):
            primary = _strip_identity(primary, terms, top=True)
        if primary_key == "messages":
            primary = {"messages": primary}
        # Substantive structured completion fields (verdict, findings, scenarios_run, ...) that sit
        # beside the transcript are kept for the judge and the rubric; they are never actions.
        completion = {k: v for k, v in envelope.items() if k != primary_key}
        payload = {"transcript": primary, "completion": completion} if completion else primary
    return {
        "label": label or default_label,
        "explicit_label": bool(label),
        "payload": payload,
        "model": str(model).strip() if model else None,
        "provider": str(provider).strip() if provider else None,
        "identity_terms": sorted({t for t in terms if t}),
    }


DEFAULT_LABELS = ("A", "B")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _redaction_terms(cands: list[dict[str, Any]]) -> list[str]:
    # The default slot names are always identities, even when no label metadata was supplied.
    terms: list[str] = list(DEFAULT_LABELS)
    for c in cands:
        if c["explicit_label"]:
            terms.append(c["label"])
            stem = PurePosixPath(c["label"]).stem
            if stem and stem != c["label"]:
                terms.append(stem)
        for key in ("model", "provider"):
            if c.get(key):
                terms.append(c[key])
        terms.extend(c.get("identity_terms") or [])
    return terms


def blind_candidate(cands: list[dict[str, Any]], seed: Any) -> dict[str, Any]:
    terms = _redaction_terms(cands)
    sanitized = [sanitize_transcript(c["payload"], extra_labels=terms) for c in cands]
    raw = [_sha256(s["sanitized_text"]) for s in sanitized]
    digests = sorted(raw)
    seed_str = str(seed) if seed is not None and str(seed).strip() else _sha256("\n".join(digests))[:16]
    # Canonical content order first, so swapping the arguments never changes the assignment.
    canonical = (0, 1) if raw[0] <= raw[1] else (1, 0)
    flip = int(_sha256(f"factonio-blind-ab:{seed_str}"), 16) & 1
    order = (canonical[1], canonical[0]) if flip else canonical
    key = {slot: cands[i]["label"] for slot, i in zip(SLOTS, order, strict=True)}
    pair_id = "bp_" + _sha256(f"{seed_str}:{':'.join(digests)}")[:12]
    candidates = {
        slot: {"name": f"Candidate {slot}", **sanitized[i]} for slot, i in zip(SLOTS, order, strict=True)
    }
    key_digest = _sha256(json.dumps({"pair_id": pair_id, "key": key}, sort_keys=True))
    return {
        "pair_id": pair_id,
        "seed": seed_str,
        "candidates": candidates,
        "key": key,
        "sealed_key": {"pair_id": pair_id, "key_digest": key_digest, "key": dict(key)},
        "_order": order,
    }


def build_blind_pair(candidate_a: Any, candidate_b: Any, *, seed: Any = None) -> dict[str, Any]:
    """Sanitize two candidates and assign them to ``Candidate X`` / ``Candidate Y``.

    Candidates are text, a transcript structure, or ``{label, model?, provider?, transcript}``.
    The assignment is a pure function of ``seed`` (default: a SHA-256 of both sanitized
    candidates, independent of argument order). ``candidates`` never carries labels; the
    unblinding ``key`` (``{"X": label, "Y": label}``) is returned separately and also as
    ``sealed_key`` with a ``key_digest`` a judge packet can cite without revealing it.
    """
    cands = [normalize_candidate(c, d) for c, d in zip((candidate_a, candidate_b), DEFAULT_LABELS, strict=True)]
    if cands[0]["label"] == cands[1]["label"]:
        raise ValueError(f"candidate labels must differ (both are {cands[0]['label']!r})")
    pair = blind_candidate(cands, seed)
    pair.pop("_order")
    return pair


def blind_packet(pair: Mapping[str, Any]) -> dict[str, Any]:
    """Return the judge-facing view of a blind pair: no unblinding key, only its digest."""
    return {
        "pair_id": pair["pair_id"],
        "key_digest": pair["sealed_key"]["key_digest"],
        "candidates": {slot: pair["candidates"][slot]["sanitized_text"] for slot in SLOTS},
    }
