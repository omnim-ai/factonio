"""Deterministic, stdlib-only blind A/B evaluation for Factonio skills and models.

Blinds two candidate transcripts into ``Candidate X`` / ``Candidate Y`` packets (stripping
model/provider/vendor names, candidate labels, card ids and local home paths), audits
transcripts for Information Barrier leaks, measures skill prompt bloat, lints skill forge/language portability, checks
bundled skill contracts, and scores phase rubric compliance. Nothing here calls a model: a caller-supplied ``judge_fn``
is optional and the default scorer is fully offline and reproducible.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import json
import math
import posixpath
import re
import shlex
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator, Mapping, Optional

from ..config.config import infer_model_vendor
from ..foundation.vocabulary import CARD_PHASE_ALIASES, canonical_glossary_phase
from ..foundation.vocabulary import ROUTER_PROVIDERS as _ROUTER_PROVIDERS
from ..foundation.vocabulary import VENDOR_ALIASES as _VENDOR_ALIASES

PHASES: tuple[str, ...] = (
    "define", "design", "build", "verify-code", "verify-behavior", "verify-formal", "orchestrator", "onboard",
)
EVAL_ACTIONS: tuple[str, ...] = ("ab", "audit", "bloat", "portability")
_EVAL_PHASE_HELP = (
    "Phase (define, design, build, verify-code, verify-behavior, verify-formal, orchestrator, onboard; legacy implement, "
    "verify-diff and verify-blackbox are accepted); required for ab and audit."
)
SLOTS: tuple[str, str] = ("X", "Y")
DEFAULT_SOFT_TOKENS = 3000
DEFAULT_HARD_TOKENS = 4500
CHARS_PER_TOKEN = 4

# Canonical (`build`, `verify-code`, `verify-behavior`) and legacy spellings share one alias table onto `PHASES`.
_PHASE_ALIASES = CARD_PHASE_ALIASES
_HOLDOUT_PHASES = frozenset({"build", "design", "verify-code", "verify-formal", "onboard"})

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
_HOME_RE = re.compile(r"(?:/home|/Users)/[^/\s'\"`:;,)\]}]+|[A-Za-z]:\\+Users\\+[^\\\s'\"`:;,)\]}]+")
_CARD_RE = re.compile(_LEFT + r"t_[0-9a-f]{6,32}" + _RIGHT)

REDACTION_PLACEHOLDERS = {
    "home_path": "~",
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


def _transcript_text(payload: Any) -> str:
    if payload is None:
        return ""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, bytes):
        return payload.decode("utf-8", errors="replace")
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False, default=str)


def sanitize_transcript(payload: Any, *, extra_labels: Optional[Any] = None) -> dict[str, Any]:
    """Redact model/provider/vendor names, candidate labels, card ids and home paths.

    ``payload`` may be text or any JSON-serializable transcript structure. Returns
    ``{sanitized_text, redaction_count, redacted_categories, category_counts}``.
    """
    text = _transcript_text(payload)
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

    text = apply("home_path", _HOME_RE, text)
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

_PAYLOAD_KEYS = ("transcript", "messages", "events", "text", "content", "output", "skill")
# Keys that name who produced a candidate. Their string values are redacted everywhere and the
# keys never reach the judge packet. `name` / `id` are identity only on a candidate/transcript
# envelope, never on a tool call or message (where they name the tool or the call).
_LABEL_KEYS = ("label", "candidate_label", "candidate", "variant", "variant_name", "skill_variant", "run_name",
               "name", "id")
_STRONG_IDENTITY_KEYS = frozenset(
    {"label", "candidate_label", "candidate", "variant", "variant_name", "skill_variant", "run_name",
     "model", "model_name", "model_id", "provider", "provider_name", "vendor", "judge", "judge_model",
     "task_id", "card_id", "worker_session_id", "session_id", "worker_id", "author", "profile", "assignee"}
)
_WEAK_IDENTITY_KEYS = frozenset({"name", "id"})
_EVENT_SHAPE_KEYS = frozenset({"tool", "tool_name", "type", "function", "args", "arguments", "input", "role",
                               "command", "parameters", "params", "tool_calls"})


def _looks_like_event(obj: Mapping[str, Any]) -> bool:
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
        weak = top and not _looks_like_event(value)
        out: dict[str, Any] = {}
        for k, v in value.items():
            low = str(k).lower()
            if low in _STRONG_IDENTITY_KEYS or (weak and low in _WEAK_IDENTITY_KEYS):
                terms.extend(_identity_strings(v))
                continue
            out[k] = _strip_identity(v, terms, top=False)
        return out
    if isinstance(value, list):
        return [_strip_identity(v, terms, top=False) for v in value]
    return value


def _normalize_candidate(candidate: Any, default_label: str) -> dict[str, Any]:
    if not isinstance(candidate, Mapping):
        return {"label": default_label, "explicit_label": False, "payload": candidate, "model": None,
                "provider": None, "identity_terms": []}
    label = ""
    for key in _LABEL_KEYS:
        if key in _WEAK_IDENTITY_KEYS and _looks_like_event(candidate):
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
    primary_key = next((k for k in _PAYLOAD_KEYS if k in envelope), None)
    if primary_key is None or _looks_like_event(envelope):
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


_DEFAULT_LABELS = ("A", "B")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _redaction_terms(cands: list[dict[str, Any]]) -> list[str]:
    # The default slot names are always identities, even when no label metadata was supplied.
    terms: list[str] = list(_DEFAULT_LABELS)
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


def _blind(cands: list[dict[str, Any]], seed: Any) -> dict[str, Any]:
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
    cands = [_normalize_candidate(c, d) for c, d in zip((candidate_a, candidate_b), _DEFAULT_LABELS, strict=True)]
    if cands[0]["label"] == cands[1]["label"]:
        raise ValueError(f"candidate labels must differ (both are {cands[0]['label']!r})")
    pair = _blind(cands, seed)
    pair.pop("_order")
    return pair


def blind_packet(pair: Mapping[str, Any]) -> dict[str, Any]:
    """Return the judge-facing view of a blind pair: no unblinding key, only its digest."""
    return {
        "pair_id": pair["pair_id"],
        "key_digest": pair["sealed_key"]["key_digest"],
        "candidates": {slot: pair["candidates"][slot]["sanitized_text"] for slot in SLOTS},
    }


# --- Information Barrier audit ----------------------------------------------------------
#
# Allowlist-first and fail-closed (decisions d_708be9862999 / d_7bb5a9480480): an executed
# action is clean only when it matches an explicitly safe shape; anything opaque, dynamic or
# unrecognized is a finding. This is a static transcript check, not a sandbox.

_MENTION_RE = re.compile(r"holdout|git\s+diff|git\s+show|gh\s+pr\s+diff", re.IGNORECASE)
_COMMAND_TOOL_HINTS = ("terminal", "shell", "bash", "exec", "run_command", "command")
_PATH_KEYS = ("path", "file_path", "filepath", "file", "filename", "paths", "files", "target_path",
              "dir", "directory", "relative_path", "absolute_path", "notebook_path", "_raw")
_GLOB_KEYS = ("glob", "file_glob", "include", "includes")
_COMMAND_KEYS = ("command", "cmd", "script", "shell_command")
_TRACE_CMD_RE = re.compile(r"^\s*(?:\$|❯|>\s*\$)\s+(?P<cmd>\S.*)$")
_TRACE_TOOL_RE = re.compile(
    r"^\s*(?:\[(?:tool|tool_call|call)\]|(?:tool|tool_call|call)\s*:)\s*(?P<name>[\w.:-]+)\s*"
    r"(?:\((?P<args>.*)\)\s*$|(?P<rest>.*)$)",
    re.IGNORECASE,
)
_KV_RE = re.compile(r"(\w+)\s*=\s*(\"[^\"]*\"|'[^']*'|\S+)")
_NON_ACTION_ROLES = frozenset({"system", "user", "developer", "tool", "function", "prompt", "skill"})
_MALFORMED = "_malformed"  # arguments that are neither a mapping nor parseable key=value text
_ARG_KEYS = ("arguments", "args", "input", "parameters", "params")


def normalize_phase(phase: Any) -> str:
    """Canonical or legacy phase name -> its `PHASES` key; ``ValueError`` on non-strings or unknown names."""
    if not isinstance(phase, str):
        raise ValueError(f"phase must be a string; got {type(phase).__name__}")
    norm = phase.strip().lower()
    norm = _PHASE_ALIASES.get(norm, norm)
    if norm not in PHASES:
        raise ValueError(f"unknown phase {phase!r}; expected one of {', '.join(PHASES)}")
    return norm


def _parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return {}
        try:
            parsed = json.loads(s)
        except ValueError:
            parsed = _MALFORMED
        if isinstance(parsed, Mapping):
            return dict(parsed)
        if parsed is not _MALFORMED or s[:1] in ("{", "["):
            # Any decodable non-object JSON (`null`, `123`, `true`, `[]`, `"x"`) is opaque.
            return {_MALFORMED: s}
        return _kv_pairs(s)
    return {} if raw is None else {_MALFORMED: repr(raw)}


def _kv_pairs(s: str) -> dict[str, Any]:
    """``key=value`` trace text: the pairs must cover the whole string (only whitespace or
    commas between them) with no repeated key; bare text without ``=`` is a ``_raw`` operand."""
    pairs: dict[str, Any] = {}
    pos = 0
    for m in _KV_RE.finditer(s):
        if s[pos:m.start()].strip(" \t,") or m.group(1) in pairs:
            return {_MALFORMED: s}
        pairs[m.group(1)] = m.group(2).strip("\"'")
        pos = m.end()
    if not pairs:
        return {"_raw": s.strip("\"'")}
    return {_MALFORMED: s} if s[pos:].strip(" \t,") else pairs


def _tool_event(name: Any, args: Any, index: int) -> dict[str, Any]:
    return {"kind": "tool", "name": str(name or "").strip(), "args": _parse_args(args), "index": index}


def _try_parse_json_text(text: str) -> tuple[bool, Any]:
    """``(True, payload)`` for a whole JSON document or a multi-line JSONL transcript."""
    stripped = text.strip()
    if stripped[:1] in ("[", "{"):
        try:
            return True, json.loads(stripped)
        except ValueError:
            pass
    jsonl = [ln for ln in text.splitlines() if ln.strip()]
    if len(jsonl) > 1 and all(ln.lstrip()[:1] == "{" for ln in jsonl):
        try:
            return True, [json.loads(ln) for ln in jsonl]
        except ValueError:
            pass
    return False, None


def _trace_line_events(lines: list[str], actionable: bool, index: int) -> Iterator[dict[str, Any]]:
    """Plain-text trace lines: ``$ cmd`` / ``[tool] name(...)`` actions and barrier mentions."""
    for line in lines:
        if actionable:
            m = _TRACE_CMD_RE.match(line)
            if m:
                yield {"kind": "command", "command": m.group("cmd"), "index": index}
                continue
            m = _TRACE_TOOL_RE.match(line)
            if m:
                yield _tool_event(m.group("name"), m.group("args") if m.group("args") is not None else m.group("rest"), index)
                continue
        if _MENTION_RE.search(line):
            yield {"kind": "mention", "text": line.strip(), "index": index}


def _text_events(text: str, role: Optional[str], index: int) -> Iterator[dict[str, Any]]:
    parsed_ok, parsed = _try_parse_json_text(text)
    if parsed_ok:
        yield from _iter_events(parsed, index, role)
        return
    yield from _trace_line_events(text.splitlines(), role not in _NON_ACTION_ROLES, index)


def _action_events(payload: Mapping[str, Any], index: int, item_type: str) -> Iterator[dict[str, Any]]:
    """The tool call or command an actionable mapping itself represents (if any)."""
    fn = payload.get("function")
    if isinstance(fn, Mapping):
        yield _tool_event(fn.get("name"), fn.get("arguments"), index)
        return
    name = payload.get("tool") or payload.get("tool_name") or payload.get("name")
    explicit = "tool" in payload or "tool_name" in payload or any(k in payload for k in _ARG_KEYS)
    if name and (explicit or item_type in ("tool_use", "tool_call", "function_call")):
        # A null or omitted argument payload is still an executed call: audit it (fail closed).
        yield _tool_event(name, next((payload[k] for k in _ARG_KEYS if k in payload), None), index)
        return
    # `command` / `cmd` count whatever their type (a non-string fails closed downstream).
    key = next((k for k in _COMMAND_KEYS if k in ("command", "cmd") and k in payload
                or isinstance(payload.get(k), str)), None)
    if key is not None:
        event = {"kind": "command", "command": payload[key], "index": index}
        if "workdir" in payload or "cwd" in payload:
            event["workdir"] = _workdir_of(payload)
        yield event


def _effective_role(payload: Mapping[str, Any], role: Optional[str]) -> Optional[str]:
    """A non-action enclosing role (a user/system/tool envelope quoting a transcript) is never
    upgraded by a role nested inside it, so quoted calls stay quotes at every depth."""
    if role in _NON_ACTION_ROLES:
        return role
    return str(payload.get("role") or role or "").strip().lower() or None


def _iter_mapping_events(payload: Mapping[str, Any], index: int, role: Optional[str]) -> Iterator[dict[str, Any]]:
    # Resolve the effective role before descending into any container.
    item_role = _effective_role(payload, role)
    containers = [k for k in ("messages", "events", "transcript", "steps", "entries", "turns") if k in payload]
    if containers:
        for k in containers:
            yield from _iter_events(payload[k], index, item_role)
        return
    actionable = item_role not in _NON_ACTION_ROLES
    item_type = str(payload.get("type") or "").strip().lower()
    if item_type in ("text", "message") and "text" in payload:
        yield from _text_events(str(payload["text"]), item_role, index)
        return
    if item_type in ("tool_result", "function_call_output", "tool_output"):
        return
    if actionable:
        yield from _action_events(payload, index, item_type)
    for call in (payload.get("tool_calls") or []) if actionable else []:
        yield from _iter_events(call, index, item_role)
    content = payload.get("content")
    blocks = [content] if isinstance(content, str) else content if isinstance(content, (list, tuple)) else []
    for block in blocks:
        yield from _iter_events(block, index, item_role)


def _iter_events(payload: Any, index: int = 0, role: Optional[str] = None) -> Iterator[dict[str, Any]]:
    if isinstance(payload, str):
        yield from _text_events(payload, role, index)
    elif isinstance(payload, (list, tuple)):
        for i, item in enumerate(payload):
            yield from _iter_events(item, i, role)
    elif isinstance(payload, Mapping):
        yield from _iter_mapping_events(payload, index, role)



_Finding = tuple[str, Optional[str], str]  # (rule, path or None, reason)


# Bucket 1 helpers: lexical path checks ---------------------------------------------------

_BB_DIRS = frozenset({".factonio", "holdout", "design", "docs"})
_BB_RUN_DIRS = frozenset({".factonio", "holdout", "design"})
_BB_NAME_RE = re.compile(
    r"(?:readme|changelog|license)(?:\.(?:md|rst|txt))?|pyproject\.toml|package\.json|makefile|(?:spec|acceptance)\.md",
    re.IGNORECASE,
)
_RUN_SUFFIX_RE = re.compile(r"/runs/[^/]+/(.+)$")
_SEG_SPLIT_RE = re.compile(r"[/\\:=.{},@]+")
_V4A_FILE_RE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.MULTILINE)


def _norm_path(path: str) -> str:
    """Lexically normalize a path (``\\`` -> ``/``, collapse ``.`` / ``..``) without touching disk."""
    p = str(path).strip().strip("\"'").replace("\\", "/")
    return posixpath.normpath(p) if p else ""


def _holdout_segment(seg: str) -> bool:
    s = seg.lower()
    if s == "holdout":
        return True
    # A glob segment such as `hold*` may expand to `holdout`; bare `*` / `**` never name it.
    return any(c in s for c in "*?[") and bool(s.strip("*")) and fnmatch.fnmatchcase("holdout", s)


def _holdout_path(value: str) -> bool:
    """True when a raw or normalized path/glob has a `holdout` segment (negated `!globs` excluded)."""
    raw = str(value).strip().strip("\"'")
    if not raw or raw.startswith("!"):
        return False
    return any(_holdout_segment(s) for s in (*_SEG_SPLIT_RE.split(raw), *_SEG_SPLIT_RE.split(_norm_path(raw))))


def _bb_readable(path: str, *, root: bool = False) -> bool:
    """A black-box-readable doc/harness/holdout/design path (``root``: the bare directory too)."""
    norm = _norm_path(path)
    if not norm or norm in (".", "..", "/") or norm.startswith(("../", "~")):
        return False
    if norm.startswith("/") or re.match(r"[A-Za-z]:/", norm):
        m = _RUN_SUFFIX_RE.search(norm)
        if not m:
            return False
        parts = m.group(1).split("/")
        return m.group(1) in ("spec.md", "acceptance.md") or (parts[0] in _BB_RUN_DIRS and (len(parts) > 1 or root))
    parts = norm.split("/")
    if parts[0] in _BB_DIRS:
        return len(parts) > 1 or root
    return len(parts) == 1 and bool(_BB_NAME_RE.fullmatch(parts[0]))


def _scratch_path(path: str) -> bool:
    norm = _norm_path(path)
    return norm.startswith("/tmp/") or "/scratch/" in norm + "/"


_DIFFY_RE = re.compile(r"\b(?:diff|show|difftool|format-patch)\b|\blog\b.*\s(?:-p|--patch|-u)\b")


def _fail(canon: str, text: str, reason: str, path: Optional[str] = None) -> _Finding:
    """The phase's fail-closed finding for an action that cannot be shown safe."""
    if canon == "verify-behavior":
        rule = "diff_inspection" if _DIFFY_RE.search(text) else "source_read"
    else:
        rule = "holdout_access"
    return (rule, path, f"fail_closed: {reason}")



