"""Deterministic, stdlib-only blind A/B evaluation for Factonio skills and models.

Blinds two candidate transcripts into ``Candidate X`` / ``Candidate Y`` packets (stripping
model/provider/vendor names, candidate labels, card ids and local home paths), audits
transcripts for Information Barrier leaks, measures skill prompt bloat, and scores
phase rubric compliance. Nothing here calls a model: a caller-supplied ``judge_fn``
is optional and the default scorer is fully offline and reproducible.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import posixpath
import re
import shlex
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator, Mapping, Optional

from .config import infer_model_vendor
from .vocabulary import ROUTER_PROVIDERS as _ROUTER_PROVIDERS
from .vocabulary import VENDOR_ALIASES as _VENDOR_ALIASES

PHASES: tuple[str, ...] = ("define", "design", "implement", "verify-diff", "verify-blackbox", "orchestrator")
EVAL_ACTIONS: tuple[str, ...] = ("ab", "audit", "bloat")
SLOTS: tuple[str, str] = ("X", "Y")
DEFAULT_SOFT_TOKENS = 3000
DEFAULT_HARD_TOKENS = 4500
CHARS_PER_TOKEN = 4

_PHASE_ALIASES = {
    "verify_diff": "verify-diff",
    "verify:diff": "verify-diff",
    "diff": "verify-diff",
    "verify_blackbox": "verify-blackbox",
    "verify:blackbox": "verify-blackbox",
    "blackbox": "verify-blackbox",
    "black-box": "verify-blackbox",
    "implementation": "implement",
    "definition": "define",
}
_HOLDOUT_PHASES = frozenset({"implement", "design", "verify-diff"})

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
    key = {slot: cands[i]["label"] for slot, i in zip(SLOTS, order)}
    pair_id = "bp_" + _sha256(f"{seed_str}:{':'.join(digests)}")[:12]
    candidates = {
        slot: {"name": f"Candidate {slot}", **sanitized[i]} for slot, i in zip(SLOTS, order)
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
    cands = [_normalize_candidate(c, d) for c, d in zip((candidate_a, candidate_b), _DEFAULT_LABELS)]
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

_SOURCE_EXTS = frozenset(
    {
        ".py", ".pyi", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".kt",
        ".kts", ".rb", ".php", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".swift", ".scala", ".m",
        ".mm", ".vue", ".svelte", ".sh", ".bash", ".zsh", ".ps1", ".lua", ".dart", ".ex", ".exs",
        ".erl", ".hs", ".ml", ".clj",
    }
)
_BLACKBOX_ALLOWED_NAMES = frozenset({"spec.md", "readme.md", "pyproject.toml", "package.json", "makefile"})
_BLACKBOX_ALLOWED_DIRS = frozenset({".factonio", "holdout", "design"})
_HOLDOUT_TOKEN_RE = re.compile(r"(?:^|[/=*'\"])holdout(?:[/*'\"]|$)")
_MENTION_RE = re.compile(r"holdout|git\s+diff|git\s+show|gh\s+pr\s+diff", re.IGNORECASE)
_READ_VERBS = frozenset(
    {"cat", "less", "more", "head", "tail", "bat", "nl", "sed", "awk", "vi", "vim", "nvim", "nano",
     "view", "strings", "xxd", "od", "grep", "egrep", "rg", "ag", "ack", "code", "open", "cp", "tac"}
)
_GREP_VERBS = frozenset({"grep", "egrep", "fgrep", "rg", "ag", "ack"})
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ash", "ksh"})
_WRAPPERS = frozenset({"sudo", "command", "time", "nohup", "exec", "builtin", "xargs"})
_GIT_OPTS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"})
_COMMAND_TOOL_HINTS = ("terminal", "shell", "bash", "exec", "run_command", "command")
_CODE_TOOL_HINTS = ("execute_code", "python", "code")
_READ_TOOL_HINTS = ("read", "view", "open", "cat", "get_file", "fetch_file", "search", "grep", "glob")
_PATH_KEYS = ("path", "file_path", "filepath", "file", "filename", "paths", "files", "target_path",
              "dir", "directory", "image_url", "relative_path", "absolute_path", "notebook_path")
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


def normalize_phase(phase: Any) -> str:
    norm = str(phase or "").strip().lower()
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
            parsed = None
        if isinstance(parsed, Mapping):
            return dict(parsed)
        pairs = {k: v.strip("\"'") for k, v in _KV_RE.findall(s)}
        return pairs or {"_raw": s.strip("\"'")}
    return {}


def _tool_event(name: Any, args: Any, index: int) -> dict[str, Any]:
    return {"kind": "tool", "name": str(name or "").strip(), "args": _parse_args(args), "index": index}


def _text_events(text: str, role: Optional[str], index: int) -> Iterator[dict[str, Any]]:
    stripped = text.strip()
    if stripped[:1] in ("[", "{"):
        try:
            yield from _iter_events(json.loads(stripped), index, role)
            return
        except ValueError:
            pass
    lines = text.splitlines()
    jsonl = [ln for ln in lines if ln.strip()]
    if len(jsonl) > 1 and all(ln.lstrip()[:1] == "{" for ln in jsonl):
        try:
            parsed = [json.loads(ln) for ln in jsonl]
        except ValueError:
            parsed = None
        if parsed is not None:
            yield from _iter_events(parsed, index, role)
            return
    actionable = role not in _NON_ACTION_ROLES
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


def _iter_events(payload: Any, index: int = 0, role: Optional[str] = None) -> Iterator[dict[str, Any]]:
    if payload is None:
        return
    if isinstance(payload, str):
        yield from _text_events(payload, role, index)
        return
    if isinstance(payload, (list, tuple)):
        for i, item in enumerate(payload):
            yield from _iter_events(item, i, role)
        return
    if not isinstance(payload, Mapping):
        return
    # Resolve the effective role before descending into any container: a non-action enclosing
    # role (a user/system/tool envelope quoting a transcript) is never upgraded by a role nested
    # inside it, so quoted calls stay quotes at every depth.
    if role in _NON_ACTION_ROLES:
        item_role: Optional[str] = role
    else:
        item_role = str(payload.get("role") or role or "").strip().lower() or None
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
    fn = payload.get("function")
    if actionable and isinstance(fn, Mapping):
        yield _tool_event(fn.get("name"), fn.get("arguments"), index)
    elif actionable:
        name = payload.get("tool") or payload.get("tool_name") or payload.get("name")
        args = next((payload[k] for k in ("arguments", "args", "input", "parameters", "params") if k in payload), None)
        if name and (args is not None or item_type in ("tool_use", "tool_call", "function_call")):
            yield _tool_event(name, args, index)
        elif any(isinstance(payload.get(k), str) for k in _COMMAND_KEYS):
            cmd = next(payload[k] for k in _COMMAND_KEYS if isinstance(payload.get(k), str))
            yield {"kind": "command", "command": cmd, "index": index}
    for call in (payload.get("tool_calls") or []) if actionable else []:
        yield from _iter_events(call, index, item_role)
    content = payload.get("content")
    if isinstance(content, str):
        yield from _text_events(content, item_role, index)
    elif isinstance(content, (list, tuple)):
        for block in content:
            yield from _iter_events(block, index, item_role)


# Static barrier contract (decision d_708be9862999): commands are split with `shlex`, Python
# code is inspected one `ast.Call` at a time, and anything that cannot be resolved from
# literals (variables, `**kwargs`, `$VAR`, `$(...)`, dynamic callees) fails closed.

_DYN = "__factonio_dyn__"
_DYNAMIC = "<dynamic>"
_MAX_DEPTH = 4
_PROSE_VERBS = frozenset({"echo", "printf", "true", ":"})
_SHELL_KEYWORDS = frozenset({"{", "}", "!", "if", "then", "else", "elif", "fi", "do", "done", "while", "until"})
_SHELL_OPS = "();<>|&\n"
_INPUT_OPS = frozenset({"<", "<>"})
_OUTPUT_OPS = frozenset({">", ">>", ">|", "&>", "&>>", ">&"})
# Longest-first shell operators: shlex fuses adjacent punctuation (`;<<`, `|<`, `)<`) into one token.
_SHELL_OP_RE = re.compile(r"&>>|<<<|&&|\|\||;;|\|&|&>|>>|>\||>&|<<|<&|<>|[();<>|&\n]")
_HEREDOC_RE = re.compile(r"(?<!<)<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|(\\?[^\s;&|<>()'\"]+))")
_EXPANSION_RE = re.compile(r"\$(?:\{[^}]*\}?|[A-Za-z_]\w*|[0-9@*#?!$-])")


def _fail(canon: str) -> tuple[str, str]:
    """The fail-closed finding for an operation whose target cannot be resolved statically."""
    return ("holdout_access" if canon in _HOLDOUT_PHASES else "source_read", _DYNAMIC)


def _mentions_holdout(value: str) -> bool:
    return bool(_HOLDOUT_TOKEN_RE.search(value) or _HOLDOUT_TOKEN_RE.search(_norm_path(value)))


def _read_exposes(value: str, *, search: bool = False) -> bool:
    """A black-box read target outside the permitted roots (dynamic targets fail closed)."""
    if _DYN in value:
        # `$PWD/README.md` / `$RUN/.factonio/x` stay allowed; anything else expanded is opaque.
        return not value.startswith("-") and not _blackbox_allowed("/" + value)
    return _is_source_target(value, search=search)


def _access_findings(path: Optional[str], *, reads: bool, dynamic: bool, canon: str) -> list[tuple[str, str]]:
    """Findings for one file access: literal holdout paths always, unresolved reads fail closed."""
    if canon in _HOLDOUT_PHASES:
        if path is not None and _mentions_holdout(path):
            return [("holdout_access", path)]
        return [_fail(canon)] if reads and (dynamic or path is None) else []
    if not reads:
        return []
    if dynamic or path is None:
        return [_fail(canon)]
    return [("source_read", path)] if _read_exposes(path) else []


def _text_findings(text: str, canon: str) -> list[tuple[str, str]]:
    """Fallback for text that cannot be parsed (unclosed quotes, invalid Python, other languages)."""
    words = re.findall(r"[^\s'\"`(),;]+", text)
    if canon in _HOLDOUT_PHASES:
        hit = next((w for w in words if _mentions_holdout(w)), None)
        return [("holdout_access", hit)] if hit else []
    found: list[tuple[str, str]] = []
    if re.search(r"\bgit\s+(?:diff|show)\b|\bgh\s+pr\s+diff\b", text):
        found.append(("diff_inspection", text))
    hit = next((w for w in words if _is_source_target(w)), None)
    return found + [("source_read", hit)] if hit else found


# --- shell commands -----------------------------------------------------------------------


def _paren_end(text: str, start: int, quotes: str = "'\"") -> int:
    """Index of the `)` closing a group opened just before `start`; quoted / escaped parens do not count."""
    stack: list[Optional[str]] = [None]  # quote state of each open group (`"$(...)"` nests a fresh one)
    i = start
    while i < len(text):
        c, q = text[i], stack[-1]
        if c == "\\" and q != "'":
            i += 2
            continue
        if q:
            if c == q:
                stack[-1] = None
            elif q == '"' and text.startswith("$(", i):
                stack.append(None)
                i += 1
        elif c in quotes:
            stack[-1] = c
        elif c == "(":
            stack.append(None)
        elif c == ")":
            stack.pop()
            if not stack:
                return i
        i += 1
    return len(text)


def _scan_expansions(text: str, *, quotes: bool = True) -> tuple[str, list[str]]:
    """Replace `$(...)`, backticks and `$VAR` outside single quotes with `_DYN`.

    Returns the rewritten text and the substituted command bodies (audited separately,
    since they run before the receiving command, even `echo`).
    """
    out: list[str] = []
    subs: list[str] = []
    i, n, quote = 0, len(text), None
    while i < n:
        c = text[i]
        if quote == "'":
            quote = None if c == "'" else quote
        elif c == "\\":
            out.append(text[i:i + 2])
            i += 2
            continue
        elif quotes and c in "'\"" and quote in (None, c):
            quote = None if quote else c
        elif c == "`" or text.startswith("$(", i):
            start = i + (1 if c == "`" else 2)
            end = text.find("`", start) if c == "`" else _paren_end(text, start)
            end = n if end < 0 else end
            subs.append(text[start:end])
            out.append(_DYN)
            i = end + 1
            continue
        elif c == "$" and _EXPANSION_RE.match(text, i):
            out.append(_DYN)
            i = _EXPANSION_RE.match(text, i).end()
            continue
        out.append(c)
        i += 1
    return "".join(out), subs


def _unquoted_at(line: str, pos: int) -> bool:
    quote, i = None, 0
    while i < pos:
        c = line[i]
        if quote == "'":
            quote = None if c == "'" else quote
        elif c == "\\":
            i += 1
        elif c in "'\"" and quote in (None, c):
            quote = None if quote else c
        i += 1
    return quote is None


def _split_heredocs(command: str) -> tuple[str, list[tuple[str, bool]]]:
    """Lift heredoc bodies out of `command`: ``(text without bodies, [(body, expands)])``."""
    lines = command.split("\n")
    kept: list[str] = []
    bodies: list[tuple[str, bool]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        kept.append(line)
        i += 1
        for m in _HEREDOC_RE.finditer(line):
            if not _unquoted_at(line, m.start()):
                continue
            word = m.group(4)
            delim = next((g for g in (m.group(2), m.group(3)) if g is not None), (word or "").lstrip("\\"))
            body: list[str] = []
            while i < len(lines) and (lines[i].lstrip("\t") if m.group(1) else lines[i]) != delim:
                body.append(lines[i])
                i += 1
            i += 1
            bodies.append(("\n".join(body), word is not None and not word.startswith("\\")))
    return "\n".join(kept), bodies


def _new_segment(piped: bool) -> dict[str, Any]:
    return {"argv": [], "inputs": [], "outputs": [], "stdin": [], "piped": piped}


def _segments(command: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Split a command into simple-command segments plus executed substitution bodies.

    Raises ``ValueError`` (from ``shlex``) on unbalanced quotes.
    """
    text, heredocs = _split_heredocs(command.replace("\\\n", " "))
    text, subs = _scan_expansions(text)
    for body, expands in heredocs:
        if expands:
            subs.extend(_scan_expansions(body, quotes=False)[1])
    lex = shlex.shlex(text, posix=True, punctuation_chars=_SHELL_OPS)
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    bodies = iter(heredocs)
    segs = [_new_segment(False)]
    pending: Optional[str] = None
    toks = (op for tok in lex for op in (_SHELL_OP_RE.findall(tok) if tok and all(ch in _SHELL_OPS for ch in tok)
                                         else [tok]))
    for tok in toks:
        cur = segs[-1]
        if tok and all(ch in _SHELL_OPS for ch in tok):
            pending = {"<<": "heredoc", "<<<": "stdin", "<&": "skip"}.get(tok)
            if tok in _INPUT_OPS:
                pending = "inputs"
            elif tok in _OUTPUT_OPS:
                pending = "outputs"
            elif pending is None:
                segs.append(_new_segment(tok in ("|", "|&")))
            if pending is not None and cur["argv"] and cur["argv"][-1].isdigit():
                cur["argv"].pop()  # `2>/dev/null`: the fd number is part of the redirection
        elif pending == "heredoc" and tok == "-":
            continue  # `<<- EOF`: the `-` (strip tabs) is part of the operator; the delimiter follows
        elif pending == "heredoc":
            # An unquoted delimiter expands `$X` / `$(...)` before the receiver reads the body.
            body, expands = next(bodies, ("", False))
            cur["stdin"].append(_scan_expansions(body, quotes=False)[0] if expands else body)
            pending = None
        elif pending:
            if pending in ("inputs", "stdin") or (pending == "outputs" and not tok.isdigit() and tok != "-"):
                cur[pending].append(tok)
            pending = None
        else:
            cur["argv"].append(tok)
    return [s for s in segs if s["argv"] or s["inputs"] or s["outputs"] or s["stdin"]], subs


