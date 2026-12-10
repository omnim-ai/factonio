"""Pure feature-flag domain core (no I/O): the Top-4 SDK table, the `profile["feature_flags"]` signal decision and
the `harness flag-starter` kit (audit script + registry) rendering.

The read-only shell is `detect.profile_repo_files`, which pre-reads the root manifests and flag registry texts; the
non-clobbering starter writer is `prove.scaffold_flag_starter`.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from ..foundation.vocabulary import FLAG_STARTER_STACKS as FLAG_STARTER_STACKS
from .profiles import dependency_names

FLAG_STARTER_DIR = ".factonio"
# Bundled template file name -> role, in write order.
FLAG_STARTER_FILES: tuple[tuple[str, str], ...] = (("flag_audit_check.py", "script"), ("flags.json", "registry"))
FLAG_AUDIT_REPORT_PATH = "build/factonio/flag-audit.json"
FLAG_STARTER_HOOK_NAME = "flag-audit"

# A flag registry (`flags.json` / `.factonio/flags.json`) larger than this is never read, hence no signal.
MAX_FLAG_REGISTRY_BYTES = 1024 * 1024
FLAG_REGISTRY_SCHEMA_VERSION = 1
# The accepted registry formats: Factonio's own, the CNCF OpenFeature CLI `flag-manifest.json` and CNCF `flagd`.
FLAG_REGISTRY_FORMATS = ("factonio", "openfeature_cli", "flagd")
# Tuples, not sets: an unhashable JSON value (`"flagType": []`) must compare unequal, never raise `TypeError`.
_OPENFEATURE_TYPES = ("boolean", "string", "integer", "float", "number", "object")
_FLAGD_STATES = ("ENABLED", "DISABLED")


class FeatureFlagSdk(NamedTuple):
    """One vendor's SDK packages for one stack: dependency names (Go: module paths), all lower-case."""

    name: str
    stack: str
    packages: tuple[str, ...]


FEATURE_FLAG_SDKS: tuple[FeatureFlagSdk, ...] = (
    FeatureFlagSdk("openfeature", "python", ("openfeature-sdk",)),
    FeatureFlagSdk("launchdarkly", "python", ("launchdarkly-server-sdk",)),
    FeatureFlagSdk("unleash", "python", ("unleashclient",)),
    FeatureFlagSdk("flagsmith", "python", ("flagsmith",)),
    FeatureFlagSdk("growthbook", "python", ("growthbook",)),
    FeatureFlagSdk("openfeature", "js_ts", ("@openfeature/server-sdk", "@openfeature/web-sdk",
                                            "@openfeature/react-sdk", "@openfeature/js-sdk")),
    FeatureFlagSdk("launchdarkly", "js_ts", ("@launchdarkly/node-server-sdk", "launchdarkly-node-server-sdk",
                                             "launchdarkly-js-client-sdk", "launchdarkly-react-client-sdk")),
    FeatureFlagSdk("unleash", "js_ts", ("unleash-client", "unleash-proxy-client", "@unleash/proxy-client-react")),
    FeatureFlagSdk("flagsmith", "js_ts", ("flagsmith", "flagsmith-nodejs")),
    FeatureFlagSdk("growthbook", "js_ts", ("@growthbook/growthbook", "@growthbook/growthbook-react")),
    FeatureFlagSdk("openfeature", "go", ("github.com/open-feature/go-sdk",)),
    FeatureFlagSdk("launchdarkly", "go", ("github.com/launchdarkly/go-server-sdk",)),
    FeatureFlagSdk("unleash", "go", ("github.com/unleash/unleash-client-go",)),
    FeatureFlagSdk("flagsmith", "go", ("github.com/flagsmith/flagsmith-go-client",)),
    FeatureFlagSdk("growthbook", "go", ("github.com/growthbook/growthbook-golang",)),
    FeatureFlagSdk("openfeature", "rust", ("open-feature",)),
    FeatureFlagSdk("launchdarkly", "rust", ("launchdarkly-server-sdk",)),
    FeatureFlagSdk("unleash", "rust", ("unleash-api-client",)),
    FeatureFlagSdk("flagsmith", "rust", ("flagsmith",)),
)
# The `capability_manifests` keys each other stack's root dependencies are read from (`profiles.dependency_names`).
_STACK_MANIFEST_KEYS: dict[str, tuple[str, ...]] = {
    "python": ("pyproject", "requirements"),
    "js_ts": ("package_json",),
}
_PEP503_SEPARATORS_RE = re.compile(r"[-_.]+")
# One `go.mod` lexer token; module paths never contain a backslash, so an escaped or unterminated quote is `bad`.
_GO_TOKEN_RE = re.compile(r'(?P<comment>//)|"(?P<quoted>[^"\\]*)"|`(?P<raw>[^`]*)`|(?P<bad>["`])|[()]|[^\s()"`]+')