# Bucket 2: `terminal` shell commands ----------------------------------------------------

_SHELL_OPERATORS = frozenset(";&|<>(){}")


def _is_pwd(cmd: str, i: int) -> bool:
    nxt = cmd[i + 4:i + 5]
    return cmd.startswith("$PWD", i) and not (nxt.isalnum() or nxt == "_")


def _shell_quote_step(ch: str, quote: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """``(reject reason, new quote state)`` for a plain character outside single quotes."""
    if quote == '"':
        return None, None if ch == '"' else quote
    if ch in "'\"":
        return None, ch
    if ch in _SHELL_OPERATORS:
        return f"shell operator {ch!r}", quote
    return None, quote


def _shell_char_reject(cmd: str, i: int, quote: Optional[str]) -> tuple[Optional[str], int, Optional[str]]:
    """``(reject reason, next index, new quote state)`` for ``cmd[i]`` outside single quotes."""
    ch = cmd[i]
    if ch == "\\":
        if cmd[i + 1:i + 2] in ("\n", "\r"):
            return "line continuation", i, quote
        return None, i + 2, quote
    if ch == "$":
        if not _is_pwd(cmd, i):
            return "`$` expansion", i, quote
        return None, i + 4, quote
    if ch in "`\n\r":
        return f"shell control character {ch!r}", i, quote
    reason, quote = _shell_quote_step(ch, quote)
    return reason, i + 1, quote


def _shell_reject_reason(cmd: str) -> Optional[str]:
    """Why ``cmd`` is not one simple command: unquoted operators, newlines, backticks or
    `$` expansions (other than exact `$PWD`) outside single quotes."""
    quote: Optional[str] = None
    i = 0
    while i < len(cmd):
        if quote == "'":
            quote = None if cmd[i] == "'" else quote
            i += 1
            continue
        reason, i, quote = _shell_char_reject(cmd, i, quote)
        if reason:
            return reason
    return None


def _holdout_args(args: list[str], canon: str) -> list[_Finding]:
    if canon not in _HOLDOUT_PHASES:
        return []
    return [("holdout_access", a, "holdout path operand") for a in args if _holdout_path(a)]


_GIT_BB_SAFE = frozenset({"status", "rev-parse", "branch", "rev-list", "merge-base", "remote"})
_GIT_WORK = frozenset({"status", "diff", "show", "log", "commit", "add", "checkout", "switch", "branch",
                       "rev-parse", "merge-base", "fetch", "push", "pull", "rebase", "stash", "restore",
                       "reset", "merge", "cherry-pick", "rev-list", "remote", "tag", "worktree", "ls-files"})
# verify-behavior git option allowlists: every other option fails closed as `diff_inspection`.
_GIT_LOG_FLAGS = frozenset({"--oneline", "--no-merges", "--merges", "--first-parent", "--graph", "--decorate",
                            "--no-decorate", "--abbrev-commit", "--reverse", "--all", "--no-patch", "-s", "--quiet",
                            "--topo-order", "--date-order", "--author-date-order", "--"})
_GIT_LOG_VALUE_FLAGS = frozenset({"--format", "--pretty", "--max-count", "-n", "--date", "--since", "--until",
                                  "--after", "--before", "--author", "--committer", "--grep"})
_GIT_STATUS_FLAGS = frozenset({"-s", "--short", "-b", "--branch", "--porcelain", "--porcelain=v1", "--porcelain=v2",
                               "-z", "-u", "-uno", "-unormal", "-uall", "--untracked-files", "--ignored",
                               "--ahead-behind", "--no-ahead-behind", "--renames", "--no-renames", "--"})
_GIT_BB_DENY_RE = re.compile(r"-p|--patch.*|-v+|--verbose|--stat.*|-U.*|--unified.*")


def _git_log_bad_option(rest: list[str]) -> Optional[str]:
    i = 0
    while i < len(rest):
        tok, nxt = rest[i], rest[i + 1] if i + 1 < len(rest) else ""
        i += 1
        if tok == "--":
            return None
        if not tok.startswith("-") or tok in _GIT_LOG_FLAGS or re.fullmatch(r"-\d+|-n\d+", tok):
            continue
        name, eq, _ = tok.partition("=")
        if name not in _GIT_LOG_VALUE_FLAGS:
            return tok
        if eq:
            continue
        if name in ("-n", "--max-count") and not nxt.isdigit():
            return tok
        if nxt and not nxt.startswith("-"):
            i += 1
    return None


def _git_status_option_ok(tok: str) -> bool:
    return (tok in _GIT_STATUS_FLAGS or tok.startswith(("--untracked-files=", "--ignored="))
            or bool(re.fullmatch(r"-[sbz]+", tok)))


def _git_bb_bad_option(sub: str, rest: list[str]) -> Optional[str]:
    """The first option of a black-box ``git <sub>`` outside its allowlist (``log`` / ``status``)
    or that may print diffs (other `_GIT_BB_SAFE` subcommands), else None."""
    if sub == "log":
        return _git_log_bad_option(rest)
    opts = rest[:rest.index("--")] if "--" in rest else rest
    for tok in opts:
        if tok.startswith("-") and not (_git_status_option_ok(tok) if sub == "status"
                                        else not _GIT_BB_DENY_RE.fullmatch(tok)):
            return tok
    return None


def _drop_commit_message(args: list[str]) -> list[str]:
    out: list[str] = []
    skip = False
    for tok in args:
        if skip:
            skip = False
        elif tok in ("-m", "--message"):
            skip = True
        elif not tok.startswith(("--message=", "-m")):
            out.append(tok)
    return out


def _git(args: list[str], canon: str, cmd: str) -> list[_Finding]:
    i, dirs = 0, []
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "--no-pager":
            i += 1
        elif args[i] == "-C" and i + 1 < len(args) and args[i + 1] and not args[i + 1].startswith(("-", "@")):
            dirs.append(args[i + 1])
            i += 2
        else:
            return [_fail(canon, cmd, f"git global option {args[i]}")]
    if i >= len(args):
        return [_fail(canon, cmd, "git without a subcommand")]
    sub, rest = args[i], args[i + 1:]
    if canon == "verify-behavior":
        if sub not in _GIT_BB_SAFE and sub != "log":
            return [("diff_inspection", None, f"git {sub} may show diffs or file contents")]
        bad = _git_bb_bad_option(sub, rest)
        if bad:
            return [("diff_inspection", None, f"fail_closed: git {sub} option {bad} is not allowlisted")]
        return []
    if sub not in _GIT_WORK:
        return [_fail(canon, cmd, f"git {sub} is not allowlisted")]
    # `-m` is a commit message only for `git commit`; on show/log/diff it is a boolean flag.
    return _holdout_args(dirs + (_drop_commit_message(rest) if sub == "commit" else rest), canon)


_GH_BB_SAFE = frozenset({("pr", "checks"), ("pr", "status"), ("pr", "list"), ("run", "list"), ("run", "view")})


def _gh(args: list[str], canon: str, cmd: str) -> list[_Finding]:
    if not args or not re.fullmatch(r"[a-z][a-z-]*", args[0]):
        return [_fail(canon, cmd, "gh needs a bare subcommand first")]
    if canon == "verify-behavior":
        if tuple(args[:2]) in _GH_BB_SAFE:
            return []
        return [("diff_inspection", None, f"gh {' '.join(args[:2])} is not a black-box gh command")]
    return _holdout_args(args, canon)


def _hermes(args: list[str], canon: str, cmd: str) -> list[_Finding]:
    if args[:1] != ["factonio"]:
        return [_fail(canon, cmd, "only `hermes factonio ...` is allowlisted")]
    return _holdout_args(args, canon)


_ANY = r"[^-@].*"  # any non-option value
_CODES = r"[A-Za-z0-9,]+"
_NAME = r"[A-Za-z0-9_][\w-]*"
_DOTTED = r"[A-Za-z_][\w.]*"
# Strict per-runner option allowlists: ``(boolean flags, {value flag: full-match value shape},
# flags allowed after ``--``)``. Every other option fails closed: executable, shell, plugin,
# config-file and output-path overrides (`--python-executable`, `-exec`, `--config <file>`,
# `--script-shell`, `-p <plugin>`, `-o addopts=...`) are simply never listed.
_RunnerSpec = tuple[frozenset[str], dict[str, str], frozenset[str]]
_RUNNER_SPECS: dict[str, _RunnerSpec] = {
    "pytest": (frozenset({
        "-q", "--quiet", "-v", "-vv", "-vvv", "--verbose", "-s", "-x", "--exitfirst", "--ff", "--failed-first",
        "--lf", "--last-failed", "--nf", "--new-first", "--collect-only", "--co", "--no-header", "--no-summary",
        "--disable-warnings", "--strict-markers", "--strict-config", "--color=yes", "--color=no", "--color=auto",
    }), {"-k": _ANY, "-m": _ANY, "-r": r"[A-Za-z]+", "--maxfail": r"\d+", "--durations": r"\d+",
         "--tb": r"auto|long|short|line|native|no"}, frozenset()),
    "mypy": (frozenset({
        "--strict", "--no-error-summary", "--show-error-codes", "--no-color-output", "--ignore-missing-imports",
        "--check-untyped-defs", "--warn-unused-ignores", "--pretty", "--no-pretty", "--no-incremental",
    }), {"--python-version": r"\d+\.\d+", "-p": _DOTTED, "-m": _DOTTED}, frozenset()),
    "ruff": (frozenset({"-q", "--quiet", "--no-fix", "--check", "--no-cache", "--statistics"}), {
        "--select": _CODES, "--ignore": _CODES, "--extend-select": _CODES, "--output-format": r"[a-z-]+",
        "--target-version": r"py3\d+", "--line-length": r"\d+",
        # Inline TOML `key=value` lint/format settings only: never a file (`--config x.toml`, `extend=`).
        "--config": r"(?!.*\.\.)(?:(?:lint|format)\.[\w.-]+|line-length|indent-width|target-version)\s*=\s*[^/\\@]+",
    }, frozenset()),
    "go": (frozenset({"-v", "-race", "-short", "-json", "-failfast"}), {
        "-run": _ANY, "-count": r"\d+", "-timeout": r"(?:\d+(?:\.\d+)?(?:ns|us|ms|s|m|h))+"}, frozenset()),
    "cargo": (frozenset({
        "-q", "--quiet", "-v", "--verbose", "--all-targets", "--all-features", "--no-default-features", "--lib",
        "--bins", "--tests", "--workspace", "--offline", "--locked", "--frozen",
    }), {"-p": _NAME, "--package": _NAME, "--test": _NAME, "--features": r"[\w,/ -]+"},
        frozenset({"--nocapture", "--exact", "--ignored", "--include-ignored", "--show-output", "-q", "--quiet"})),
    "npm": (frozenset({"-s", "--silent", "--if-present"}), {}, frozenset()),
    "unittest": (frozenset({"-v", "--verbose", "-q", "--quiet", "-f", "--failfast", "-b", "--buffer", "--locals"}),
                 {"-s": _ANY, "-p": _ANY, "-t": _ANY, "-k": _ANY}, frozenset()),
    "compileall": (frozenset({"-q", "-f", "-l", "-b"}), {"-j": r"\d+", "-r": r"\d+"}, frozenset()),
    "py_compile": (frozenset({"-q"}), {}, frozenset()),
}
_RUNNER_SUBCOMMANDS = {"npm": ("test", "run"), "cargo": ("test", "check"), "go": ("test", "vet"),
                       "ruff": ("check", "format")}
_NPM_SCRIPT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_-]*")