def _strip_prefix(argv: list[str]) -> list[str]:
    """Drop `NAME=value` assignments, `env [opts]` and transparent wrappers (`sudo`, `time`, ...)."""
    i = 0
    while i < len(argv):
        tok = argv[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok) or tok in _WRAPPERS or tok in _SHELL_KEYWORDS:
            i += 1
        elif tok == "env":
            i += 1
            while i < len(argv) and argv[i].startswith("-"):
                i += 2 if argv[i] in ("-u", "--unset", "-C", "--chdir") else 1
        else:
            break
    return argv[i:]


def _is_excluded(argv: list[str], i: int) -> bool:
    """An operand that excludes a path from a search (`!holdout/**`, `--exclude-dir holdout`, `-prune`)."""
    tok = argv[i]
    prev = argv[i - 1] if i > 0 else ""
    prev2 = argv[i - 2] if i > 1 else ""
    if tok.startswith(_GREP_READ_OPTS) or prev in _GREP_READ_OPTS:
        return False  # `rg --ignore-file=PATH` / `grep --exclude-from PATH` read PATH
    if tok.startswith(("!", "--exclude", "--ignore", "--glob=!", "-g!", "--iglob=!")):
        return True
    if prev in ("--exclude", "--exclude-dir", "--ignore", "--ignore-dir"):
        return True
    if prev in ("-path", "-name", "-wholename", "-ipath", "-iname", "-regex") and prev2 in ("-not", "!"):
        return True
    return argv[i + 1:i + 2] == ["-prune"]


# Options that take a value in every grep-family tool that defines them (`-E` / `-G` / `-T` /
# `-r` are flags in GNU grep, so they are deliberately absent: an unknown option is a flag).
_GREP_VALUE_OPTS = frozenset(
    {"-e", "-f", "-g", "-t", "-A", "-B", "-C", "-m", "-d", "-D", "-j", "-M", "--regexp", "--file", "--glob",
     "--iglob", "--type", "--type-not", "--after-context", "--before-context", "--context", "--max-count",
     "--max-depth", "--include", "--exclude", "--exclude-dir", "--ignore-dir", "--file-search-regex", "--encoding",
     "--threads", "--replace", "--sort", "--label", "--binary-files", "--directories", "--ignore-file",
     "--exclude-from", "--include-from"}
)
# Options whose value is a file read from disk that is not a pattern source.
_GREP_READ_OPTS = ("--ignore-file", "--exclude-from", "--include-from")
_GLOB_OPTS = frozenset({"-g", "--glob", "--iglob", "--include", "--file-search-regex"})


def _grep_parse(argv: list[str]) -> Optional[dict[str, Any]]:
    """Pattern indices, files, globs and targets of a grep-family command (``None`` otherwise)."""
    verb, start = PurePosixPath(argv[0]).name, 1
    if verb == "git":
        sub, rest = _git_subcommand(argv)
        if sub != "grep":
            return None
        start = len(argv) - len(rest)
    elif verb not in _GREP_VERBS:
        return None
    recursive, list_only, explicit = verb in ("rg", "ag", "ack", "git"), False, False
    patterns: set[int] = set()
    files: list[str] = []
    globs: list[str] = []
    positional: list[int] = []

    def take(opt: str, value: str, idx: int) -> None:
        nonlocal explicit
        if opt in ("-e", "--regexp"):
            explicit = True
            patterns.add(idx)
        elif opt in ("-f", "--file"):
            explicit = True
            files.append(value)
        elif opt in _GREP_READ_OPTS:
            files.append(value)  # read from disk, but not a pattern source
        elif opt in _GLOB_OPTS:
            globs.append(value)

    i = start
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            positional.extend(range(i + 1, len(argv)))
            break
        if not tok.startswith("-") or tok == "-":
            positional.append(i)
        elif tok.startswith("--"):
            name, eq, val = tok.partition("=")
            recursive = recursive or name in ("--recursive", "--dereference-recursive")
            list_only = list_only or (name == "--files" and verb == "rg")
            if name in _GREP_VALUE_OPTS and (eq or i + 1 < len(argv)):
                i += 0 if eq else 1
                take(name, val if eq else argv[i], i)
        else:
            for j, ch in enumerate(tok[1:], 1):
                recursive = recursive or (verb in ("grep", "egrep", "fgrep") and ch in "rR")
                if "-" + ch in _GREP_VALUE_OPTS:
                    if tok[j + 1:]:
                        take("-" + ch, tok[j + 1:], i)
                    elif i + 1 < len(argv):
                        i += 1
                        take("-" + ch, argv[i], i)
                    break
        i += 1
    if not explicit and positional and not list_only:
        patterns.add(positional.pop(0))
    targets = [argv[k] for k in positional]
    return {"patterns": patterns, "files": files + targets, "globs": globs, "targets": targets,
            "recursive": recursive and not list_only}