def _go_words(line: str) -> list[str]:
    """``line``'s `go.mod` tokens before any `//` comment, quoted paths unquoted; ``[]`` for a malformed quote."""
    words: list[str] = []
    for match in _GO_TOKEN_RE.finditer(line):
        if match["comment"]:
            break
        if match["bad"]:
            return []
        words.append(match["quoted"] or match["raw"] or match[0])
    return words


def _go_modules(go_mod: str) -> set[str]:
    """The lower-cased module paths of the `go.mod` `require` declarations (single-line and `require ( ... )`
    blocks; comments, `replace`/`exclude`/`retract` ignored), each also without its `/vN` major-version suffix."""
    paths: set[str] = set()
    in_block = False
    for line in go_mod.splitlines():
        words = _go_words(line)
        if in_block:
            in_block = words[:1] != [")"]
            required = words if in_block else []
        elif words[:2] == ["require", "("]:
            in_block, required = True, []
        else:
            required = words[1:] if words[:1] == ["require"] else []
        paths.update(path.lower() for path in required[:1])
    return paths | {re.sub(r"/v\d+$", "", path) for path in paths}


def _cargo_crates(cargo: Any) -> set[str]:
    """The lower-cased crate names of a parsed `Cargo.toml`'s `[dependencies]`, `[dev-dependencies]`,
    `[workspace.dependencies]` and `[target.*.(dev-)dependencies]`: an entry's non-blank string `package`
    (a renamed dependency) when present, else its table key."""
    cargo = cargo if isinstance(cargo, Mapping) else {}
    workspace, targets = cargo.get("workspace"), cargo.get("target")
    scopes = [cargo, *(targets.values() if isinstance(targets, Mapping) else ())]
    tables = [scope.get(key) for scope in scopes if isinstance(scope, Mapping)
              for key in ("dependencies", "dev-dependencies")]
    tables.append(workspace.get("dependencies") if isinstance(workspace, Mapping) else None)
    crates: set[str] = set()
    for table in tables:
        for key, spec in (table.items() if isinstance(table, Mapping) else ()):
            package = spec.get("package") if isinstance(spec, Mapping) else None
            crates.add((package if isinstance(package, str) and package.strip() else str(key)).lower())
    return crates


def stack_dependencies(manifests: Mapping[str, Any], stack: str) -> set[str]:
    """The root dependency names (Go: module paths) of ``stack`` in the pre-read ``manifests``."""
    if stack == "go":
        return _go_modules(str(manifests.get("go_mod") or ""))
    if stack == "rust":
        return _cargo_crates(manifests.get("cargo_toml"))
    names = dependency_names({key: manifests.get(key) for key in _STACK_MANIFEST_KEYS.get(stack, ())})
    return {_PEP503_SEPARATORS_RE.sub("-", n) for n in names} if stack == "python" else names


def _is_openfeature_flag(flag: Any) -> bool:
    return isinstance(flag, dict) and flag.get("flagType") in _OPENFEATURE_TYPES and "defaultValue" in flag


def _is_flagd_flag(flag: Any) -> bool:
    return (isinstance(flag, dict) and flag.get("state") in _FLAGD_STATES and isinstance(flag.get("variants"), dict)
            and isinstance(flag.get("defaultVariant"), str))