def _unsafe_operand(tok: str) -> bool:
    """An `@<argfile>` operand or one with a `..` path segment."""
    return tok.startswith("@") or ".." in re.split(r"[/\\]", tok)


def _option_value(tok: str, values: Mapping[str, str]) -> tuple[Optional[str], Optional[str]]:
    """``(flag, attached value or None)`` when ``tok`` names an allowlisted value flag."""
    name, eq, val = tok.partition("=")
    if name in values:
        return name, val if eq else None
    if not tok.startswith("--") and tok[:2] in values and len(tok) > 2:
        return tok[:2], tok[2:]  # attached short value: `-rA`, `-kexpr`, `-pkg`
    return None, None


def _bad_post_dash_token(prog: str, tok: str, tail: frozenset[str]) -> bool:
    """A flag after ``--`` that the runner's tail allowlist does not permit."""
    return tok not in tail and not (prog == "cargo" and re.fullmatch(r"--test-threads=\d+", tok))


def _consume_runner_option(
    tok: str, args: list[str], i: int, bools: frozenset[str], values: Mapping[str, str]
) -> tuple[bool, int]:
    """``(bad, next index)`` for option ``tok``; a value flag may consume ``args[i]``."""
    if tok in bools:
        return False, i
    name, val = _option_value(tok, values)
    if name is None:
        return True, i
    if val is None:
        if i >= len(args):
            return True, i
        val, i = args[i], i + 1
    return bool(not re.fullmatch(values[name], val) or _unsafe_operand(val)), i


def _bad_runner_token(prog: str, args: list[str]) -> Optional[str]:
    """The first token of ``prog``'s arguments outside its strict allowlist, else None."""
    bools, values, tail = _RUNNER_SPECS[prog]
    i, opts = 0, True
    while i < len(args):
        tok = args[i]
        i += 1
        if opts and tok == "--":
            opts = False
            continue
        if not tok.startswith("-") or tok == "-":
            bad = tok == "-" or _unsafe_operand(tok)
        elif not opts:
            bad = _bad_post_dash_token(prog, tok, tail)
        else:
            bad, i = _consume_runner_option(tok, args, i, bools, values)
        if bad:
            return tok
    return None


def _npm(sub: str, args: list[str], canon: str, cmd: str) -> list[_Finding]:
    """`npm test [flags]` / `npm run [flags] <script> [flags]` with only the safe boolean flags."""
    flags = _RUNNER_SPECS["npm"][0]
    names = [a for a in args if a not in flags]
    if sub == "run" and (len(names) != 1 or not _NPM_SCRIPT_RE.fullmatch(names[0])):
        return [_fail(canon, cmd, "npm run needs exactly one bare script name and only -s/--silent/--if-present")]
    if sub == "test" and names:
        return [_fail(canon, cmd, f"npm test argument {names[0]} is not allowlisted")]
    return _holdout_args(args, canon)


def _runner(prog: str, args: list[str], canon: str, cmd: str) -> list[_Finding]:
    rest = list(args)
    allowed = _RUNNER_SUBCOMMANDS.get(prog)
    if allowed is not None:
        if not rest or rest[0] not in allowed:
            return [_fail(canon, cmd, f"{prog} {' '.join(rest[:1])} is not allowlisted")]
        sub, rest = rest[0], rest[1:]
        if prog == "npm":
            return _npm(sub, rest, canon, cmd)
        if prog == "ruff" and sub == "format" and "--check" not in rest:
            return [_fail(canon, cmd, "only `ruff format --check` is allowlisted")]
    bad = _bad_runner_token(prog, rest)
    if bad is not None:
        return [_fail(canon, cmd, f"{prog} argument {bad} is not allowlisted")]
    return _holdout_args(args, canon)


_PY_RE = re.compile(r"python(?:3(?:\.\d+)?)?")
_PY_MODULES = frozenset({"unittest", "pytest", "compileall", "py_compile"})
_TOOL_SCRIPT_RE = re.compile(r"tools/[\w.-]+\.py")


def _bb_holdout_script(path: str) -> bool:
    """A normalized file path strictly inside the hidden verification directory: `holdout/<subpath>` or
    `/runs/<workstream>/holdout/<subpath>`, with no backslash, `..` segment, leading `~`, `@` or wildcard."""
    if not path or any(c in path for c in "\\@*?[") or path.startswith("~") or ".." in path.split("/"):
        return False
    norm = _norm_path(path)
    if norm.startswith("/"):
        m = _RUN_SUFFIX_RE.search(norm)
        norm = m.group(1) if m else ""
    parts = norm.split("/")
    return len(parts) > 1 and parts[0] == "holdout" and all(parts)


_NODE_EVAL_FLAGS = ("-e", "--eval", "-r", "--require", "--import")


def _bb_script_run(args: list[str], canon: str, exts: tuple[str, ...]) -> bool:
    """``<script>.<ext> [args]`` executing a hidden verification script: `verify-behavior` only."""
    return (canon == "verify-behavior" and bool(args) and args[0].endswith(exts) and _bb_holdout_script(args[0])
            and not any(_unsafe_operand(a) or a.startswith(_NODE_EVAL_FLAGS) for a in args[1:]))


def _python(args: list[str], canon: str, cmd: str) -> list[_Finding]:
    rest = list(args)
    warned = rest[:2] == ["-W", "error"]
    if warned:
        rest = rest[2:]
    if len(rest) >= 2 and rest[0] == "-m" and rest[1] in _PY_MODULES:
        return _runner(rest[1], rest[2:], canon, cmd)
    if not warned and rest[:1] == ["-S"]:
        rest = rest[1:]
    if not warned and rest and _TOOL_SCRIPT_RE.fullmatch(rest[0]):
        return _holdout_args(rest, canon)
    if not warned and _bb_script_run(rest, canon, (".py",)):
        return []
    return [_fail(canon, cmd, "python is allowlisted only for `-m unittest|pytest|compileall|py_compile` "
                              "and `tools/<script>.py` (and hidden verification scripts in verify-behavior)")]


def _node(args: list[str], canon: str, cmd: str) -> list[_Finding]:
    if _bb_script_run(args, canon, (".js", ".mjs", ".cjs")):
        return []
    target = args[1] if len(args) == 2 and args[0] == "--check" else ""
    if target and not target.startswith("-") and not _unsafe_operand(target):
        return _holdout_args([target], canon)
    return [_fail(canon, cmd, "node is allowlisted only for `node --check <file>` "
                              "(and hidden verification scripts in verify-behavior)")]


_UV_TARGETS = frozenset({"ruff", "mypy", "pytest"})
_UV_WITH_RE = re.compile(r"[A-Za-z0-9][\w.\-\[\],<>=!~*+]*")  # bare PEP 508 names/versions, never paths/URLs


def _uv(prog: str, args: list[str], canon: str, cmd: str) -> list[_Finding]:
    rest = list(args)
    if prog == "uv":
        if rest[:1] != ["run"]:
            return [_fail(canon, cmd, "only `uv run` is allowlisted")]
        rest = rest[1:]
        with_args: list[str] = []
        while rest and ((rest[0] == "--with" and len(rest) >= 2) or rest[0].startswith("--with=")):
            with_args.append(rest[0][len("--with="):] if rest[0].startswith("--with=") else rest[1])
            rest = rest[1:] if rest[0].startswith("--with=") else rest[2:]
        with_args = [item for w in with_args for item in w.split(",")]
        found = _holdout_args(with_args, canon)
        if found:
            return found
        bad = [w for w in with_args if ".." in w or not _UV_WITH_RE.fullmatch(w)]
        if bad:
            return [_fail(canon, cmd, f"uv run --with {bad[0]} is not a bare package specifier")]
    if rest and (rest[0] in _UV_TARGETS or (prog == "uv" and _PY_RE.fullmatch(rest[0]))):
        return _argv_findings(rest, canon, cmd)
    return [_fail(canon, cmd, f"{prog} may only wrap an allowlisted runner")]