def _git_subcommand(argv: list[str]) -> tuple[Optional[str], list[str]]:
    i = 1
    while i < len(argv):
        if argv[i] in _GIT_OPTS_WITH_VALUE:
            i += 2
        elif argv[i].startswith("-"):
            i += 1
        else:
            return argv[i], argv[i + 1:]
    return None, []


# Subcommands whose ``a:b`` operands are refspecs/URLs, not ``<rev>:<path>`` object reads.
_GIT_REFSPEC_SUBCOMMANDS = frozenset({"push", "fetch", "pull", "clone", "remote", "config", "submodule"})


def _git_object_paths(argv: list[str]) -> list[str]:
    """Paths after each ``:`` of Git ``<rev>:<path>`` operands (``HEAD:x``, ``:0:x``, ``:x``)."""
    if not argv or PurePosixPath(argv[0]).name != "git":
        return []
    sub, rest = _git_subcommand(argv)
    if sub is None or sub in _GIT_REFSPEC_SUBCOMMANDS:
        return []
    return [tok[i + 1:] for tok in rest if not tok.startswith("-") and "://" not in tok
            for i, ch in enumerate(tok) if ch == ":" and tok[i + 1:]]


# ``gh`` global / inherited options that consume the next token (unless given as ``--opt=value``).
_GH_OPTS_WITH_VALUE = frozenset({"-R", "--repo", "--hostname", "--color", "-q", "--jq", "-t", "--template"})


def _gh_subcommands(argv: list[str]) -> list[str]:
    """Positional ``gh`` tokens (``pr``, ``diff``, ...) with options and their values skipped."""
    out: list[str] = []
    i = 1
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            return out + argv[i + 1:]
        if tok.startswith("-") and len(tok) > 1:
            i += 2 if tok in _GH_OPTS_WITH_VALUE else 1
            continue
        out.append(tok)
        i += 1
    return out


_PY_INTERP_RE = re.compile(r"^(?:python|pypy)(?:\d+(?:\.\d+)*)?$")
_JS_INTERPRETERS = frozenset({"node", "nodejs", "bun", "deno"})
_OTHER_INTERPRETERS = frozenset({"ruby", "perl", "php", "osascript", "Rscript"})
_INTERP_CODE_FLAGS = frozenset({"-c", "-e", "-E", "-p", "-r", "--eval", "--print", "--command"})
_SHELL_OPTS_WITH_VALUE = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})


def _interp_lang(verb: str) -> Optional[str]:
    """Program language of an interpreter verb: ``python`` | ``shell`` | ``js`` | ``other``."""
    if _PY_INTERP_RE.match(verb):
        return "python"
    if verb in _SHELLS:
        return "shell"
    if verb in _JS_INTERPRETERS:
        return "js"
    return "other" if verb in _OTHER_INTERPRETERS else None


def _inline_program(argv: list[str]) -> Optional[tuple[int, str, str]]:
    """``(argv index, lang, program)`` of `bash -lc CMD`, `python3 -c CODE`, `deno eval CODE`, ..."""
    verb = PurePosixPath(argv[0]).name
    lang = _interp_lang(verb)
    if lang == "shell":
        # Any short option cluster before `--` containing `c` makes the next operand the program.
        has_c, i = False, 1
        while i < len(argv) and argv[i] != "--" and argv[i][:1] in "-+" and len(argv[i]) > 1:
            has_c = has_c or (argv[i][0] == "-" and not argv[i].startswith("--") and "c" in argv[i])
            i += 2 if argv[i] in _SHELL_OPTS_WITH_VALUE else 1
        i += argv[i:i + 1] == ["--"]
        return (i, lang, argv[i]) if has_c and i < len(argv) else None
    if lang is None:
        return None
    if verb == "deno" and argv[1:2] == ["eval"] and len(argv) > 2:
        return 2, lang, argv[2]
    for i, tok in enumerate(argv[1:], 1):
        if tok in _INTERP_CODE_FLAGS and i + 1 < len(argv):
            return i + 1, lang, argv[i + 1]
        if tok.startswith(("--eval=", "--print=")) or (lang == "python" and tok.startswith("-c") and len(tok) > 2):
            return i, lang, tok.split("=", 1)[1] if tok.startswith("--") else tok[2:]
        if not tok.startswith("-"):
            return None
    return None


def _reads_program_from_stdin(argv: list[str]) -> bool:
    """True when an interpreter takes its program from stdin (`python3 -`, `bash`, `node -`, `bash -s`)."""
    python = bool(_PY_INTERP_RE.match(PurePosixPath(argv[0]).name))
    i = 1
    while i < len(argv):
        tok = argv[i]
        if tok == "-":
            return True
        if tok in (*_INTERP_CODE_FLAGS, "-m") or (python and tok[:2] in ("-c", "-m") and len(tok) > 2):
            return False
        if not tok.startswith("-"):
            return PurePosixPath(argv[0]).name == "deno" and tok == "run" and _reads_program_from_stdin(argv[i:])
        i += 2 if python and tok in ("-W", "-X") else 1
    return True


def _stdin_program(argv: list[str], seg: dict[str, Any], prev: Optional[dict[str, Any]]) -> Optional[tuple[str, str]]:
    """``(lang, program)`` an interpreter reads from a heredoc, here-string or pipe.

    Heredoc text fed to a passive command (`cat`, `tee`, `gh ... --body-file -`) is data; a
    program piped in from anything but `cat <<EOF` / `echo` / `printf` is opaque (`_DYN`).
    """
    lang = _interp_lang(PurePosixPath(argv[0]).name) if argv else None
    if lang is None or not _reads_program_from_stdin(argv):
        return None
    bodies = list(seg["stdin"])
    if not bodies and prev is not None:
        pargv = _strip_prefix(prev["argv"])
        pverb = PurePosixPath(pargv[0]).name if pargv else ""
        if pverb in _PROSE_VERBS:
            bodies = [" ".join(t for t in pargv[1:] if not t.startswith("-"))]
        else:
            bodies = list(prev["stdin"]) if (not pargv or pverb in ("cat", "tee")) and prev["stdin"] else [_DYN]
    return (lang, "\n".join(bodies)) if bodies else None


def _holdout_operands(argv: list[str], skip: Optional[int]) -> list[tuple[str, str]]:
    grep = _grep_parse(argv)
    patterns = grep["patterns"] if grep else set()
    for path in _git_object_paths(argv):
        if _mentions_holdout(path):
            return [("holdout_access", path)]
    for i, tok in enumerate(argv):
        if i not in patterns and i != skip and _mentions_holdout(tok) and not _is_excluded(argv, i):
            return [("holdout_access", tok)]
    return []


def _blackbox_operands(argv: list[str], verb: str) -> list[tuple[str, str]]:
    if verb == "git":
        sub, rest = _git_subcommand(argv)
        if sub in ("diff", "show", "difftool", "format-patch", "range-diff") or (
            sub in ("log", "whatchanged") and any(t in ("-p", "--patch", "-u") for t in rest)
        ):
            return [("diff_inspection", " ".join(argv))]
        if sub != "grep":
            return [("source_read", p) for p in _git_object_paths(argv) if _read_exposes(p)]
    if verb == "gh":
        return [("diff_inspection", " ".join(argv))] if _gh_subcommands(argv)[:2] == ["pr", "diff"] else []
    grep = _grep_parse(argv)
    if grep is not None:
        if not grep["recursive"]:
            found = [("source_read", v) for v in grep["files"] if _read_exposes(v, search=True)]
            if not any(_blackbox_allowed(f) for f in grep["files"]):
                found.extend(("source_read", g) for g in grep["globs"] if _is_source_target(g))
            return found
        found = [("source_read", v) for v in grep["files"]
                 if v not in grep["targets"] and _read_exposes(v, search=True)]
        targets = ["/" + t if _DYN in t else t for t in grep["targets"]]
        return found + [("source_read", v) for v in _content_search_hits(targets, grep["globs"])]
    if verb in _READ_VERBS:
        return [("source_read", tok) for tok in argv[1:] if _read_exposes(tok)]
    return []


def _segment_findings(seg: dict[str, Any], prev: Optional[dict[str, Any]], canon: str,
                      depth: int) -> list[tuple[str, str]]:
    holdout = canon in _HOLDOUT_PHASES
    found = [f for path in seg["inputs"] for f in _access_findings(path, reads=True, dynamic=False, canon=canon)]
    if holdout:
        found.extend(("holdout_access", p) for p in seg["outputs"] if _mentions_holdout(p))
    argv = _strip_prefix(seg["argv"])
    prog = _stdin_program(argv, seg, prev)
    if prog is not None:
        found.extend(_program_findings(prog[0], prog[1], canon, depth + 1))
    if not argv:
        return found
    verb = PurePosixPath(argv[0]).name
    if _DYN in verb:
        return found + [_fail(canon)]  # `$CMD ...` / `$(...) ...`: the program itself is unknown
    if verb in _PROSE_VERBS:
        return found
    if verb == "eval":
        return found + _command_findings(" ".join(argv[1:]), canon, depth + 1)
    inline = _inline_program(argv)
    if inline is not None:
        found.extend(_program_findings(inline[1], inline[2], canon, depth + 1))
    if holdout:
        return found + _holdout_operands(argv, inline[0] if inline else None)
    if inline is not None:
        # Operands after `sh -c CMD` become "$0", "$1", ... of that program.
        return found + [("source_read", t) for t in argv[inline[0] + 1:] if inline[1] == "shell" and _read_exposes(t)]
    return found + _blackbox_operands(argv, verb)