def flag_registry_format(text: str) -> str | None:
    """The `FLAG_REGISTRY_FORMATS` id of the strict-JSON object ``text``: ``factonio`` (integer, never ``bool``,
    ``schema_version`` 1 and a ``flags`` list), else ``openfeature_cli`` / ``flagd`` when ``flags`` is a non-empty
    object whose every value is an entry of that one format; anything else (invalid JSON, NaN/Infinity, mixed
    entries, another shape) is ``None``."""
    try:
        doc = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict):
        return None
    flags = doc.get("flags")
    if (type(doc.get("schema_version")) is int and doc["schema_version"] == FLAG_REGISTRY_SCHEMA_VERSION
            and isinstance(flags, list)):
        return "factonio"
    if not isinstance(flags, dict) or not flags:
        return None
    for name, matches in (("openfeature_cli", _is_openfeature_flag), ("flagd", _is_flagd_flag)):
        if all(map(matches, flags.values())):
            return name
    return None


def is_flag_registry(text: str) -> bool:
    """Whether ``text`` is a flag registry in one of the `FLAG_REGISTRY_FORMATS` (`flag_registry_format`)."""
    return flag_registry_format(text) is not None


def _reject_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON number {token}")


def detect_feature_flags(manifests: Mapping[str, Any], stack_profiles: Sequence[str],
                         registries: Mapping[str, str]) -> dict[str, Any]:
    """`profile["feature_flags"]`: the `FEATURE_FLAG_SDKS` vendors whose packages a root manifest of a detected
    ``stack_profiles`` stack declares, sorted by (``stack``, ``name``), and the sorted paths of the ``registries``
    texts that are flag registries with their ``registry_formats``; ``detected`` iff either is non-empty."""
    deps = {stack: stack_dependencies(manifests, stack) for stack in set(stack_profiles)}
    sdks = sorted({(sdk.stack, sdk.name) for sdk in FEATURE_FLAG_SDKS
                   if sdk.stack in deps and deps[sdk.stack] & set(sdk.packages)})
    formats = {path: fmt for path, text in sorted(registries.items()) if (fmt := flag_registry_format(text))}
    return {"detected": bool(sdks or formats), "sdks": [{"name": name, "stack": stack} for stack, name in sdks],
            "registries": list(formats), "registry_formats": formats}


def flag_starter_run_command() -> str:
    """The shell command (run from the repository root) that writes the audit report to `FLAG_AUDIT_REPORT_PATH`."""
    return f"python3 {FLAG_STARTER_DIR}/{FLAG_STARTER_FILES[0][0]}"


def flag_starter_hook() -> dict[str, Any]:
    """A required schema-v4 ``flag_audit`` hook gating the audit report with the ``flag_audit`` parser (default
    thresholds); valid ``harness.json`` hook input as is."""
    return {
        "name": FLAG_STARTER_HOOK_NAME,
        "kind": "flag_audit",
        "command": f"{flag_starter_run_command()} --out {FLAG_AUDIT_REPORT_PATH}",
        "optional": False,
        "description": "Gate feature-flag lifecycle hygiene: undeclared, stale, ownerless and default-less flags.",
        "report": {"parser": "flag_audit", "path": FLAG_AUDIT_REPORT_PATH},
    }


def flag_starter_next_steps(repo_path: str) -> list[str]:
    registry = f"{FLAG_STARTER_DIR}/{FLAG_STARTER_FILES[1][0]}"
    return [
        f"Declare every flag in {registry} (key, status, owner, default, optional expires_at) and any custom "
        "lookup_patterns (one capture group: the key), or pass an OpenFeature CLI / flagd flags.json via --registry.",
        f"From the repository root write the report: {flag_starter_run_command()} (-> {FLAG_AUDIT_REPORT_PATH})",
        "Mark tests covering both branches with `factonio-flag: <key>=on` and `factonio-flag: <key>=off` comments.",
        "Ask the owner to declare the hook in a schema-v4 .factonio/harness.json and approve it; then "
        f"hermes factonio harness check {shlex.quote(repo_path)} --run-hooks gates the report.",
    ]


def render_flag_starter(templates: Mapping[str, str]) -> list[dict[str, str]]:
    """``[{path, role, content}]``: the audit ``script`` and the empty ``registry``, copied verbatim from
    ``templates`` (bundled template file name -> text); ``ValueError`` on a missing template."""
    out = []
    for name, role in FLAG_STARTER_FILES:
        template = templates.get(name)
        if not isinstance(template, str):
            raise ValueError(f"missing flag starter template {name}")
        out.append({"path": f"{FLAG_STARTER_DIR}/{name}", "role": role, "content": template})
    return out