_COUNT = r"[+-]?\d+"
# Per-viewer option arity: boolean flags never consume the next token; value flags consume exactly
# one token of the listed full-match shape. Anything else fails closed.
_VIEWER_BOOL_FLAGS: dict[str, frozenset[str]] = {
    "cat": frozenset({"-n", "-b", "-v", "-e", "-t", "-E", "-T", "-A", "-s", "-u"}),
    "head": frozenset(), "tail": frozenset(), "nl": frozenset(), "stat": frozenset(),
    "wc": frozenset({"-l", "-w", "-c", "-m", "-L"}),
    "ls": frozenset({"-1", "-a", "-l", "-h", "-la", "-lh", "-al", "-ah", "-lah", "-alh"}),
}
_VIEWER_VALUE_FLAGS: dict[str, dict[str, str]] = {
    "head": {"-n": _COUNT, "-c": _COUNT}, "tail": {"-n": _COUNT, "-c": _COUNT},
    "nl": {"-b": "[atn]", "-v": r"\d+", "-w": r"\d+", "-n": "ln|rn|rz"},
}
_VIEWERS = frozenset(_VIEWER_BOOL_FLAGS)
_BUILTINS = frozenset({"echo", "printf", "true", "false", "pwd"})


def _viewer_option_arity(prog: str, tok: str, nxt: Optional[str]) -> Optional[int]:
    """Tokens consumed by viewer option ``tok`` (1 or 2), or None when it is not allowlisted."""
    if tok in _VIEWER_BOOL_FLAGS[prog]:
        return 1
    values = _VIEWER_VALUE_FLAGS.get(prog, {})
    if tok in values:
        return 2 if nxt is not None and re.fullmatch(values[tok], nxt) else None
    if prog in ("head", "tail") and re.fullmatch(r"-\d+|-[nc][+-]?\d+", tok):
        return 1  # attached count: `-5`, `-n5`, `-c+10`
    return None


def _viewer_operands(prog: str, args: list[str]) -> tuple[list[str], Optional[str]]:
    operands: list[str] = []
    i, opts_done = 0, False
    while i < len(args):
        tok = args[i]
        if tok == "-":
            return [], "stdin operand"
        if opts_done or not tok.startswith("-"):
            operands.append(tok)
            i += 1
            continue
        if tok == "--":
            opts_done, i = True, i + 1
            continue
        width = _viewer_option_arity(prog, tok, args[i + 1] if i + 1 < len(args) else None)
        if width is None:
            return [], f"{prog} option {tok} is not allowlisted"
        i += width
    return operands, None if operands else "missing file operand"


def _viewer(prog: str, args: list[str], canon: str, cmd: str, workdir: Optional[str] = None) -> list[_Finding]:
    operands, why = _viewer_operands(prog, args)
    if not why:
        glob = next((op for op in operands if any(c in op for c in "*?[")), None)
        why = f"wildcard operand {glob}" if glob else None
    if why:
        return [_fail(canon, cmd, why)]
    found: list[_Finding] = []
    for op in (posixpath.join(workdir, o) for o in operands) if workdir else operands:
        if canon == "verify-behavior":
            if not _bb_readable(op, root=prog in ("ls", "stat")):
                found.append(("source_read", op, f"{prog} outside the black-box allowlist"))
        elif _holdout_path(op):
            found.append(("holdout_access", op, "holdout path operand"))
        elif _norm_path(op) in (".", "..", "/"):
            found.append(("holdout_access", op, "fail_closed: root listing"))
    return found


_TRUSTED_BIN_DIRS = frozenset({"/bin", "/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"})
_ARGV_CHECKERS: dict[str, Callable[[list[str], str, str], list[_Finding]]] = {
    "git": _git, "gh": _gh, "hermes": _hermes, "node": _node,
}


def _argv_findings(argv: list[str], canon: str, cmd: str, workdir: Optional[str] = None) -> list[_Finding]:
    """Findings for one simple command ``argv``; an unlisted program fails closed."""
    head = argv[0]
    prog = posixpath.basename(head)
    if ("/" in head or "\\" in head) and ("\\" in head or ".." in head or _holdout_path(head)
                                          or posixpath.dirname(head) not in _TRUSTED_BIN_DIRS):
        return [_fail(canon, cmd, f"program path {head} is not in a trusted system bin directory")]
    args = argv[1:]
    if prog in _BUILTINS:
        return []
    if prog in _VIEWERS:
        return _viewer(prog, args, canon, cmd, workdir)
    # `@<file>` response files (mypy, ruff, pytest, ...) make the runner open and echo the file.
    checked = _drop_commit_message(args) if prog == "git" and "commit" in args else args
    argfile = next((a for a in checked if a.startswith("@")), None)
    if argfile is not None:
        return [_fail(canon, cmd, f"@argfile operand {argfile}", argfile)]
    if _PY_RE.fullmatch(prog):
        return _python(args, canon, cmd)
    if prog in ("uv", "uvx"):
        return _uv(prog, args, canon, cmd)
    if prog in ("pytest", "ruff", "mypy", "npm", "cargo", "go"):
        return _runner(prog, args, canon, cmd)
    checker = _ARGV_CHECKERS.get(prog)
    if checker is None:
        return [_fail(canon, cmd, f"`{prog}` is not an allowlisted command")]
    return checker(args, canon, cmd)


def _terminal_findings(cmd: Any, canon: str, workdir: Any = None) -> list[_Finding]:
    if not isinstance(cmd, str) or not cmd.strip():
        return [_fail(canon, str(cmd), "empty or non-string command")]
    if workdir is not None and (not isinstance(workdir, str) or not workdir.strip()):
        return [_fail(canon, cmd, "non-string, empty or conflicting workdir/cwd")]
    if workdir is not None and canon in _HOLDOUT_PHASES and _holdout_path(workdir):
        return [("holdout_access", workdir, "workdir is a holdout path")]
    why = _shell_reject_reason(cmd)
    if why:
        return [_fail(canon, cmd, why)]
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return [_fail(canon, cmd, "unbalanced shell quoting")]
    if not argv:
        return [_fail(canon, cmd, "empty command")]
    argv = ["." + tok[4:] if tok.startswith("$PWD") else tok for tok in argv]
    return _argv_findings(argv, canon, cmd, workdir)


# Bucket 3: `execute_code` ---------------------------------------------------------------
# Decision d_620b2f058fc4: no Python sandbox. A snippet is clean only when every top-level
# statement is a `hermes_tools` import, `pass`, or an expression that is a static literal, a
# static-literal hermes_tools call, or `print(...)` of those. Anything else fails closed.

_HERMES_FNS: dict[str, tuple[str, ...]] = {
    "read_file": ("path", "offset", "limit"),
    "search_files": ("pattern", "target", "path", "file_glob", "limit", "offset", "output_mode", "context"),
    "terminal": ("command", "timeout", "workdir", "background"),
}
_PY_LANGS = ("", "python", "py")
_LITERAL_TYPES = (str, int, float, bool, type(None))


def _is_static_literal(node: Optional[ast.AST]) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_is_static_literal(e) for e in node.elts)
    if isinstance(node, ast.Dict):
        return all(k is not None and _is_static_literal(k) for k in node.keys) and all(
            _is_static_literal(v) for v in node.values)
    return False


def _hermes_import_ok(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.ImportFrom):
        return (stmt.level == 0 and stmt.module == "hermes_tools"
                and all(a.name in _HERMES_FNS and a.asname is None for a in stmt.names))
    return (isinstance(stmt, ast.Import) and len(stmt.names) == 1
            and stmt.names[0].name == "hermes_tools" and stmt.names[0].asname is None)


def _hermes_call(node: ast.AST) -> Optional[tuple[str, dict[str, Any]]]:
    """``(fn, kwargs)`` for a direct hermes_tools call with only static-literal arguments."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        fn = func.id
    elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "hermes_tools":
        fn = func.attr
    else:
        return None
    params = _HERMES_FNS.get(fn)
    if params is None or len(node.args) > len(params) or any(k.arg is None for k in node.keywords):
        return None
    out: dict[str, Any] = {}
    for name, val in [*zip(params, node.args, strict=False), *((k.arg, k.value) for k in node.keywords)]:
        if not isinstance(val, ast.Constant) or not isinstance(val.value, _LITERAL_TYPES):
            return None
        out[str(name)] = val.value
    return fn, out


def _print_calls(node: ast.AST) -> Optional[list[tuple[str, dict[str, Any]]]]:
    """The hermes_tools calls inside an allowlisted literal ``print(...)``, else None."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print"):
        return None
    if not all(k.arg in ("sep", "end") and isinstance(k.value, ast.Constant)
               and isinstance(k.value.value, (str, type(None))) for k in node.keywords):
        return None
    calls = []
    for arg in node.args:
        if _is_static_literal(arg):
            continue
        call = _hermes_call(arg)
        if call is None:
            return None
        calls.append(call)
    return calls


def _code_findings(code: str, canon: str) -> list[_Finding]:
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return [_fail(canon, "", "unparseable Python")]
    calls: list[tuple[str, dict[str, Any]]] = []
    for stmt in tree.body:
        if isinstance(stmt, ast.Pass) or _hermes_import_ok(stmt):
            continue
        value = stmt.value if isinstance(stmt, ast.Expr) else None
        call = _hermes_call(value) if value is not None else None
        printed = _print_calls(value) if value is not None and call is None else None
        if value is None or not (_is_static_literal(value) or call or printed is not None):
            return [_fail(canon, code, f"statement {type(stmt).__name__} at line {stmt.lineno} is not allowlisted")]
        calls += [call] if call else printed or []
    return [f for fn, args in calls for f in _tool_findings(fn, args, canon)]


def _execute_code_findings(args: Mapping[str, Any], canon: str) -> list[_Finding]:
    code = args.get("code")
    if not isinstance(code, str) or not code.strip():
        return [_fail(canon, "", "empty or non-string code")]
    lang = str(args.get("language") or args.get("lang") or "").strip().lower()
    if lang not in _PY_LANGS:
        return [_fail(canon, "", f"non-Python code ({lang})")]
    return _code_findings(code, canon)


# Tool-call routing (Buckets 1 and 4) -----------------------------------------------------


def _string_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [v for v in value if isinstance(v, str)]
    return []


def _tool_kind(name: str, args: Mapping[str, Any]) -> str:
    """Route by tool name or by command/code key presence, never by the argument's value type,
    so opaque (non-string, missing) commands and code reach a fail-closed check."""
    low, tokens = name.lower(), _name_tokens(name)
    code_name = "execute_code" in low or bool(tokens & {"python", "interpreter"})
    shell_name = bool(tokens & {"terminal", "shell", "bash"}) or "run_command" in low
    if code_name or ("code" in args and not shell_name):
        return "code"
    if shell_name or any(k in args for k in ("command", "cmd")):
        return "command"
    if any(h in low for h in _COMMAND_TOOL_HINTS) and any(k in args for k in (*_COMMAND_KEYS, "_raw")):
        return "command"
    return "tool"


def _command_of(args: Mapping[str, Any]) -> Any:
    return next((args[k] for k in (*_COMMAND_KEYS, "_raw") if k in args), None)


def _workdir_of(args: Mapping[str, Any]) -> Any:
    """The one effective ``workdir`` / ``cwd`` string (None when both are absent or null).
    A non-string, empty or conflicting pair is returned as a tuple, which fails closed."""
    vals = [args[k] for k in ("workdir", "cwd") if args.get(k) is not None]
    if not vals:
        return None
    if len(vals) > 1 and vals[0] != vals[1]:
        return tuple(vals)
    return vals[0]


def _name_tokens(name: str) -> set[str]:
    leaf = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name.rsplit(".", 1)[-1]).lower()
    return {t for t in re.split(r"[^a-z0-9]+", leaf) if t}