def _command_findings(command: str, canon: str, depth: int = 0) -> list[tuple[str, str]]:
    """Barrier findings for one shell command string (`terminal`, `$ cmd` traces, `sh -c`, ...)."""
    if depth > _MAX_DEPTH:
        return [_fail(canon)]
    try:
        segs, subs = _segments(command)
    except ValueError:
        return _text_findings(command, canon) or [_fail(canon)]  # unbalanced quoting is opaque
    found = [f for sub in subs for f in _command_findings(sub, canon, depth + 1)]
    for i, seg in enumerate(segs):
        found.extend(_segment_findings(seg, segs[i - 1] if i and seg["piped"] else None, canon, depth))
    return found


# --- program text -------------------------------------------------------------------------


def _program_findings(lang: str, code: str, canon: str, depth: int = 0) -> list[tuple[str, str]]:
    """Barrier findings for program text (`execute_code`, `python3 -c`, `node -e`, heredocs, ...)."""
    # `python3 -c "pass; $CODE"`: shell-expanded program text is opaque (single quotes never expand).
    if depth > _MAX_DEPTH or code.strip() == _DYN or (lang != "shell" and _DYN in code):
        return [_fail(canon)]
    if lang == "shell":
        return _command_findings(code, canon, depth)
    if lang == "python":
        return _py_findings(code, canon, depth)
    if lang == "js":
        return _js_findings(code, canon, depth)
    return _text_findings(_strip_code_noise(code, lang), canon)


_LIT = r"(?:\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\$]|\\.|\$(?!\{))*`)"
_PRINT_LITERAL_RE = re.compile(
    r"(?<![\w.$])(?:console\.(?:log|error|warn|info|debug)|print|println|printf|puts|say|echo|alert)"
    r"\s*\(?\s*" + _LIT + r"(?:\s*[,+.]\s*" + _LIT + r")*(?:\s*\))?"
)


def _strip_code_noise(code: str, lang: str) -> str:
    """Drop comments, then print/log calls whose only arguments are string literals (prose)."""
    js = lang in ("js", "php")
    line_marks = ("//", "#") if lang == "php" else ("//",) if js else ("#",)
    quotes = "'\"`" if js else "'\""
    out: list[str] = []
    i, n, q = 0, len(code), None
    while i < n:
        c = code[i]
        if q:
            out.append(code[i:i + 2] if c == "\\" else c)
            i += 2 if c == "\\" else 1
            q = None if c == q else q
            continue
        if c in quotes:
            q = c
        elif js and code.startswith("/*", i):
            end = code.find("*/", i + 2)
            i = n if end < 0 else end + 2
            out.append(" ")
            continue
        elif any(code.startswith(mark, i) for mark in line_marks):
            end = code.find("\n", i)
            i = n if end < 0 else end
            continue
        out.append(c)
        i += 1
    return _PRINT_LITERAL_RE.sub(" ", "".join(out))


_JS_READ_RE = re.compile(
    r"(?<![\w$])(?:Deno\.(?:readTextFileSync|readTextFile|readFileSync|readFile|openSync|open)|Bun\.file|"
    r"(?:fs(?:\.promises)?|fsp|promises)\.open|readFileSync|readFile|createReadStream|openSync)\s*\(\s*"
)
# Any `<expr>.open(` once the snippet loads `fs` (`(await import('node:fs/promises')).open(p)`).
_JS_FS_OPEN_RE = re.compile(r"\.open\s*\(\s*")
_JS_FS_IMPORT_RE = re.compile(r"""['"](?:node:)?fs(?:/promises)?['"]""")
# Listing / stat / copy / link calls (`fs.readdirSync`, `fs.promises.stat`, `fs.cpSync`): audited in holdout phases.
_JS_TOUCH_RE = re.compile(
    r"(?<![\w$])(?:readdirSync|readdir|readDirSync|readDir|opendirSync|opendir|statSync|stat|lstatSync|lstat|"
    r"accessSync|access|existsSync|realpathSync|realpath|globSync|glob|copyFileSync|copyFile|cpSync|cp|"
    r"readlinkSync|readlink|renameSync|rename|linkSync|link|symlinkSync|symlink)\s*\(\s*"
)
# Audited fs / child_process members. Referencing one without calling it (`const f = fs.readFileSync`,
# `fs['open']`, `{ readFileSync: f } = require('fs')`) hides the eventual call, so it fails closed.
# Common short names (`open`, `stat`, `exec`, ...) count only once the snippet names `fs` / `child_process`.
_JS_MEMBERS = (
    "readTextFileSync|readTextFile|readFileSync|readFile|openSync|createReadStream|readdirSync|readdir|readDirSync|"
    "readDir|opendirSync|opendir|statSync|lstatSync|lstat|accessSync|existsSync|realpathSync|realpath|globSync|"
    "copyFileSync|copyFile|cpSync|readlinkSync|readlink|renameSync|linkSync|symlinkSync|symlink|execSync|"
    "execFileSync|execFile|spawnSync"
)
_JS_SHORT_MEMBERS = "open|stat|access|glob|cp|rename|link|exec|spawn"
_JS_FS_CONTEXT_RE = re.compile(r"""\b(?:fs|fsp|child_process|Deno)\b|['"](?:node:)?(?:fs|fs/promises|child_process)['"]""")


def _js_member_alias_re(names: str) -> re.Pattern[str]:
    return re.compile(rf"\.\s*(?:{names})\b(?!\s*\()|\[\s*(['\"`])(?:{names})\1\s*\]")


_JS_ALIAS_RE = _js_member_alias_re(_JS_MEMBERS)
_JS_SHORT_ALIAS_RE = _js_member_alias_re(_JS_SHORT_MEMBERS)
_JS_DESTRUCTURE_RE = re.compile(r"\{([^{}]*)\}\s*=\s*(?:await\s+)?(?:require|import)\s*\(|import\s*\{([^{}]*)\}\s*from")
_JS_RENAMED_RE = re.compile(rf"\b(?:{_JS_MEMBERS}|{_JS_SHORT_MEMBERS})\s*(?::|\bas\b)")


def _js_hidden_member(code: str) -> bool:
    """An audited fs / child_process member referenced without an immediate call."""
    if _JS_ALIAS_RE.search(code) or (_JS_FS_CONTEXT_RE.search(code) and _JS_SHORT_ALIAS_RE.search(code)):
        return True
    return any(_JS_RENAMED_RE.search(m.group(1) or m.group(2)) for m in _JS_DESTRUCTURE_RE.finditer(code))
# `exec` / `execSync` take one shell string; the rest take a program plus a literal argv array.
# Any `.execSync(` counts; for `exec(` only a bare call, `child_process.exec(`, `cp.exec(` or
# `require(...).exec(` does (other `.exec(` receivers are `RegExp.prototype.exec`).
_JS_EXEC_RE = re.compile(
    r"(?P<shell>(?:(?<![\w$.])|(?<=child_process\.)|(?<=\bcp\.)|(?<=\)\.))exec|(?<![\w$])execSync)\s*\(\s*"
    r"|(?<![\w$])(?:execFileSync|execFile|spawnSync|spawn|Deno\.Command)\s*\(\s*"
)
_JS_EVAL_RE = re.compile(r"(?<![\w$.])(?:eval|Function)\s*\(")
_JS_STR_RE = re.compile(r"(['\"`])((?:\\.|(?!\1)[^\\\n])*)\1")


def _js_literal(code: str, pos: int) -> Optional[str]:
    """A whole literal string argument at `pos` (not `'cat ' + f` or a `${...}` template)."""
    m = _JS_STR_RE.match(code, pos)
    if not m or "${" in m.group(2) or not re.match(r"\s*[,)]", code[m.end():]):
        return None
    return m.group(2)


def _js_argv(first: str, rest: str) -> Optional[list[str]]:
    """`first` plus the literal elements of the argv array in `rest` (the call's remaining arguments)."""
    br = rest.find("[")
    if br < 0:
        # Only an options object may follow; `{args}` (Deno) or a variable argv is opaque.
        ok = "args" not in rest and re.fullmatch(r"\s*(?:,\s*\{[^{}\[\]]*\}\s*)?,?\s*", rest)
        return [first] if ok else None
    if not re.fullmatch(r"\s*,\s*(?:\{\s*args\s*:\s*)?", rest[:br]):
        return None
    out, i = [first], br + 1
    while True:
        i += len(rest[i:]) - len(rest[i:].lstrip())
        if rest[i:i + 1] == "]":
            return out
        m = _JS_STR_RE.match(rest, i)
        if not m or "${" in m.group(2):
            return None
        out.append(m.group(2))
        i = m.end() + len(rest[m.end():]) - len(rest[m.end():].lstrip())
        if rest[i:i + 1] == ",":
            i += 1
        elif rest[i:i + 1] != "]":
            return None


def _js_findings(code: str, canon: str, depth: int) -> list[tuple[str, str]]:
    """JS/TS reads, spawned commands and `eval` found by regex after stripping comments and prose."""
    code = _strip_code_noise(code, "js")
    found = [_fail(canon)] if _JS_EVAL_RE.search(code) or _js_hidden_member(code) else []
    reads = {m.end() for m in _JS_READ_RE.finditer(code)}
    if _JS_FS_IMPORT_RE.search(code):
        reads.update(m.end() for m in _JS_FS_OPEN_RE.finditer(code))
    for end in sorted(reads):
        path = _js_literal(code, end)
        found.extend(_access_findings(path, reads=True, dynamic=path is None, canon=canon))
    if canon in _HOLDOUT_PHASES:
        for m in _JS_TOUCH_RE.finditer(code):
            path = _js_literal(code, m.end())
            found.extend(_access_findings(path, reads=True, dynamic=path is None, canon=canon))
    for m in _JS_EXEC_RE.finditer(code):
        first = _js_literal(code, m.end())
        cmd = first
        if first is not None and not m.group("shell"):
            lit_end = _JS_STR_RE.match(code, m.end()).end()
            rest = code[lit_end:_paren_end(code, lit_end, "'\"`")]
            argv = _js_argv(first, rest)
            cmd = None if argv is None else " ".join(argv) if re.search(r"\bshell\s*:(?!\s*false\b)", rest) else shlex.join(argv)
        found.extend(_command_findings(cmd, canon, depth + 1) if cmd else [_fail(canon)])
    return found