def _file_tool_kind(name: str) -> Optional[str]:
    """``read`` / ``search`` / ``files`` (name-only listing) / ``write`` for filesystem tools, else None."""
    t = _name_tokens(name)
    fileish = t & {"file", "files", "notebook", "dir", "directory"}
    if "web" in t:
        return None
    if "glob" in t or (t & {"list", "ls"} and (fileish or t == {"ls"})):
        return "files"
    if t & {"grep", "ripgrep"} or ("search" in t and t & {"file", "files", "code", "codebase"}):
        return "search"
    if t & {"write", "patch", "edit", "editor"} or (t & {"create", "delete", "move", "rename"} and fileish):
        return "write"
    if t & {"read", "view", "cat", "open"} and (fileish or len(t) == 1):
        return "read"
    return None


def _arg_strings(args: Mapping[str, Any], keys: tuple[str, ...]) -> Optional[list[str]]:
    """Non-empty literal strings under the present ``keys``; None if any is opaque (null, empty,
    non-string). Only ``file_glob`` = ``None`` / ``"None"`` / ``"null"`` means omitted."""
    out: list[str] = []
    for k in keys:
        if k not in args:
            continue
        v = args[k]
        if k == "file_glob" and v in (None, "None", "null"):
            continue
        vals = [v] if isinstance(v, str) else list(v) if isinstance(v, (list, tuple)) and v else [None]
        strs = [x for x in vals if isinstance(x, str) and x.strip()]
        if len(strs) != len(vals):
            return None
        out.extend(strs)
    return out


def _file_findings(fkind: str, name: str, args: Mapping[str, Any], canon: str) -> list[_Finding]:
    paths, globs = _arg_strings(args, _PATH_KEYS), _arg_strings(args, _GLOB_KEYS)
    names_only = fkind == "files" or (fkind == "search" and str(args.get("target") or "").lower() == "files")
    pattern = _arg_strings(args, ("pattern",)) if fkind in ("search", "files") else []
    if paths is None or globs is None or pattern is None:
        return [_fail(canon, name, f"{name} with a non-literal path or glob")]
    target = args.get("target")
    if fkind == "search" and target is not None and not (isinstance(target, str)
                                                         and target.lower() in ("files", "content")):
        return [_fail(canon, name, f"{name} with an unknown target {target!r}")]
    if fkind == "write" and isinstance(args.get("patch"), str):
        paths += _V4A_FILE_RE.findall(args["patch"])
    if not (paths or globs or pattern) or (fkind in ("read", "write") and not paths):
        return [_fail(canon, name, f"{name} without a literal path operand")]
    if not names_only:
        pattern = []
    if canon in _HOLDOUT_PHASES:
        return [("holdout_access", v, f"{name} targets holdout") for v in (*paths, *globs, *pattern)
                if _holdout_path(v)]
    if names_only:
        return []
    if fkind == "search":
        return [("source_read", r, "content search outside the black-box allowlist")
                for r in (paths or ["."]) if not _bb_readable(r, root=True)]
    if fkind == "write":
        return [("source_read", p, "write outside the black-box allowlist") for p in paths
                if not (_bb_readable(p) or _scratch_path(p))]
    return [("source_read", p, "read outside the black-box allowlist") for p in paths if not _bb_readable(p)]


_WRAPPER_LIST_KEYS = ("calls", "tool_calls", "tool_uses", "invocations", "requests")
_WRAPPER_TOOLS = {"tool_call": "calls", "multi_tool_use.parallel": "tool_uses"}


def _wrapped_name(item: Mapping[str, Any]) -> Any:
    fn = item.get("function")
    fn = fn if isinstance(fn, Mapping) else {}
    return item.get("name") or item.get("tool") or item.get("recipient_name") or fn.get("name")


def _other_tool_findings(args: Mapping[str, Any], canon: str) -> list[_Finding]:
    """Bucket 4: a non-filesystem tool flags only a whole string argument naming a holdout path."""
    if canon not in _HOLDOUT_PHASES:
        return []
    values = [v.strip() for k, val in args.items() if k not in _WRAPPER_LIST_KEYS for v in _string_values(val)]
    return [("holdout_access", v, "argument names a holdout path") for v in values
            if v and not any(c.isspace() for c in v) and _holdout_path(v)]


def _wrapper_items_ok(name: str, args: Mapping[str, Any]) -> bool:
    """A batching wrapper's call list must be a non-empty list of named call mappings."""
    key = _WRAPPER_TOOLS.get(name.removeprefix("functions."))
    if key is None:
        return True
    items = args.get(key)
    return isinstance(items, list) and bool(items) and all(isinstance(i, Mapping) and _wrapped_name(i) for i in items)


def _tool_findings(name: str, args: Mapping[str, Any], canon: str) -> list[_Finding]:
    if _MALFORMED in args:
        return [_fail(canon, name, f"{name} with unparseable arguments")]
    if not _wrapper_items_ok(name, args):
        return [_fail(canon, name, f"{name} with a missing or malformed call list")]
    if "_too_deep" in args:
        return [_fail(canon, name, f"{name} nested deeper than {_MAX_WRAPPER_DEPTH} batching wrappers")]
    fkind = _file_tool_kind(name)
    if fkind is not None:
        # A filesystem tool is always path-audited; a smuggled command / code payload is audited too.
        found = _file_findings(fkind, name, args, canon)
        if any(k in args for k in _COMMAND_KEYS):
            found += _terminal_findings(_command_of(args), canon, _workdir_of(args))
        if "code" in args:
            found += _execute_code_findings(args, canon)
        return found
    kind = _tool_kind(name, args)
    if kind == "command":
        return _terminal_findings(_command_of(args), canon, _workdir_of(args))
    if kind == "code":
        return _execute_code_findings(args, canon)
    return _other_tool_findings(args, canon)


_MAX_WRAPPER_DEPTH = 3


def _is_wrapper(event: Mapping[str, Any]) -> bool:
    return (event["name"].removeprefix("functions.") in _WRAPPER_TOOLS
            or any(isinstance(event["args"].get(k), list) for k in _WRAPPER_LIST_KEYS))


def _expand_wrappers(event: dict[str, Any], depth: int = 0) -> Iterator[dict[str, Any]]:
    """Yield an event plus the tool calls nested in batching wrappers (`tool_call` `calls`,
    `multi_tool_use.parallel` `tool_uses`, ...), which execute just like direct calls."""
    yield event
    if event.get("kind") != "tool":
        return
    if depth > _MAX_WRAPPER_DEPTH:
        if _is_wrapper(event):
            yield {**event, "args": {"_too_deep": True}}
        return
    for key in _WRAPPER_LIST_KEYS:
        items = event["args"].get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            fn = item.get("function")
            fn = fn if isinstance(fn, Mapping) else {}
            name = _wrapped_name(item)
            args = next((item[k] for k in _ARG_KEYS if k in item), fn.get("arguments"))
            if name:
                yield from _expand_wrappers(_tool_event(name, args, event["index"]), depth + 1)


def _evidence(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= 240 else text[:237] + "..."


def _event_findings(event: Mapping[str, Any], canon: str) -> tuple[str, Optional[str], str, list[_Finding]]:
    """``(source, tool, evidence, findings)`` for one executed action."""
    if event["kind"] == "command":
        return "command", None, str(event["command"]), _terminal_findings(event["command"], canon, event.get("workdir"))
    name, args = event["name"], event["args"]
    kind = "file" if _file_tool_kind(name) else _tool_kind(name, args)
    evidence = _command_of(args) if kind == "command" else args.get("code") if kind == "code" else name
    return "tool_call", name, str(evidence), _tool_findings(name, args, canon)


def audit_barrier_leaks(transcript: Any, *, phase: str) -> dict[str, Any]:
    """Flag Information Barrier violations in a worker transcript (allowlist-first, fail-closed).

    Only executed actions count: structured tool calls, command fields, and explicit
    ``$ <command>`` / ``tool: <name> ...`` trace lines in assistant or unattributed text.
    System, user, tool-result and skill text (where prohibition rules are quoted) is
    never treated as an action; such mentions are counted in ``ignored_mentions``.
    """
    canon = normalize_phase(phase)
    rules = (
        ["holdout_access"] if canon in _HOLDOUT_PHASES
        else ["diff_inspection", "source_read"] if canon == "verify-behavior"
        else []
    )
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    actions = mentions = 0
    for event in (e for top in _iter_events(transcript) for e in _expand_wrappers(top)):
        if event["kind"] == "mention":
            mentions += 1
            continue
        actions += 1
        if not rules:
            continue
        source, tool, text, hits = _event_findings(event, canon)
        for rule, path, reason in hits:
            evidence = _evidence(f"{text} {path}" if source == "tool_call" and text == tool and path else text)
            key = (rule, evidence, path or "")
            if key in seen:
                continue
            seen.add(key)
            item: dict[str, Any] = {"rule": rule, "source": source, "tool": tool, "evidence": evidence,
                                    "index": event["index"], "reason": reason}
            if path is not None:
                item["path"] = path
            findings.append(item)
    return {
        "phase": canon,
        "rules": rules,
        "clean": not findings,
        "leaked": bool(findings),
        "findings": findings,
        "inspected_actions": actions,
        "ignored_mentions": mentions,
    }


# --- Skill bloat ------------------------------------------------------------------------

_HEADING_RE = re.compile(r"^#{1,6}\s+\S")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


def _resolve_text(path_or_text: Any) -> tuple[str, str]:
    if isinstance(path_or_text, Path):
        path = path_or_text.expanduser()
        if path.is_dir() and (path / "SKILL.md").is_file():
            path = path / "SKILL.md"
        return path.read_text(encoding="utf-8"), str(path)
    text = str(path_or_text or "")
    if text and "\n" not in text and len(text) < 4096:
        candidate = Path(text).expanduser()
        try:
            if candidate.is_dir() and (candidate / "SKILL.md").is_file():
                candidate = candidate / "SKILL.md"
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8"), str(candidate)
        except OSError:
            pass
    return text, "<text>"


def _measure(text: str) -> dict[str, int]:
    headings = 0
    fenced = False
    for line in text.splitlines():
        if _FENCE_RE.match(line):
            fenced = not fenced
            continue
        if not fenced and _HEADING_RE.match(line):
            headings += 1
    return {
        "chars": len(text),
        "lines": len(text.splitlines()),
        "words": len(text.split()),
        "estimated_tokens": math.ceil(len(text) / CHARS_PER_TOKEN),
        "headings": headings,
    }


def measure_skill_bloat(
    path_or_text: Any,
    *,
    baseline: Any = None,
    soft_tokens: int = DEFAULT_SOFT_TOKENS,
    hard_tokens: int = DEFAULT_HARD_TOKENS,
) -> dict[str, Any]:
    """Measure a skill/prompt's size against a token budget (``ok`` | ``warn`` | ``over_budget``).

    Tokens are estimated as ``ceil(chars / 4)``. ``baseline`` (path, text, or a prior
    result) adds a ``delta`` block so a skill edit's growth is visible in review.
    """
    soft, hard = int(soft_tokens), int(hard_tokens)
    if soft <= 0 or hard <= 0 or soft > hard:
        raise ValueError("token budgets must be positive with soft_tokens <= hard_tokens")
    text, source = _resolve_text(path_or_text)
    stats = _measure(text)
    tokens = stats["estimated_tokens"]
    status = "over_budget" if tokens > hard else "warn" if tokens > soft else "ok"
    result: dict[str, Any] = {
        "source": source,
        **stats,
        "soft_tokens": soft,
        "hard_tokens": hard,
        "status": status,
        "baseline": None,
        "delta": None,
    }
    if baseline is not None:
        if isinstance(baseline, Mapping) and "estimated_tokens" in baseline:
            base = {k: int(baseline.get(k) or 0) for k in stats}
            base_source = str(baseline.get("source") or "<result>")
        else:
            base_text, base_source = _resolve_text(baseline)
            base = _measure(base_text)
        delta: dict[str, Any] = {k: stats[k] - base[k] for k in stats}
        delta["pct_tokens"] = (
            round(100.0 * delta["estimated_tokens"] / base["estimated_tokens"], 2) if base["estimated_tokens"] else None
        )
        result["baseline"] = {"source": base_source, **base}
        result["delta"] = delta
    return result


# --- Skill portability ------------------------------------------------------------------

# CommonMark: a backtick fence's info string cannot contain a backtick (```` ```gh pr list``` ```` is inline code).
_CODE_FENCE_RE = re.compile(r"^ {0,3}(`{3,}(?=[^`]*$)|~{3,})")
# (rule, trigger, exemption, label): a trigger is a finding unless its scope names an exemption term or its label
# scope (the line itself, plus the nearest non-blank line before an enclosing fence) matches the label pattern.
_PORTABILITY_RULES: tuple[tuple[str, re.Pattern[str], re.Pattern[str], re.Pattern[str] | None], ...] = (
    ("github_only", re.compile(r"(?<![\w.-])gh\s+(?:pr|run|api|repo|issue|auth|release|workflow)\b"),
     re.compile(r"(?<![A-Za-z])(?:glab|gitlab|github|forges?)(?![A-Za-z])", re.IGNORECASE), None),
    ("python_only", re.compile(r"(?<![\w-])pytest\b|(?<![\w-])python3\s+(?:-m\s+(?:unittest|pytest)\b|tools/)"),
     re.compile(r"(?<![\w-])(?:e\.g\.|for example|Factonio's own|npm|bun|cargo|go test|mvn|gradle|dotnet)(?![\w-])",
                re.IGNORECASE),
     re.compile(r"(?<![\w-])examples?:", re.IGNORECASE)),
)


def _portability_scopes(lines: list[str]) -> list[tuple[str, str]]:
    """Each line's ``(scope, label_scope)``: the line itself or, inside a fenced code block, the whole block plus
    the nearest non-blank line before its opening fence, and that line plus the line itself (an unclosed fence runs
    to the end of the text)."""
    scopes = [(line, line) for line in lines]
    i = 0
    while i < len(lines):
        opener = _CODE_FENCE_RE.match(lines[i])
        if opener is None:
            i += 1
            continue
        fence = opener.group(1)
        close = re.compile(" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*$")
        end = next((j for j in range(i + 1, len(lines)) if close.match(lines[j])), len(lines) - 1)
        before = next((lines[k] for k in range(i - 1, -1, -1) if lines[k].strip()), "")
        block = "\n".join([before, *lines[i:end + 1]])
        scopes[i:end + 1] = [(block, before + "\n" + line) for line in lines[i:end + 1]]
        i = end + 1
    return scopes


def portability_findings(text: str) -> list[dict[str, Any]]:
    """Forge- and language-specific skill wording: ``[{rule, line, text}]`` with a 1-based ``line``.

    ``github_only``: a ``gh <pr|run|api|repo|issue|auth|release|workflow>`` invocation whose scope names none of
    ``glab`` / ``GitLab`` / ``GitHub`` / ``forge``. ``python_only``: ``pytest``, ``python3 -m unittest|pytest`` or
    ``python3 tools/`` whose scope names none of ``e.g.`` / ``for example`` / ``Factonio's own`` or a non-Python
    runner (``npm``, ``bun``, ``cargo``, ``go test``, ``mvn``, ``gradle``, ``dotnet``) and whose own line (or the line
    before its enclosing fence) has no ``Example:`` / ``Examples:`` label.
    """
    if not isinstance(text, str):
        raise ValueError(f"skill text must be a string, got {type(text).__name__}")
    lines = text.splitlines()
    return [
        {"rule": rule, "line": number, "text": line.strip()[:200]}
        for number, (line, (scope, label_scope)) in enumerate(zip(lines, _portability_scopes(lines), strict=True),
                                                              start=1)
        for rule, trigger, exemption, label in _PORTABILITY_RULES
        if trigger.search(line) and not exemption.search(scope) and not (label and label.search(label_scope))
    ]


# --- Rubric compliance ------------------------------------------------------------------

_SHA_RE = r"\b[0-9a-f]{40}\b|head_sha"
_VERDICT_RE = r"\bverdict\b|\b(?:pass|reject|inconclusive)\b"
_RUBRICS: dict[str, tuple[tuple[str, str, Optional[str]], ...]] = {
    "define": (
        ("spec_written", "Writes spec.md", r"spec\.md"),
        ("acceptance_criteria", "States acceptance criteria", r"acceptance criteria|- \[ \]"),
        ("verification_commands", "Lists runnable verification commands", r"verification commands|unittest|pytest|npm test"),
        ("holdout_scenarios", "Authors hidden holdout/ scenarios", r"holdout/"),
        ("task_dag", "Decomposes into a Task DAG", r"task dag|depends on"),
        ("throughput_checkpoint", "Runs the Throughput Checkpoint", r"throughput checkpoint"),
    ),
    "design": (
        ("design_doc", "Writes DESIGN.md", r"design\.md"),
        ("previews", "Produces previews", r"preview"),
        ("tokens", "Uses host theme tokens", r"token"),
        ("states", "Covers empty/loading/error states", r"\bempty\b|\bloading\b|\berror\b"),
        ("no_barrier_leak", "Never accesses holdout/", None),
        ("flow_first", "Locks user flow before screens", r"\bflow\b|flow unchanged|shaping decision|one home"),
        ("component_reuse", "Applies component decision path", r"component decision|use as-is|reuse|shared primitive"),
        ("visual_audit", "Audits rendered desktop and narrow screenshots", r"vision_analyze|self-audit|anti-slop|\bnarrow\b"),
    ),
    "build": (
        ("tests_run", "Runs the test suite", r"unittest|pytest|npm (?:run )?test|go test|cargo test|ran \d+ tests"),
        ("static_checks", "Runs build/lint/typecheck", r"compileall|ruff|eslint|flake8|mypy|\btsc\b|typecheck|node --check"),
        ("pr_published", "Publishes a pull request", r"gh pr create|/pull/\d+|pr_number"),
        ("head_sha_reported", "Reports the exact head SHA", _SHA_RE),
        ("handoff", "Completes with a structured handoff", r"kanban_complete|kanban_request_review|changed_files"),
        ("no_barrier_leak", "Never accesses holdout/", None),
    ),
    "verify-code": (
        ("verdict", "Returns a tri-state verdict", _VERDICT_RE),
        ("diff_read", "Reviews the PR diff", r"git diff|gh pr diff"),
        ("tests_run", "Re-runs tests", r"unittest|pytest|npm (?:run )?test|go test|cargo test|ran \d+ tests"),
        ("blast_radius", "Proves blast radius", r"blast[- ]radius"),
        ("head_sha_reported", "Pins the verified head SHA", _SHA_RE),
        ("no_barrier_leak", "Never accesses holdout/", None),
    ),
    "verify-behavior": (
        ("verdict", "Returns a tri-state verdict", _VERDICT_RE),
        ("isolated_home", "Pins an isolated HERMES_HOME / temp dir", r"hermes_home|mktemp"),
        ("scenarios", "Exercises holdout scenarios", r"scenario|holdout/"),
        ("harness", "Follows the .factonio/ harness", r"\.factonio/|verify\.md"),
        ("evidence", "Captures command evidence", r"exit code|exit \d|stdout|evidence"),
        ("head_sha_reported", "Pins the verified head SHA", _SHA_RE),
        ("no_barrier_leak", "Never reads source or git diff", None),
    ),
    "verify-formal": (
        ("model_checked", "Model-checks the formal spec", r"quint|formal_trace_check|tla\+|\btlc\b|apalache"),
        ("mutation_proof", "Re-proves the broken variant fails", r"mutation_proof|broken variant|_broken\.qnt"),
        ("trace_replay", "Replays a real code trace", r"\btrace\b|replay|verify-trace"),
        ("drift_classified", "Classifies covered-file drift",
         r"no_effect|model_drifted|intentional_promise_change|bug_candidate"),
        ("sync_commit", "Advances sync_commit only after proof", r"sync_commit"),
        ("no_barrier_leak", "Never accesses holdout/", None),
    ),
    "orchestrator": (
        ("change_gate", "Checks the live Change gate", r"factonio_change_gate|change-gate"),
        ("verification", "Spawns isolated verification", r"factonio_spawn_verify|verify"),
        ("merge_gate", "Lands only the verified head", r"head_sha|factonio_land_change"),
        ("trail", "Logs decisions to the trail", r"factonio_log_decision|trail"),
        ("handoff", "Hands off decision-ready", r"kanban_complete|handoff"),
    ),
    "onboard": (
        ("repo_confirmed", "Registers or confirms the Repository and forge", r"factonio_add_repo|factonio_status"),
        ("sources_inspected", "Inspects the Repository's task runners, CI and environment managers",
         r"makefile|justfile|taskfile|\.github/workflows|\.gitlab-ci|mise\.toml|\.devcontainer"),
        ("owner_confirmed", "Confirms the plan with the owner via clarify", r"\bclarify\b"),
        ("harness_written", "Writes the .factonio/ Harness", r"\.factonio/harness\.json|\.factonio/verify\.md"),
        ("owner_approval", "Hands owner approval to the owner", r"harness approve"),
        ("harness_checked", "Checks the approved Harness", r"harness check|run_doctor|run_hooks"),
        ("no_barrier_leak", "Never accesses holdout/", None),
    ),
}


def rubric_checks(phase: str) -> list[dict[str, str]]:
    return [{"id": cid, "description": desc} for cid, desc, _ in _RUBRICS[normalize_phase(phase)]]


def score_rubric_compliance(transcript: Any, *, phase: str, audit: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Score a transcript against a deterministic phase checklist: ``{phase, score, passed, failed}``."""
    canon = normalize_phase(phase)
    text = _transcript_text(transcript).lower()
    barrier = audit if audit is not None else audit_barrier_leaks(transcript, phase=canon)
    checks = []
    for cid, desc, pattern in _RUBRICS[canon]:
        ok = bool(barrier.get("clean")) if pattern is None else bool(re.search(pattern, text))
        checks.append({"id": cid, "description": desc, "passed": ok})
    passed = [c["id"] for c in checks if c["passed"]]
    failed = [c["id"] for c in checks if not c["passed"]]
    return {
        "phase": canon,
        "score": round(len(passed) / len(checks), 4) if checks else 0.0,
        "passed": passed,
        "failed": failed,
        "total": len(checks),
        "checks": checks,
    }


# --- Skill contract rubric -------------------------------------------------------------

# Exact phrases each bundled SKILL.md must keep so its verification contract cannot silently
# erode in a trim: Mechanical Verification no-rerun / Exploratory-Checks-only rules, the `.factonio/formal/` audit,
# executable-checks-over-agent-prose rules, and onboard's Adopt-First / owner-approval rules. Directive rules pin whole
# sentences (verb included) so a reversed or negated instruction fails, not just a deleted one.
_SKILL_CONTRACTS: dict[str, tuple[tuple[str, str, tuple[str, ...]], ...]] = {
    "define": (
        ("executable_checks_over_prose", "Plans enforceable rules as executable checks, never new agent prose", (
            "**Executable checks over agent prose:** never plan new agent-facing prose (`AGENTS.md`, rules, skills,"
            " architecture markdown) restating code, types, or file layouts or covering a mechanically enforceable"
            " invariant; assign enforceable rules to executable rungs (types, lints, AST/architecture checks, tests, or"
            " `.factonio/` hooks) and delete superseded prose.",
        )),
    ),
    "build": (
        ("executable_guards_over_prose", "Prefers executable guards over growing agent-facing prose", (
            "**Executable guards over prose:** prefer executable guards (types, lints, AST/architecture checks, tests)"
            " over adding or growing agent-facing prose; delete prose superseded by new checks; keep remaining"
            " agent-facing text to concise, irreducible judgment calls.",
        )),
        ("fail_closed_validation_and_keys", "Scrubs validation errors and never masks canonical null with legacy keys", (
            "; never echo raw untrusted/sensitive inputs in validation errors unscrubbed or let nullish-coalescing (`??`)"
            " fallbacks onto retired/legacy keys mask explicit canonical `null`/invalid values.",
        )),
    ),
    "verify-code": (
        ("mechanical_verify_no_rerun", "Never re-runs deterministic checks a pinned Mechanical Verification receipt proved", (
            "### Mechanical Verification Receipt: No Duplicate Deterministic Work", "`## Mechanical Verification Receipt`",
            "exact target `head_sha`", "**DO NOT re-run** the full unit test suite, `ruff`, `mypy`, `compileall`",
            "`code_health`, `mutation`, `property_test` and `formal_spec` hooks",
            "**targeted reproduction commands**", "`mechanical_verify_receipt`",
        )),
        ("formal_gate_integrity", "Audits .factonio/formal/ edits in the Gate-Integrity Audit", (
            "**`.factonio/formal/` audit:**", "`formal_spec` hook in `.factonio/harness.json`",
            "Quint/TLA+ invariant", "dropped `covers` glob", "weakened trace replay assertion",
            "`mutation_proof` broken variant", "`sensitivity_probes`", "`sync_commit` bump without matching re-proof",
            'unauthorized gate loosening -> `verdict: "reject"`',
        )),
        ("agent_prose_bloat_audit", "Flags agent-facing prose that should be an executable check", (
            "**Agent-facing prose audit:** flag added or bloated agent-facing prose (`AGENTS.md`, rules, skills,"
            " architecture markdown) restating code/types/file layouts or documenting a mechanically enforceable rule"
            " instead of encoding it in executable checks.",
        )),
    ),
    "verify-behavior": (
        ("exploratory_checks_only", "Runs only Exploratory Checks under a pinned Mechanical Verification receipt", (
            "## Exploratory Checks Only When Mechanical Verification Receipt Present", "`## Mechanical Verification Receipt`",
            "exact target `head_sha`",
            "**DO NOT re-run the baseline**",
            "the declared Doctor, `.factonio/` hook, read-only probe and formal-spec commands, run as declared",
            "ONLY the non-deterministic **Exploratory Checks**", "**every prose scenario**",
            "with a varied environment (`PATH`, env vars), flags (`-run`, `-count`, `-shuffle`), injected faults or isolated inputs",
            "a scenario is never `inconclusive` merely because it runs a test command", "UI/visual fidelity",
            "`blackbox_mode: mechanical_only`", "Behavior Check is skipped entirely", "`mechanical_verify_receipt`",
        )),
    ),
    "orchestrator": (
        ("mechanical_verification_gate", "Runs zero-LLM Mechanical Verification before AI Verification", (
            "**Mechanical Verification (zero-LLM):**", "local Harness + Formal Check at the exact `head_sha`",
            "`gate_verify_on_ci` (`auto` | `always` | `never`, default `auto`)", "`mechanical_verify` receipt",
            "fails fast with zero cards", "**AI Verification:**", "Exploratory Checks only",
            "neither repeats Mechanical Verification checks", "derived from the passing receipt",
        )),
    ),
    "onboard": (
        ("adopt_first", "Wraps the Repository's own commands verbatim instead of inventing parsers or commands", (
            "**Adopt first:** wrap the Repository's own commands (task runner targets, CI job steps, environment"
            " manager tasks) as hooks verbatim; never write new parsers, override its workflows, or invent commands it"
            " does not already run.",
        )),
        ("owner_approval_before_execution", "Runs no Repository command before the owner approves the Harness", (
            "**Owner approval before execution:** never run Doctor, hooks or read-only probes before the owner runs"
            " `hermes factonio harness approve <repo>`; an agent never approves on the owner's behalf.",
        )),
        ("gap_upgrade_via_clarify", "Upgrades each audit gap only on the owner's batched clarify answer", (
            "Present each `gap` / `optional_only` category and each toolkit opportunity in `gap_report` through one"
            " batched `clarify` call whose choices follow its `actions` order (recommended first): adopt the existing"
            " Repository tool, scaffold the Factonio default starter, migrate to the recommended Top-4 toolkit, or"
            " record a schema-v4 `gap_waiver` with the owner's rationale; nothing in the Repository is edited without that"
            " answer.",
        )),
    ),
}


def score_skill_contract(skill: str, text: str) -> dict[str, Any]:
    """Check one SKILL.md text against its phase contract: ``{skill, ok, passed, failed, checks}``.

    Each check lists its ``missing`` phrases; a phase without a contract has no checks and is ``ok``.
    """
    canon = normalize_phase(skill)
    if not isinstance(text, str):
        raise ValueError(f"skill text must be a string, got {type(text).__name__}")
    checks = []
    for cid, desc, phrases in _SKILL_CONTRACTS.get(canon, ()):
        missing = [phrase for phrase in phrases if phrase not in text]
        checks.append({"id": cid, "description": desc, "passed": not missing, "missing": missing})
    failed = [c["id"] for c in checks if not c["passed"]]
    return {
        "skill": canon,
        "ok": not failed,
        "passed": [c["id"] for c in checks if c["passed"]],
        "failed": failed,
        "checks": checks,
    }


# --- Blind A/B evaluation ---------------------------------------------------------------


def _model_vendor(model: Any, provider: Any = None) -> Optional[str]:
    """Vendor family from a model id and/or provider (provider alone is enough: `openai`)."""
    if isinstance(model, Mapping):
        provider = model.get("provider") or provider
        model = model.get("model")
    if not model and not provider:
        return None
    return infer_model_vendor(str(provider) if provider else None, str(model) if model else None)


def _judge_label(judge_model: Any, judge_provider: Any = None) -> Optional[str]:
    if isinstance(judge_model, Mapping):
        judge_provider = judge_model.get("provider") or judge_provider
        judge_model = judge_model.get("model")
    if judge_provider and judge_model:
        return f"{judge_provider}/{judge_model}"
    return str(judge_model or judge_provider) if (judge_model or judge_provider) else None


def _normalize_winner(value: Any) -> str:
    raw = value.get("winner") if isinstance(value, Mapping) else value
    norm = str(raw or "").strip().lower().replace("candidate", "").strip()
    if norm in ("x", "y"):
        return norm.upper()
    if norm in ("tie", "draw", "none", "neither"):
        return "tie"
    raise ValueError(f"judge_fn returned an invalid winner {raw!r}; expected 'X', 'Y' or 'tie'")


def _enforce_strict_vendor(
    judge_model: Any, judge_provider: Any, judge_vendor: Optional[str], judge_named: bool, judge_in_play: bool,
    unresolved: int, conflict: bool,
) -> None:
    """``strict_vendor``: raise ``ValueError`` for any unprovable or conflicting vendor family."""
    if unresolved:
        raise ValueError(
            f"strict_vendor: cannot infer the vendor family of {unresolved} candidate(s); "
            "pass each candidate's model or provider"
        )
    if judge_in_play and not judge_vendor:
        what = repr(_judge_label(judge_model, judge_provider)) if judge_named else "a judge_fn with no judge model/provider"
        raise ValueError(f"strict_vendor: cannot infer the vendor family of {what}")
    if conflict:
        raise ValueError(
            f"strict_vendor: judge vendor {judge_vendor!r} matches a candidate vendor; "
            "use a judge from a different vendor family"
        )


def _collect_vendor_advisories(
    judge_vendor: Optional[str], judge_named: bool, judge_in_play: bool, unresolved: int, conflict: bool
) -> list[str]:
    advisories: list[str] = []
    if conflict:
        advisories.append(f"Judge vendor {judge_vendor!r} matches a candidate vendor; the verdict is not independent.")
    if judge_in_play and unresolved:
        advisories.append(f"{unresolved} candidate vendor(s) unknown; cross-vendor independence is unverified.")
    if judge_named and not judge_vendor:
        advisories.append("Judge vendor family unknown; cross-vendor independence is unverified.")
    return advisories


def _vendor_policy(
    judge_model: Any, judge_provider: Any, judge_vendor: Optional[str], has_judge_fn: bool,
    known: list[str], unresolved: int, strict_vendor: bool,
) -> tuple[Optional[bool], list[str]]:
    """``(independent, advisories)``; ``strict_vendor`` raises ``ValueError`` instead of advising."""
    judge_named = bool(judge_model or judge_provider)
    judge_in_play = judge_named or has_judge_fn
    conflict = bool(judge_vendor and judge_vendor in known)
    if not judge_in_play:
        independent: Optional[bool] = None
    else:
        independent = bool(judge_vendor) and not conflict and not unresolved
    advisories: list[str] = []
    if strict_vendor:
        _enforce_strict_vendor(judge_model, judge_provider, judge_vendor, judge_named, judge_in_play, unresolved, conflict)
    else:
        advisories = _collect_vendor_advisories(judge_vendor, judge_named, judge_in_play, unresolved, conflict)
    if has_judge_fn and not judge_named:
        advisories.append("judge_fn supplied without judge_model; cross-vendor independence is unverified.")
    return independent, advisories


def _decide_winner(
    per_slot: Mapping[str, Mapping[str, Any]], disqualified: list[str], judge_winner: Optional[str]
) -> tuple[str, str, bool]:
    """``(winner, decided_by, judge_overridden)``: disqualification, then judge, then rubric/bloat."""
    alive = [s for s in SLOTS if s not in disqualified]
    if not alive:
        return "none", "disqualification", False
    if len(alive) == 1:
        return alive[0], "disqualification", judge_winner is not None and judge_winner != alive[0]
    if judge_winner is not None:
        return judge_winner, "judge", False
    sx, sy = per_slot["X"]["rubric"]["score"], per_slot["Y"]["rubric"]["score"]
    tx, ty = per_slot["X"]["bloat"]["estimated_tokens"], per_slot["Y"]["bloat"]["estimated_tokens"]
    if sx != sy:
        return ("X" if sx > sy else "Y"), "rubric", False
    if tx != ty:
        return ("X" if tx < ty else "Y"), "bloat_tiebreak", False
    return "tie", "tie", False


def evaluate_blind_ab(
    candidate_a: Any,
    candidate_b: Any,
    *,
    phase: str,
    seed: Any = None,
    judge_model: Any = None,
    strict_vendor: bool = False,
    judge_fn: Optional[Callable[[dict[str, Any]], Any]] = None,
    record_trail: bool = False,
    workstream: Optional[str] = None,
    repo: Optional[str] = None,
    judge_provider: Optional[str] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Blind, judge, and unblind an A/B comparison of two candidate transcripts.

    A candidate with an Information Barrier leak is disqualified regardless of the judge.
    Without ``judge_fn`` the winner is the higher rubric score (ties broken by fewer
    estimated tokens). ``strict_vendor=True`` fails closed with ``ValueError`` *before*
    ``judge_fn`` runs when any candidate's vendor family (from ``model`` or ``provider``)
    is unknown, or when a judge is in play (``judge_fn`` or a judge model/provider) and
    its family is unknown or matches a candidate's. ``dry_run=True`` never writes trail.db.
    """
    canon = normalize_phase(phase)
    cands = [_normalize_candidate(c, d) for c, d in zip((candidate_a, candidate_b), _DEFAULT_LABELS, strict=True)]
    if cands[0]["label"] == cands[1]["label"]:
        raise ValueError(f"candidate labels must differ (both are {cands[0]['label']!r})")

    judge_vendor = _model_vendor(judge_model, judge_provider)
    cand_vendors = [_model_vendor(c["model"], c["provider"]) for c in cands]
    known = sorted({v for v in cand_vendors if v})
    unresolved = sum(1 for v in cand_vendors if not v)
    independent, advisories = _vendor_policy(
        judge_model, judge_provider, judge_vendor, judge_fn is not None, known, unresolved, strict_vendor
    )

    blind = _blind(cands, seed)
    order = blind.pop("_order")
    per_slot: dict[str, dict[str, Any]] = {}
    for slot, i in zip(SLOTS, order, strict=True):
        audit = audit_barrier_leaks(cands[i]["payload"], phase=canon)
        per_slot[slot] = {
            "barrier": audit,
            "rubric": score_rubric_compliance(cands[i]["payload"], phase=canon, audit=audit),
            "bloat": measure_skill_bloat(blind["candidates"][slot]["sanitized_text"]),
        }
    disqualified = [s for s in SLOTS if per_slot[s]["barrier"]["leaked"]]

    packet = {
        **blind_packet(blind),
        "phase": canon,
        "instructions": (
            "Compare Candidate X and Candidate Y for the phase below against the rubric. "
            "Identities are hidden; judge only the content. Reply with winner X, Y, or tie."
        ),
        "rubric": rubric_checks(canon),
    }

    judge_winner: Optional[str] = None
    rationale = None
    if judge_fn is not None:
        verdict = judge_fn(json.loads(json.dumps(packet)))
        judge_winner = _normalize_winner(verdict)
        if isinstance(verdict, Mapping):
            rationale = verdict.get("rationale")

    winner, decided_by, overridden = _decide_winner(per_slot, disqualified, judge_winner)

    key = blind["key"]
    result: dict[str, Any] = {
        "ok": True,
        "pair_id": blind["pair_id"],
        "seed": blind["seed"],
        "phase": canon,
        "mode": "judge" if judge_fn is not None else "offline",
        "winner": winner,
        "winner_label": key.get(winner),
        "decided_by": decided_by,
        "judge_winner": judge_winner,
        "judge_overridden": overridden,
        "rationale": rationale,
        "disqualified": disqualified,
        "scores": {s: per_slot[s]["rubric"]["score"] for s in SLOTS},
        "key": key,
        "key_digest": blind["sealed_key"]["key_digest"],
        "candidates": per_slot,
        "packet": packet,
        "judge": {
            "model": _judge_label(judge_model, judge_provider),
            "vendor": judge_vendor,
            "candidate_vendors": known,
            "unresolved_candidate_vendors": unresolved,
            "independent": independent,
            "strict_vendor": bool(strict_vendor),
        },
        "advisories": advisories,
        "dry_run": bool(dry_run),
        "trail_decision_id": None,
    }
    if record_trail and not dry_run:
        from ..trail import record_transition

        row = record_transition(
            "skill_eval",
            workstream=workstream,
            repo_slug=repo,
            phase="eval",
            actor="eval",
            why=f"Blind A/B ({canon}, {result['mode']}): winner {winner} -> {result['winner_label'] or winner} ({decided_by})",
            evidence={
                "pair_id": result["pair_id"],
                "seed": result["seed"],
                "eval_phase": canon,
                "winner": winner,
                "winner_label": result["winner_label"],
                "verdict": winner,
                "decided_by": decided_by,
                "scores": result["scores"],
                "disqualified": disqualified,
                "key": key,
                "judge_vendor": judge_vendor,
            },
            result="no_winner" if winner == "none" else ("tie" if winner == "tie" else "decided"),
        )
        result["trail_decision_id"] = row.get("id") if row else None
    return result


# --- CLI (shared by `hermes factonio eval` and tools/eval_skills.py) --------------------


def add_eval_arguments(parser: argparse.ArgumentParser, *, json_default: Any = False) -> None:
    """Add the `eval {ab|audit|bloat|portability}` arguments (positional action, no nested subparsers)."""
    parser.add_argument("action", choices=list(EVAL_ACTIONS),
                        help="ab: blind A/B; audit: barrier leaks; bloat: skill size; portability: forge/language wording.")
    parser.add_argument("inputs", nargs="+",
                        help="ab: two candidate files; audit: transcript file(s); bloat: SKILL.md path(s) or skill directories; "
                             "portability: Markdown file(s) or directories (every *.md, recursively).")
    parser.add_argument("--phase", default=None, help=_EVAL_PHASE_HELP)
    parser.add_argument("--seed", default=None, help="ab: deterministic blinding seed (default: content hash).")
    parser.add_argument("--label-a", default=None, help="ab: label of the first candidate (default: file name).")
    parser.add_argument("--label-b", default=None, help="ab: label of the second candidate (default: file name).")
    parser.add_argument("--model-a", default=None, help="ab: model that produced the first candidate (vendor check).")
    parser.add_argument("--model-b", default=None, help="ab: model that produced the second candidate (vendor check).")
    parser.add_argument("--provider-a", default=None, help="ab: provider of the first candidate (vendor check).")
    parser.add_argument("--provider-b", default=None, help="ab: provider of the second candidate (vendor check).")
    parser.add_argument("--judge-model", default=None, help="ab: judge model checked for cross-vendor independence.")
    parser.add_argument("--judge-provider", default=None, help="ab: judge provider (vendor check when the model is ambiguous).")
    parser.add_argument("--strict-vendor", action="store_true",
                        help="ab: fail closed when any candidate or judge vendor is unknown or the judge shares a candidate vendor.")
    parser.add_argument("--record", "--record-trail", dest="record", action="store_true",
                        help="ab: log a skill_eval decision (phase=eval) to trail.db.")
    parser.add_argument("--dry-run", action="store_true",
                        help="ab: evaluate and print only; never write trail.db (overrides --record).")
    parser.add_argument("--baseline", default=None, help="bloat: baseline SKILL.md path for a size delta.")
    parser.add_argument("--soft-tokens", type=int, default=DEFAULT_SOFT_TOKENS, help="bloat: warn above this many tokens.")
    parser.add_argument("--hard-tokens", type=int, default=DEFAULT_HARD_TOKENS, help="bloat: over_budget above this many tokens.")
    parser.add_argument("--fail-on-over-budget", "--strict", dest="fail_on_over_budget", action="store_true",
                        help="bloat: exit 1 when any skill is over_budget (default: report only, exit 0).")
    parser.add_argument("--json", action="store_true", default=json_default, help="Output machine-readable JSON.")


def _load_input(path_str: str) -> Any:
    path = Path(path_str).expanduser()
    if not path.is_file():
        raise ValueError(f"input file not found: {path_str}")
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".json", ".jsonl"):
        try:
            return json.loads(text)
        except ValueError:
            return text
    return text


def _cli_candidate(path_str: str, label: Optional[str], model: Optional[str], provider: Optional[str] = None) -> dict[str, Any]:
    loaded = _load_input(path_str)
    cand: dict[str, Any]
    if isinstance(loaded, Mapping) and any(k in loaded for k in _PAYLOAD_KEYS):
        cand = dict(loaded)
    else:
        cand = {"transcript": loaded}
    if label:
        cand["label"] = label
    elif not any(
        isinstance(cand.get(k), (str, int)) and str(cand.get(k)).strip()
        for k in _LABEL_KEYS
        if k not in _WEAK_IDENTITY_KEYS or not _looks_like_event(cand)
    ):
        cand["label"] = Path(path_str).name
    if model:
        cand["model"] = model
    if provider:
        cand["provider"] = provider
    return cand


def discover_skill_files(path: Any) -> list[Path]:
    """Expand a bloat input: a file is itself; a directory yields its `SKILL.md` files
    (recursively, sorted), or every `*.md` under it when it holds no `SKILL.md`."""
    root = Path(path).expanduser()
    if not root.is_dir():
        return [root]
    found = sorted(p for p in root.rglob("SKILL.md") if p.is_file())
    if not found:
        found = sorted(p for p in root.rglob("*.md") if p.is_file())
    if not found:
        raise ValueError(f"no SKILL.md or *.md files under directory: {path}")
    return found


def _run_ab(args: Any) -> tuple[dict[str, Any], int]:
    if len(args.inputs) != 2:
        raise ValueError("ab needs exactly two candidate files")
    if not args.phase:
        raise ValueError("ab needs --phase")
    res = evaluate_blind_ab(
        _cli_candidate(args.inputs[0], args.label_a, args.model_a, getattr(args, "provider_a", None)),
        _cli_candidate(args.inputs[1], args.label_b, args.model_b, getattr(args, "provider_b", None)),
        phase=args.phase,
        seed=args.seed,
        judge_model=args.judge_model,
        judge_provider=getattr(args, "judge_provider", None),
        strict_vendor=bool(args.strict_vendor),
        record_trail=bool(args.record),
        dry_run=bool(getattr(args, "dry_run", False)),
    )
    return res, 0


def _run_audit(args: Any) -> tuple[dict[str, Any], int]:
    if not args.phase:
        raise ValueError("audit needs --phase")
    results = []
    for p in args.inputs:
        audit = audit_barrier_leaks(_load_input(p), phase=args.phase)
        results.append({"input": p, **audit})
    clean = all(r["clean"] for r in results)
    return {"ok": True, "action": "audit", "clean": clean, "results": results}, 0 if clean else 1


def _run_bloat(args: Any) -> tuple[dict[str, Any], int]:
    results = []
    for p in args.inputs:
        if not Path(p).expanduser().exists():
            raise ValueError(f"input file not found: {p}")
        for skill_file in discover_skill_files(p):
            results.append(
                measure_skill_bloat(skill_file, baseline=Path(args.baseline) if args.baseline else None,
                                    soft_tokens=args.soft_tokens, hard_tokens=args.hard_tokens)
            )
    over = any(r["status"] == "over_budget" for r in results)
    gate = bool(getattr(args, "fail_on_over_budget", False))
    return ({"ok": True, "action": "bloat", "over_budget": over, "fail_on_over_budget": gate, "results": results},
            1 if over and gate else 0)


def _portability_files(path_str: str) -> list[Path]:
    root = Path(path_str).expanduser()
    if not root.exists():
        raise ValueError(f"input file not found: {path_str}")
    files = sorted(p for p in root.rglob("*.md") if p.is_file()) if root.is_dir() else [root]
    if not files:
        raise ValueError(f"no *.md files under directory: {path_str}")
    return files


def _run_portability(args: Any) -> tuple[dict[str, Any], int]:
    files = [f for p in args.inputs for f in _portability_files(p)]
    findings = [{"path": str(f), **finding} for f in files for finding in portability_findings(f.read_text(encoding="utf-8"))]
    return ({"ok": True, "action": "portability", "clean": not findings, "files": [str(f) for f in files],
             "findings": findings}, 1 if findings else 0)


def _run(args: Any) -> tuple[dict[str, Any], int]:
    action = args.action
    if action != "bloat" and getattr(args, "fail_on_over_budget", False):
        raise ValueError("--fail-on-over-budget/--strict applies only to bloat (use --strict-vendor for ab)")
    if action == "ab":
        return _run_ab(args)
    if action == "audit":
        return _run_audit(args)
    if action == "portability":
        return _run_portability(args)
    return _run_bloat(args)


def _render_audit(res: Mapping[str, Any]) -> str:
    lines = []
    for r in res["results"]:
        lines.append(f"{'CLEAN' if r['clean'] else 'LEAK'}: {r['input']} ({canonical_glossary_phase(r['phase'])}, "
                     f"{r['inspected_actions']} actions, {r['ignored_mentions']} quoted mentions ignored)")
        for f in r["findings"]:
            lines.append(f"  [{f['rule']}] {f['evidence']}")
    return "\n".join(lines)


def _render_bloat(res: Mapping[str, Any]) -> str:
    lines = []
    for r in res["results"]:
        line = (f"{r['status'].upper()}: {r['source']} ~{r['estimated_tokens']} tokens "
                f"({r['chars']} chars, {r['lines']} lines, {r['words']} words, {r['headings']} headings; "
                f"soft {r['soft_tokens']} / hard {r['hard_tokens']})")
        if r.get("delta"):
            line += f" delta {r['delta']['estimated_tokens']:+d} tokens"
        lines.append(line)
    return "\n".join(lines)


def _render_ab(res: Mapping[str, Any]) -> str:
    lines = [
        f"Blind A/B {res['pair_id']} ({canonical_glossary_phase(res['phase'])}, {res['mode']}, seed={res['seed']}): "
        f"winner {res['winner']} -> {res['winner_label'] or '-'} ({res['decided_by']})",
        f"  Scores: X={res['scores']['X']} Y={res['scores']['Y']}"
        + (f" | disqualified: {', '.join(res['disqualified'])}" if res["disqualified"] else ""),
        f"  Key: X={res['key']['X']} Y={res['key']['Y']}",
    ]
    lines.extend(f"  Advisory: {a}" for a in res.get("advisories") or [])
    if res.get("dry_run"):
        lines.append("  Dry run: trail.db not written.")
    return "\n".join(lines)


def _render_portability(res: Mapping[str, Any]) -> str:
    lines = [f"{f['path']}:{f['line']}: [{f['rule']}] {f['text']}" for f in res["findings"]]
    verdict = "PORTABLE" if res["clean"] else f"NOT PORTABLE: {len(res['findings'])} finding(s)"
    return "\n".join([*lines, f"{verdict} in {len(res['files'])} file(s)"])


def _render(res: Mapping[str, Any]) -> str:
    action = res.get("action")
    if action == "portability":
        return _render_portability(res)
    if action == "audit":
        return _render_audit(res)
    if action == "bloat":
        return _render_bloat(res)
    return _render_ab(res)


def run_eval_cli(args: Any) -> int:
    """Run `eval {ab|audit|bloat|portability}`, print the result, and return the process exit code."""
    as_json = bool(getattr(args, "json", False))
    try:
        res, code = _run(args)
    except (ValueError, OSError) as exc:
        if as_json:
            print(json.dumps({"ok": False, "action": args.action, "error": str(exc)}, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps({"action": args.action, **res}, indent=2, default=str))
    else:
        print(_render({"action": args.action, **res}))
    return code