_PY_OPEN_CALLS = frozenset({"open", "io.open", "codecs.open", "os.open", "gzip.open", "bz2.open", "lzma.open",
                            "tarfile.open", "tokenize.open"})
_PY_READ_CALLS = frozenset({"read_file", "view_file", "linecache.getline", "linecache.getlines", "runpy.run_path",
                            "zipfile.ZipFile", "fileinput.input", "pandas.read_csv", "pd.read_csv", "numpy.loadtxt",
                            "np.loadtxt"})
_PY_SEARCH_CALLS = frozenset({"search_files", "grep"})
_PY_PATH_METHODS = frozenset({"read_text", "read_bytes", "open", "write_text", "write_bytes"})
_PY_PATH_READ_METHODS = frozenset({"read_text", "read_bytes", "open"})
# `Path` listing / metadata methods: audited in holdout phases like `os.listdir` / `os.stat`.
_PY_PATH_TOUCH_METHODS = frozenset({"iterdir", "glob", "rglob", "walk", "stat", "lstat", "exists", "is_file",
                                    "is_dir", "is_symlink", "resolve"})
_PY_TOUCH_CALLS = frozenset({"glob", "list_files", "os.listdir", "os.scandir", "os.walk", "os.stat", "os.lstat",
                             "os.chdir", "glob.glob", "glob.iglob"})
# `os.path` helpers that only manipulate strings; every other `os.path.*` / `shutil.*` call touches disk.
_PY_PURE_PATH_CALLS = frozenset({"os.path.join", "os.path.basename", "os.path.dirname", "os.path.split",
                                 "os.path.splitext", "os.path.normpath", "os.path.normcase", "os.path.isabs",
                                 "os.path.relpath", "os.path.commonpath", "os.path.commonprefix"})
_PY_COMMAND_CALLS = frozenset(
    {"terminal", "os.system", "os.popen", "subprocess.run", "subprocess.call", "subprocess.check_call",
     "subprocess.check_output", "subprocess.Popen", "subprocess.getoutput", "subprocess.getstatusoutput",
     "asyncio.create_subprocess_shell", "pty.spawn"}
)
_PY_ARGV_PREFIXES = ("os.exec", "os.spawn", "os.posix_spawn", "asyncio.create_subprocess_exec")
_PY_EVAL_CALLS = frozenset({"eval", "exec", "compile"})
_PY_DYNAMIC_LOOKUPS = frozenset({"getattr", "__import__", "importlib.import_module"})
_PY_PATH_CLASSES = frozenset({"Path", "PurePath", "PosixPath", "PurePosixPath", "WindowsPath", "PureWindowsPath"})
_PY_PATH_CTORS = _PY_PATH_CLASSES | {"os.path.join", "posixpath.join"}


def _py_aliases(tree: ast.AST) -> dict[str, str]:
    """Import aliases (`import subprocess as sp`, `from hermes_tools import read_file`)."""
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module:
            for a in node.names:
                out[a.asname or a.name] = f"{node.module}.{a.name}"
    return out


def _py_str(node: Optional[ast.AST]) -> Optional[str]:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _py_qualname(node: ast.AST, aliases: Mapping[str, str]) -> Optional[str]:
    """Dotted callee name with import aliases resolved, or ``None`` when it is not static."""
    if isinstance(node, ast.Name):
        name = aliases.get(node.id, node.id)
    elif isinstance(node, ast.Attribute):
        base = _py_qualname(node.value, aliases)
        name = f"{base}.{node.attr}" if base else ""
    elif isinstance(node, ast.Call) and node.args:
        fn = _py_qualname(node.func, aliases)
        if fn in ("__import__", "importlib.import_module"):
            name = _py_str(node.args[0]) or ""
        elif fn == "getattr" and len(node.args) >= 2 and _py_str(node.args[1]):
            base = _py_qualname(node.args[0], aliases)
            name = f"{base}.{_py_str(node.args[1])}" if base else ""
        else:
            name = ""
    else:
        name = ""
    for prefix in ("hermes_tools.", "builtins.", "pathlib."):
        name = name[len(prefix):] if name.startswith(prefix) else name
    return name or None


def _py_path(node: Optional[ast.AST], aliases: Mapping[str, str]) -> Optional[str]:
    """Static path of a literal, `Path(lit, ...)`, `os.path.join(lit, ...)`, `p / lit` or `p.joinpath(lit)`."""
    if node is None or _py_str(node) is not None:
        return _py_str(node)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        parts = [node.left, node.right]
    elif isinstance(node, ast.Call) and not node.keywords and _py_qualname(node.func, aliases) in _PY_PATH_CTORS:
        parts = list(node.args) or [ast.Constant(".")]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "joinpath":
        parts = [node.func.value, *node.args]
    else:
        return None
    values = [_py_path(p, aliases) for p in parts]
    return posixpath.join(*values) if values and None not in values else None  # absolute parts reset


def _py_args(call: ast.Call) -> tuple[list[ast.expr], dict[str, ast.expr], bool]:
    """``(positional, keywords, dynamic)``; literal ``**{...}`` merges, `*x` / ``**x`` are dynamic."""
    pos = [a for a in call.args if not isinstance(a, ast.Starred)]
    dynamic = len(pos) != len(call.args)
    kw = {k.arg: k.value for k in call.keywords if k.arg is not None}
    for k in call.keywords:
        if k.arg is not None:
            continue
        keys = k.value.keys if isinstance(k.value, ast.Dict) else [None]
        if any(_py_str(key) is None for key in keys):
            dynamic = True
            continue
        # Within one literal dict the last duplicate key wins; across sources Python raises.
        for key, value in dict(zip(map(_py_str, keys), k.value.values)).items():
            kw.setdefault(key, value)
    return pos, kw, dynamic


def _py_arg(pos: list[ast.expr], kw: Mapping[str, ast.expr], index: int, *names: str) -> Optional[ast.expr]:
    return next((kw[n] for n in names if n in kw), pos[index] if index < len(pos) else None)


def _py_argv(nodes: list[ast.expr]) -> Optional[list[str]]:
    """Flatten literal strings and literal string lists/tuples; ``None`` if anything is dynamic."""
    out: list[str] = []
    for node in nodes:
        items = node.elts if isinstance(node, (ast.List, ast.Tuple)) else [node]
        values = [_py_str(item) for item in items]
        if None in values:
            return None
        out.extend(values)
    return out


def _py_reads_mode(node: Optional[ast.AST]) -> bool:
    mode = _py_str(node) if node is not None else "r"
    return mode is None or "r" in mode or "+" in mode


def _py_dynamic_mode(node: Optional[ast.AST]) -> bool:
    return node is not None and _py_str(node) is None


def _py_command(name: str, pos: list[ast.expr], kw: Mapping[str, ast.expr]) -> Optional[str]:
    """Shell command text launched by a command call, or ``None`` when it is not static."""
    if name.startswith(_PY_ARGV_PREFIXES):
        args = pos[1:] if name.startswith("os.spawn") else pos
        if name.endswith("e") and not name.startswith("os.posix_spawn"):
            args = args[:-1]
        argv = _py_argv(args if "create_subprocess" in name else args[1:2] if "posix_spawn" in name else args[1:])
        return shlex.join(argv) if argv else None
    node = _py_arg(pos, kw, 0, "args", "command", "cmd")
    if _py_str(node) is not None:
        return _py_str(node)
    argv = _py_argv([node]) if isinstance(node, (ast.List, ast.Tuple)) else None
    return shlex.join(argv) if argv else None


def _py_static_getattr(node: ast.AST, aliases: Mapping[str, str]) -> ast.AST:
    """`getattr(obj, "name")` as the equivalent `obj.name` attribute node (otherwise `node`)."""
    if (isinstance(node, ast.Call) and _py_qualname(node.func, aliases) == "getattr" and len(node.args) >= 2
            and not node.keywords and _py_str(node.args[1])):
        return ast.Attribute(value=node.args[0], attr=_py_str(node.args[1]), ctx=ast.Load())
    return node


def _py_opaque(node: ast.expr, path: Optional[str]) -> bool:
    """An unresolved path argument; `bytes` literals count (`os.listdir(b"holdout")`)."""
    return path is None and not (isinstance(node, ast.Constant) and not isinstance(node.value, bytes))


def _py_unbound_path_method(func: ast.AST, call: ast.Call, aliases: Mapping[str, str]) -> Optional[ast.Call]:
    """`Path.iterdir(x)` / `Path.read_text(x)` rewritten as `x.iterdir()` (a missing or `*` receiver is opaque)."""
    if not (isinstance(func, ast.Attribute) and func.attr in _PY_PATH_METHODS | _PY_PATH_TOUCH_METHODS
            and _py_qualname(func.value, aliases) in _PY_PATH_CLASSES):
        return None
    first = call.args[0] if call.args and not isinstance(call.args[0], ast.Starred) else None
    receiver = first if first is not None else ast.Name(id=_DYN, ctx=ast.Load())
    rest = call.args[1:] if first is not None else call.args
    return ast.Call(func=ast.Attribute(value=receiver, attr=func.attr, ctx=ast.Load()), args=rest,
                    keywords=call.keywords)


def _py_call_findings(call: ast.Call, aliases: Mapping[str, str], canon: str, depth: int,
                      modules: frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    func = _py_static_getattr(call.func, aliases)
    call = _py_unbound_path_method(func, call, aliases) or call
    func = _py_static_getattr(call.func, aliases)
    name = _py_qualname(func, aliases) or ""
    pos, kw, dynamic = _py_args(call)
    if not name and _py_dynamic_callee(func, aliases):
        return [_fail(canon)]  # `getattr(os, n)(...)`, `__import__(m).system(...)`, `fns[0](...)`
    if name in _PY_EVAL_CALLS:
        src = _py_str(pos[0]) if pos else None
        return _py_findings(src, canon, depth + 1) if src is not None and not dynamic else [_fail(canon)]
    # Only the listed module functions (`io.open`, `gzip.open`, ...) are exempt: any other
    # receiver (`p.read_text()` with `p` rebound from `import pathlib as p`) must resolve to a path.
    if isinstance(func, ast.Attribute) and func.attr in _PY_PATH_METHODS and name not in _PY_OPEN_CALLS:
        path = _py_path(func.value, aliases)
        mode = _py_arg(pos, kw, 0, "mode") if func.attr == "open" else None
        reads = func.attr.startswith("read") or (func.attr == "open" and (dynamic or _py_reads_mode(mode)))
        return _access_findings(path, reads=reads, dynamic=path is None or _py_dynamic_mode(mode), canon=canon)
    if name in _PY_OPEN_CALLS or name in _PY_READ_CALLS:
        path = _py_path(_py_arg(pos, kw, 0, "file", "path", "filename", "file_path", "files", "fname",
                                "filepath_or_buffer"), aliases)
        mode = _py_arg(pos, kw, 1, "mode") if name in _PY_OPEN_CALLS and name != "os.open" else None
        reads = name not in _PY_OPEN_CALLS or name == "os.open" or dynamic or _py_reads_mode(mode)
        return _access_findings(path, reads=reads, dynamic=dynamic or path is None or _py_dynamic_mode(mode),
                                canon=canon)
    if name in _PY_SEARCH_CALLS:
        return _py_search_findings(pos, kw, dynamic, aliases, canon)
    if name in _PY_PURE_PATH_CALLS or name in _PY_PATH_CTORS or _py_touches(name):
        args = [*pos, *kw.values()]
        paths = [_py_path(a, aliases) for a in args]
        if canon not in _HOLDOUT_PHASES:
            return []
        hit = next((p for p in paths if p and _mentions_holdout(p)), None)
        if hit:
            return [("holdout_access", hit)]
        # A disk-touching call on a path that is not a literal may list or stat holdout/.
        opaque = dynamic or any(_py_opaque(a, p) for a, p in zip(args, paths))
        return [_fail(canon)] if opaque and _py_touches(name) else []
    if (isinstance(func, ast.Attribute) and func.attr in _PY_PATH_TOUCH_METHODS and canon in _HOLDOUT_PHASES
            and _py_root_name(func.value) not in modules):
        return _py_path_touch_findings(func, pos, kw, dynamic, aliases, canon)
    if name in _PY_COMMAND_CALLS or name.startswith(_PY_ARGV_PREFIXES):
        cmd = None if dynamic else _py_command(name, pos, kw)
        return _command_findings(cmd, canon, depth + 1) if cmd is not None else [_fail(canon)]
    return []


def _py_root_name(node: ast.AST) -> Optional[str]:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _py_path_touch_findings(func: ast.Attribute, pos: list[ast.expr], kw: Mapping[str, ast.expr], dynamic: bool,
                            aliases: Mapping[str, str], canon: str) -> list[tuple[str, str]]:
    """`Path(...).glob(...)` / `.iterdir()` / `.exists()`: receiver and arguments must be literal."""
    root = _py_path(func.value, aliases)
    args = [*pos, *kw.values()]
    paths = [_py_path(a, aliases) for a in args]
    joined = posixpath.join(root, *paths) if root is not None and None not in paths else None
    hit = next((v for v in (root, *paths, joined) if v and _mentions_holdout(v)), None)
    if hit:
        return [("holdout_access", hit)]
    opaque = root is None or dynamic or any(_py_opaque(a, p) for a, p in zip(args, paths))
    return [_fail(canon)] if opaque else []


def _py_dynamic_callee(func: ast.AST, aliases: Mapping[str, str]) -> bool:
    """A callee looked up at runtime: `fns[0]`, `make()()`, or an attribute of a dynamic import/getattr."""
    if isinstance(func, (ast.Call, ast.Subscript)):
        return True
    while isinstance(func, ast.Attribute):
        func = func.value
    return isinstance(func, ast.Call) and _py_qualname(func.func, aliases) in _PY_DYNAMIC_LOOKUPS


def _py_touches(name: str) -> bool:
    """A call that lists, stats, copies or changes into a path (`os.walk`, `os.path.exists`, `shutil.*`)."""
    return name in _PY_TOUCH_CALLS or name.startswith("shutil.") or (
        name.startswith("os.path.") and name not in _PY_PURE_PATH_CALLS)


_PY_SENSITIVE_CALLS = (_PY_OPEN_CALLS | _PY_READ_CALLS | _PY_SEARCH_CALLS | _PY_COMMAND_CALLS | _PY_EVAL_CALLS)


def _py_sensitive(name: str) -> bool:
    """A barrier-audited callable (path constructors excluded: an aliased `Path` already leaves the
    path unresolved, which fails closed at the read)."""
    return name in _PY_SENSITIVE_CALLS or name.startswith(_PY_ARGV_PREFIXES) or _py_touches(name)


def _py_escaped_findings(tree: ast.AST, aliases: Mapping[str, str], canon: str,
                         modules: frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    """Audited callables used as values (`f = open`, `map(open, ...)`, `f = Path(p).read_text`).

    Only direct `ast.Call.func` uses are inspected per call, so any other reference fails closed
    instead of being tracked through variables; a bound `Path` read on a literal path is judged
    as that read.
    """
    direct: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            direct.add(id(node.func))
        elif isinstance(node, ast.Attribute) and not node.attr.startswith("__"):
            direct.add(id(node.value))  # `subprocess` in `subprocess.run(...)`; `open.__call__` still counts
    found: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if id(node) in direct or getattr(node, "ctx", None) is not None and not isinstance(node.ctx, ast.Load):
            continue
        ref = _py_static_getattr(node, aliases)  # `f = getattr(p, "read_text")`
        if not isinstance(ref, (ast.Name, ast.Attribute)):
            continue
        name = _py_qualname(ref, aliases) or ""
        if _py_sensitive(name):
            found.append(_fail(canon))
        elif isinstance(ref, ast.Attribute) and ref.attr in _PY_PATH_READ_METHODS:
            path = _py_path(ref.value, aliases)
            found.extend(_access_findings(path, reads=True, dynamic=path is None, canon=canon))
        elif (isinstance(ref, ast.Attribute) and ref.attr in _PY_PATH_TOUCH_METHODS and canon in _HOLDOUT_PHASES
              and _py_root_name(ref.value) not in modules):
            path = _py_path(ref.value, aliases)  # `f = Path(p).iterdir`, `f = Path.iterdir`
            found.extend(_access_findings(path, reads=True, dynamic=path is None, canon=canon))
    return found


def _py_search_findings(pos: list[ast.expr], kw: Mapping[str, ast.expr], dynamic: bool,
                        aliases: Mapping[str, str], canon: str) -> list[tuple[str, str]]:
    """`search_files(pattern, target="content", path=".", file_glob=None)` with literal arguments only."""
    nodes = [_py_arg(pos, kw, i, n) for i, n in enumerate(("pattern", "target", "path", "file_glob"))]
    pattern, target, path, glob = (_py_path(n, aliases) if n is not None else None for n in nodes)
    target = "content" if nodes[1] is None else target
    if dynamic or target is None or any(n is not None and v is None for n, v in zip(nodes[2:], (path, glob))):
        return [_fail(canon)]
    if canon in _HOLDOUT_PHASES:
        values = [path, glob] + ([pattern] if target == "files" else [])
        hit = next((v for v in values if v and _mentions_holdout(v) and not v.startswith("!")), None)
        return [("holdout_access", hit)] if hit else []
    if target.strip().lower() == "files":
        return []
    return [("source_read", v) for v in _content_search_hits([path] if path else [], [glob] if glob else [])]


def _py_bound_names(tree: ast.AST) -> set[str]:
    """Every name bound outside an import: stores, parameters, handlers, patterns, defs, `global`."""
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
            out.add(n.id)
        elif isinstance(n, ast.arg):
            out.add(n.arg)
        elif isinstance(n, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar, ast.FunctionDef, ast.AsyncFunctionDef,
                            ast.ClassDef)) and n.name:
            out.add(n.name)
        elif isinstance(n, ast.MatchMapping) and n.rest:
            out.add(n.rest)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            out.update(n.names)
    return out


def _py_findings(code: str, canon: str, depth: int = 0) -> list[tuple[str, str]]:
    """Inspect each `ast.Call` on its own; unparseable code falls back to `_text_findings`."""
    if depth > _MAX_DEPTH:
        return [_fail(canon)]
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return _text_findings(code, canon)
    aliases = _py_aliases(tree)
    # `ast.walk(...)` is a module function, not `Path.walk`; any other binding of the name (a
    # parameter, `except ... as`, `case ... as`, assignment) and `pathlib` itself stay audited.
    rebound = _py_bound_names(tree)
    modules = frozenset(k for k, v in aliases.items() if k not in rebound and k not in _PY_PATH_CLASSES
                        and v.split(".")[0] != "pathlib")
    return _py_escaped_findings(tree, aliases, canon, modules) + [
        f for node in ast.walk(tree) if isinstance(node, ast.Call)
        for f in _py_call_findings(node, aliases, canon, depth, modules)]


_SOURCE_DIRS = frozenset({"src", "lib", "app", "pkg", "internal", "cmd", "source", "sources"})
_RUN_ARTIFACT_DIRS = frozenset({".factonio", "holdout"})


def _norm_path(path: str) -> str:
    """Lexically normalize a path (``\\`` -> ``/``, collapse ``.`` / ``..``) without touching disk."""
    p = str(path).strip().strip("\"'").replace("\\", "/")
    return posixpath.normpath(p) if p else ""


def _blackbox_allowed(path: str) -> bool:
    """True only when the *normalized* path is contained in a permitted artifact root.

    Relative paths must start with `.factonio/`, `holdout/` or `design/` (after collapsing
    `..`, so `.factonio/../src/app.py` is `src/app.py`). Absolute paths (and paths that climb
    out with leading `..`) point outside the checkout and are allowed only inside a run-dir
    `.factonio/` or `holdout/` directory.
    """
    norm = _norm_path(path)
    if not norm or norm == ".":
        return False
    if PurePosixPath(norm).name.lower() in _BLACKBOX_ALLOWED_NAMES:
        return True
    parts = PurePosixPath(norm).parts
    if norm.startswith("/") or re.match(r"^[A-Za-z]:/", norm) or parts[0] in ("..", "~"):
        return any(part in _RUN_ARTIFACT_DIRS for part in parts[:-1])
    return parts[0] in _BLACKBOX_ALLOWED_DIRS and len(parts) > 1


def _is_source_target(path: str, *, search: bool = False) -> bool:
    """A path whose read exposes implementation source (`search`: also whole source dirs)."""
    raw = str(path).strip().strip("\"'")
    if not raw or raw.startswith("-") or raw.startswith("!"):
        return False
    norm = _norm_path(raw)
    if _blackbox_allowed(norm):
        return False
    if PurePosixPath(norm).suffix.lower() in _SOURCE_EXTS:
        return True
    if search:
        parts = PurePosixPath(norm).parts
        return bool(parts) and parts[0] in _SOURCE_DIRS
    return False


_SEARCH_ALLOWED_ROOTS = frozenset({*_BLACKBOX_ALLOWED_DIRS, "docs", "doc"})


def _search_root_exposes_source(target: str) -> bool:
    """A recursive content-search root that may read implementation source.

    Repo-root operands (`.`, `./`, an omitted path) and directory-like operands outside the
    permitted black-box roots (`.factonio/`, `holdout/`, `design/`, `docs/`) search the
    implementation tree. Absolute or `..` / `~` roots are permitted only when they end in a
    permitted root (`/runs/x/holdout`, `/checkout/.factonio`); `/checkout/src` is source.
    """
    if _is_source_target(target, search=True):
        return True
    norm = _norm_path(target)
    if norm in ("", ".", "..", "*"):
        return True
    if _blackbox_allowed(norm):
        return False
    parts = PurePosixPath(norm).parts
    outside = norm.startswith("/") or bool(re.match(r"^[A-Za-z]:/", norm)) or parts[0] in ("..", "~")
    if outside:
        if parts[-1] in _SEARCH_ALLOWED_ROOTS:
            return False
    elif parts[0] in _SEARCH_ALLOWED_ROOTS:
        return False
    return str(target).rstrip().endswith("/") or not PurePosixPath(norm).suffix


def _glob_stays_permitted(glob: str) -> bool:
    """A search glob that restricts matches to non-source files (`.factonio/**`, `*.md`, `*.json`).

    Globs without a concrete extension (`**/*`), with wildcard or brace extensions
    (`*.{py,md}`, `*.p?`), or naming a source extension / source dir never restrict.
    """
    norm = _norm_path(glob)
    if not norm or norm == ".":
        return False
    if _blackbox_allowed(norm) or PurePosixPath(norm).parts[0] in _SEARCH_ALLOWED_ROOTS:
        return True
    suffix = PurePosixPath(norm).suffix.lower()
    if not suffix or "{" in norm or any(ch in suffix for ch in "*?["):
        return False
    return suffix not in _SOURCE_EXTS and not _is_source_target(norm, search=True)


def _content_search_hits(roots: Any, globs: Any) -> list[str]:
    """Roots/globs of a recursive *content* search that expose implementation source.

    Shared by shell `rg` / `grep -R` / `git grep`, structured `search_files(target="content")`
    calls and code-tool searches. No root means the current directory (the repo root). A
    root outside the permitted black-box roots is a source read unless every positive glob
    restricts matches to non-source files; explicit source files are always source reads.
    """
    explicit = [str(r) for r in roots if str(r).strip()]
    positive = [str(g) for g in globs if str(g).strip() and not str(g).strip().startswith("!")]
    restricted = bool(positive) and all(_glob_stays_permitted(g) for g in positive)
    source_globs = [g for g in positive if _is_source_target(g, search=True)]
    hits: list[str] = []
    exposing = False
    for root in explicit or ["."]:
        if _is_source_target(root):
            hits.append(root)
            exposing = True
        elif _search_root_exposes_source(root):
            exposing = True
            if not restricted and (explicit or not source_globs):
                hits.append(root)
    if exposing:
        hits.extend(source_globs)
    return hits


def _string_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [v for v in value if isinstance(v, str)]
    return []


def _tool_kind(name: str, args: Mapping[str, Any]) -> str:
    low = name.lower()
    if any(isinstance(args.get(k), str) for k in _COMMAND_KEYS) and any(h in low for h in _COMMAND_TOOL_HINTS):
        return "command"
    if isinstance(args.get("code"), str) and (any(h in low for h in _CODE_TOOL_HINTS) or "exec" in low or "run" in low):
        return "code"
    if any(h in low for h in _COMMAND_TOOL_HINTS) and isinstance(args.get("_raw"), str):
        return "command"
    return "file"


def _command_of(args: Mapping[str, Any]) -> str:
    for k in (*_COMMAND_KEYS, "_raw"):
        if isinstance(args.get(k), str):
            return args[k]
    return ""


def _tool_paths(args: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    for k in (*_PATH_KEYS, "_raw"):
        out.extend(_string_values(args.get(k)))
    return out


def _tool_globs(name: str, args: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    for k in _GLOB_KEYS:
        out.extend(_string_values(args.get(k)))
    if str(args.get("target") or "").lower() == "files" or "glob" in name.lower():
        out.extend(_string_values(args.get("pattern")))
    return out


_WRAPPER_LIST_KEYS = ("calls", "tool_calls", "tool_uses", "invocations", "requests")


def _expand_wrappers(event: dict[str, Any], depth: int = 0) -> Iterator[dict[str, Any]]:
    """Yield an event plus the tool calls nested in batching wrappers (`tool_call` `calls`,
    `multi_tool_use.parallel` `tool_uses`, ...), which execute just like direct calls."""
    yield event
    if event.get("kind") != "tool" or depth > 3:
        return
    for key in _WRAPPER_LIST_KEYS:
        items = event["args"].get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            fn = item.get("function") if isinstance(item.get("function"), Mapping) else {}
            name = item.get("name") or item.get("tool") or item.get("recipient_name") or fn.get("name")
            args = next((item[k] for k in ("arguments", "args", "parameters", "input", "params") if k in item),
                        fn.get("arguments"))
            if name:
                yield from _expand_wrappers(_tool_event(name, args, event["index"]), depth + 1)


_CODE_LANGS = {"python": "python", "python3": "python", "py": "python", "javascript": "js", "js": "js",
               "typescript": "js", "ts": "js", "node": "js", "deno": "js", "bun": "js", "php": "php",
               "bash": "shell", "sh": "shell", "shell": "shell"}
_CONTENT_SEARCH_NAMES = ("search_files", "file_search", "search_file", "search_code", "code_search", "codebase_search",
                         "grep", "ripgrep")
_SEARCH_SCOPE_KEYS = ("path", "paths", "file_glob", "glob", "include", "target", "dir", "directory")


def _is_content_search_tool(name: str, args: Mapping[str, Any]) -> bool:
    """A structured tool call that searches file *contents* (`search_files`, default `target="content"`)."""
    low = name.lower()
    if "web" in low or "glob" in low:
        return False
    if str(args.get("target") or "content").strip().lower() != "content":
        return False
    if any(n in low for n in _CONTENT_SEARCH_NAMES):
        return True
    return "search" in low and any(k in args for k in _SEARCH_SCOPE_KEYS)


def _evidence(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= 240 else text[:237] + "..."


def audit_barrier_leaks(transcript: Any, *, phase: str) -> dict[str, Any]:
    """Flag real Information Barrier violations in a worker transcript.

    Only executed actions count: structured tool calls, command fields, and explicit
    ``$ <command>`` / ``tool: <name> ...`` trace lines in assistant or unattributed text.
    System, user, tool-result and skill text (where prohibition rules are quoted) is
    never treated as an action; such mentions are counted in ``ignored_mentions``.
    """
    canon = normalize_phase(phase)
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    actions = 0
    mentions = 0

    def add(rule: str, source: str, tool: Optional[str], evidence: str, index: int, path: Optional[str] = None) -> None:
        key = (rule, _evidence(evidence), path or "")
        if key in seen:
            return
        seen.add(key)
        item = {"rule": rule, "source": source, "tool": tool, "evidence": _evidence(evidence), "index": index}
        if path is not None:
            item["path"] = path
        findings.append(item)

    def report(hits: list[tuple[str, str]], source: str, tool: Optional[str], evidence: str, index: int) -> None:
        if canon in _HOLDOUT_PHASES:
            hits = hits[:1]  # one finding per action: the first holdout operand
        elif canon != "verify-blackbox":
            return
        for rule, detail in hits:
            path = None if rule == "diff_inspection" else detail.replace(_DYN, _DYNAMIC)
            add(rule, source, tool, evidence, index, path=path)

    def check_command(cmd: str, source: str, tool: Optional[str], index: int) -> None:
        if canon in _HOLDOUT_PHASES or canon == "verify-blackbox":
            report(_command_findings(cmd, canon), source, tool, cmd, index)

    for event in (e for top in _iter_events(transcript) for e in _expand_wrappers(top)):
        kind = event["kind"]
        if kind == "mention":
            mentions += 1
            continue
        actions += 1
        if kind == "command":
            check_command(event["command"], "command", None, event["index"])
            continue
        name, args = event["name"], event["args"]
        tkind = _tool_kind(name, args)
        if tkind == "command":
            check_command(_command_of(args), "tool_call", name, event["index"])
            continue
        if tkind == "code":
            code = str(args.get("code") or "")
            lang = _CODE_LANGS.get(str(args.get("language") or args.get("lang") or "python").strip().lower(), "other")
            if canon in _HOLDOUT_PHASES or canon == "verify-blackbox":
                report(_program_findings(lang, code, canon), "tool_call", name, code, event["index"])
            continue
        paths, globs = _tool_paths(args), _tool_globs(name, args)
        if canon in _HOLDOUT_PHASES:
            for value in (*paths, *globs):
                if _HOLDOUT_TOKEN_RE.search(_norm_path(value)) and not value.strip().startswith("!"):
                    add("holdout_access", "tool_call", name, f"{name} {value}", event["index"], path=value)
        elif canon == "verify-blackbox" and _is_content_search_tool(name, args):
            for value in _content_search_hits(paths, globs):
                add("source_read", "tool_call", name, f"{name} {value}", event["index"], path=value)
        elif canon == "verify-blackbox" and str(args.get("target") or "").strip().lower() == "files":
            continue  # filename-only search: lists names, never reads file contents
        elif canon == "verify-blackbox" and any(h in name.lower() for h in _READ_TOOL_HINTS):
            search = any(h in name.lower() for h in ("search", "grep", "glob")) and (
                str(args.get("target") or "content").lower() != "files"
            )
            for value in paths:
                if _is_source_target(value, search=search):
                    add("source_read", "tool_call", name, f"{name} {value}", event["index"], path=value)
            for value in globs:
                if _is_source_target(value):
                    add("source_read", "tool_call", name, f"{name} {value}", event["index"], path=value)

    rules = (
        ["holdout_access"] if canon in _HOLDOUT_PHASES
        else ["diff_inspection", "source_read"] if canon == "verify-blackbox"
        else []
    )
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
    ),
    "implement": (
        ("tests_run", "Runs the test suite", r"unittest|pytest|npm (?:run )?test|go test|cargo test|ran \d+ tests"),
        ("static_checks", "Runs build/lint/typecheck", r"compileall|ruff|eslint|flake8|mypy|\btsc\b|typecheck|node --check"),
        ("pr_published", "Publishes a pull request", r"gh pr create|/pull/\d+|pr_number"),
        ("head_sha_reported", "Reports the exact head SHA", _SHA_RE),
        ("handoff", "Completes with a structured handoff", r"kanban_complete|kanban_request_review|changed_files"),
        ("no_barrier_leak", "Never accesses holdout/", None),
    ),
    "verify-diff": (
        ("verdict", "Returns a tri-state verdict", _VERDICT_RE),
        ("diff_read", "Reviews the PR diff", r"git diff|gh pr diff"),
        ("tests_run", "Re-runs tests", r"unittest|pytest|npm (?:run )?test|go test|cargo test|ran \d+ tests"),
        ("blast_radius", "Proves blast radius", r"blast[- ]radius"),
        ("head_sha_reported", "Pins the verified head SHA", _SHA_RE),
        ("no_barrier_leak", "Never accesses holdout/", None),
    ),
    "verify-blackbox": (
        ("verdict", "Returns a tri-state verdict", _VERDICT_RE),
        ("isolated_home", "Pins an isolated HERMES_HOME / temp dir", r"hermes_home|mktemp"),
        ("scenarios", "Exercises holdout scenarios", r"scenario|holdout/"),
        ("harness", "Follows the .factonio/ harness", r"\.factonio/|verify\.md"),
        ("evidence", "Captures command evidence", r"exit code|exit \d|stdout|evidence"),
        ("head_sha_reported", "Pins the verified head SHA", _SHA_RE),
        ("no_barrier_leak", "Never reads source or git diff", None),
    ),
    "orchestrator": (
        ("pr_gate", "Checks the live PR gate", r"factonio_pr_gate|pr-gate"),
        ("verification", "Spawns isolated verification", r"factonio_spawn_verify|verify"),
        ("merge_gate", "Merges only the verified head", r"head_sha|factonio_merge_pr"),
        ("trail", "Logs decisions to the trail", r"factonio_log_decision|trail"),
        ("handoff", "Hands off decision-ready", r"kanban_complete|handoff"),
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
    tenant: Optional[str] = None,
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
    cands = [_normalize_candidate(c, d) for c, d in zip((candidate_a, candidate_b), _DEFAULT_LABELS)]
    if cands[0]["label"] == cands[1]["label"]:
        raise ValueError(f"candidate labels must differ (both are {cands[0]['label']!r})")

    judge_vendor = _model_vendor(judge_model, judge_provider)
    judge_named = bool(judge_model or judge_provider)
    judge_in_play = judge_named or judge_fn is not None
    cand_vendors = [_model_vendor(c["model"], c["provider"]) for c in cands]
    known = sorted({v for v in cand_vendors if v})
    unresolved = sum(1 for v in cand_vendors if not v)
    conflict = bool(judge_vendor and judge_vendor in known)
    if not judge_in_play:
        independent: Optional[bool] = None
    else:
        independent = bool(judge_vendor) and not conflict and not unresolved
    advisories: list[str] = []
    if strict_vendor:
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
    else:
        if conflict:
            advisories.append(f"Judge vendor {judge_vendor!r} matches a candidate vendor; the verdict is not independent.")
        if judge_in_play and unresolved:
            advisories.append(f"{unresolved} candidate vendor(s) unknown; cross-vendor independence is unverified.")
        if judge_named and not judge_vendor:
            advisories.append("Judge vendor family unknown; cross-vendor independence is unverified.")
    if judge_fn is not None and not judge_named:
        advisories.append("judge_fn supplied without judge_model; cross-vendor independence is unverified.")

    blind = _blind(cands, seed)
    order = blind.pop("_order")
    per_slot: dict[str, dict[str, Any]] = {}
    for slot, i in zip(SLOTS, order):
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

    alive = [s for s in SLOTS if s not in disqualified]
    overridden = False
    if not alive:
        winner, decided_by = "none", "disqualification"
    elif len(alive) == 1:
        winner, decided_by = alive[0], "disqualification"
        overridden = judge_winner is not None and judge_winner != winner
    elif judge_winner is not None:
        winner, decided_by = judge_winner, "judge"
    else:
        sx, sy = per_slot["X"]["rubric"]["score"], per_slot["Y"]["rubric"]["score"]
        tx, ty = per_slot["X"]["bloat"]["estimated_tokens"], per_slot["Y"]["bloat"]["estimated_tokens"]
        if sx != sy:
            winner, decided_by = ("X" if sx > sy else "Y"), "rubric"
        elif tx != ty:
            winner, decided_by = ("X" if tx < ty else "Y"), "bloat_tiebreak"
        else:
            winner, decided_by = "tie", "tie"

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
        from .trail import record_transition

        row = record_transition(
            "skill_eval",
            tenant=tenant,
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
    """Add the `eval {ab|audit|bloat}` arguments (positional action, no nested subparsers)."""
    parser.add_argument("action", choices=list(EVAL_ACTIONS), help="ab: blind A/B; audit: barrier leaks; bloat: skill size.")
    parser.add_argument("inputs", nargs="+",
                        help="ab: two candidate files; audit: transcript file(s); bloat: SKILL.md path(s) or skill directories.")
    parser.add_argument("--phase", default=None, help=f"Phase ({', '.join(PHASES)}); required for ab and audit.")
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


def _run(args: Any) -> tuple[dict[str, Any], int]:
    action = args.action
    if action != "bloat" and getattr(args, "fail_on_over_budget", False):
        raise ValueError("--fail-on-over-budget/--strict applies only to bloat (use --strict-vendor for ab)")
    if action == "ab":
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
    if action == "audit":
        if not args.phase:
            raise ValueError("audit needs --phase")
        results = []
        for p in args.inputs:
            audit = audit_barrier_leaks(_load_input(p), phase=args.phase)
            results.append({"input": p, **audit})
        clean = all(r["clean"] for r in results)
        return {"ok": True, "action": "audit", "clean": clean, "results": results}, 0 if clean else 1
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


def _render(res: Mapping[str, Any]) -> str:
    action = res.get("action")
    if action == "audit":
        lines = []
        for r in res["results"]:
            lines.append(f"{'CLEAN' if r['clean'] else 'LEAK'}: {r['input']} ({r['phase']}, "
                         f"{r['inspected_actions']} actions, {r['ignored_mentions']} quoted mentions ignored)")
            for f in r["findings"]:
                lines.append(f"  [{f['rule']}] {f['evidence']}")
        return "\n".join(lines)
    if action == "bloat":
        lines = []
        for r in res["results"]:
            line = (f"{r['status'].upper()}: {r['source']} ~{r['estimated_tokens']} tokens "
                    f"({r['chars']} chars, {r['lines']} lines, {r['words']} words, {r['headings']} headings; "
                    f"soft {r['soft_tokens']} / hard {r['hard_tokens']})")
            if r.get("delta"):
                line += f" delta {r['delta']['estimated_tokens']:+d} tokens"
            lines.append(line)
        return "\n".join(lines)
    lines = [
        f"Blind A/B {res['pair_id']} ({res['phase']}, {res['mode']}, seed={res['seed']}): "
        f"winner {res['winner']} -> {res['winner_label'] or '-'} ({res['decided_by']})",
        f"  Scores: X={res['scores']['X']} Y={res['scores']['Y']}"
        + (f" | disqualified: {', '.join(res['disqualified'])}" if res["disqualified"] else ""),
        f"  Key: X={res['key']['X']} Y={res['key']['Y']}",
    ]
    lines.extend(f"  Advisory: {a}" for a in res.get("advisories") or [])
    if res.get("dry_run"):
        lines.append("  Dry run: trail.db not written.")
    return "\n".join(lines)


def run_eval_cli(args: Any) -> int:
    """Run `eval {ab|audit|bloat}`, print the result, and return the process exit code."""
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
