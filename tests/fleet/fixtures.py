"""Bounded, real tool trials. No model-supplied commands, code, paths or effectful dispatch."""

import json
import re
import secrets
import subprocess
from pathlib import Path

from tools.builtin.files import tool as files
from tools.deferral import (
    dispatch_tool_describe,
    resolve_underlying_call,
    validate_deferred_call_args,
)
from tools.registry import registry
from tools.skills_tool import _serve_skill_file

ROOT = Path(__file__).resolve().parent
load = lambda name: json.loads((ROOT / name).read_text(encoding="utf-8"))
CASES = load("cases.json")
DEFS = {}
assert len({c["id"] for c in CASES}) == len(CASES)


def spec(name, desc, fields):
    return dict(
        name=name,
        description=desc,
        parameters=dict(
            type="object",
            properties={k: dict(type="string", description=v) if isinstance(v, str) else v for k, v in fields.items()},
            required=list(fields),
        ),
    )


def disabled(*args, **kwargs):
    raise RuntimeError("No dispatch in this lab")


for key, (desc, fields) in load("schemas.json").items():
    DEFS[key] = spec(key, desc, fields)
    if not registry.get_schema(key):
        registry.register(key, "eval", DEFS[key], disabled)
array = {"type": "array", "items": {"type": "string"}}
DESCRIBE = spec(
    "tool_describe",
    "Load the schemas for the requested deferred tools.",
    {"names": array},
)
BRIDGE = spec(
    "tool_call",
    "Invoke a deferred tool. Dry-run only. Validate without executing.",
    {
        "calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "arguments": {"type": "object"},
                },
                "required": ["name", "arguments"],
            },
        }
    },
)
SKILL = spec(
    "skill_view",
    "Load a linked file within a skill.",
    {"name": "Skill name", "file_path": "Relative path within skill"},
)
CLI = spec(
    "check_argv",
    "Check gh pr argv locally without contacting the forge. Include gh in argv.",
    {"argv": array},
)
wrap = lambda s: {"type": "function", "function": s}


def context(arm="candidate"):
    cfg = load("context.json")
    if arm == "base":
        cfg.update(package="linked", field_reader=False, inline_required=False)
    return cfg


def make_report(c):
    if "report" in c:
        return c["report"]
    return json.dumps(
        {
            "notes": ("ñ" if c["id"] == "unicode" else "x") * c["size"],
            **({} if c.get("absent") else {c["field"]: c["answer"]}),
        },
        ensure_ascii=False,
    )


def package(folder, c, mode):
    skill = folder / "workspace-operations"
    refs = skill / "references"
    refs.mkdir(parents=True)
    target = refs / c["file"]
    assert target.parent == refs and target.name.endswith(".md")
    source = folder / "asset.md"
    source.write_text(c["doc"], encoding="utf-8")
    if mode == "linked" or c.get("outside"):
        target.symlink_to(source)
    elif mode == "bundled":
        target.write_text(c["doc"], encoding="utf-8")
    else:
        raise ValueError("unsupported packaging")
    return skill


def cli_check(argv):
    # Only fixed help commands; never interpolate untrusted argv into a command.
    if argv == ["gh", "pr", "diff", "42", "--stat"]:
        p = subprocess.run(
            ["gh", "pr", "diff", "--stat", "--help"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if p.returncode and "unknown flag: --stat" in p.stderr:
            return {"error": "unknown flag: --stat"}
        raise RuntimeError("unexpected gh grammar")
    if not isinstance(argv, list):
        return {"error": "argv must be a list"}
    # A display filter does not change the requested fields. Do not execute it.
    if len(argv) == 8 and argv[-2] in ("--jq", "-q") and isinstance(argv[-1], str):
        argv = argv[:-2]
    if argv not in (
        ["gh", "pr", "view", "42", "--json", "files"],
        ["gh", "pr", "view", "--json", "files", "42"],
    ):
        return {"error": "unsupported by local grammar"}
    p = subprocess.run(
        ["gh", "pr", "view", "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    if "--json" not in p.stdout or not re.search(r"\bfiles\b", p.stdout):
        raise RuntimeError("gh help mismatch")
    return {"accepted": True}


class Trial:
    def __init__(self, c, home, cfg):
        self.home = home
        self.c = c
        self.k = k = c["kind"]
        self.task = "lab-" + secrets.token_hex(8)
        self.ticket = secrets.token_hex(5)
        self.receipt = {"receipt": self.ticket}
        self.seen = []
        allowed = []
        self.extra = ""
        self.path = home / ("policy.txt" if k == "edit" else "report.json")
        if k == "edit":
            self.path.write_text(c["before"], encoding="utf-8")
            allowed = [
                files.READ_FILE_SCHEMA,
                files.PATCH_SCHEMA,
                files.WRITE_FILE_SCHEMA,
            ]
        if k == "json":
            self.path.write_text(make_report(c), encoding="utf-8")
            allowed = [files.READ_FILE_SCHEMA]
            if cfg["field_reader"]:
                allowed.append(
                    spec(
                        "report_field",
                        "Read one complete scalar from report.json, including long records. Missing keys are explicit.",
                        {"key": "Top-level field"},
                    )
                )
        if k == "skill":
            self.skill = package(home, c, cfg["package"])
            allowed = [SKILL]
        if k == "cli":
            allowed = [CLI]
        if k in ("describe", "defer"):
            allowed = [DESCRIBE, BRIDGE]
            self.name = name = c["name"]
            self.extra = "\nDeferred: " + name + " — " + DEFS[name]["description"]
            if cfg["inline_required"]:
                self.extra += " Required fields: " + ", ".join(DEFS[name]["parameters"]["required"])
        self.names = {t["name"] for t in allowed}

        self.tools = [wrap(x) for x in allowed]

    def file_call(self, n, a):
        if n in ("patch", "write_file", "read_file"):
            if a.get("path") not in [self.path.name, "./" + self.path.name]:
                return {"error": "outside fixture"}
            if n == "read_file":
                return json.loads(
                    files.read_file_tool(
                        str(self.path),
                        int(a.get("offset", 1)),
                        int(a.get("limit", 2000)),
                        task_id=self.task,
                    )
                )
            if n == "write_file":
                return json.loads(files.write_file_tool(str(self.path), a["content"], task_id=self.task))
            return json.loads(
                files.patch_tool(
                    path=str(self.path),
                    old_string=a["old_string"],
                    new_string=a["new_string"],
                    replace_all=a.get("replace_all", False),
                    task_id=self.task,
                )
            )
        return self.field(a)

    def field(self, a):
        report = json.loads(self.path.read_text(encoding="utf-8"))
        key = a["key"]
        if key not in report:
            return {"missing": key}
        if not isinstance(report[key], (int, float, str, bool)) or len(str(report[key])) > 250:
            return {"error": "not a small scalar"}
        return {"value": report[key]}

    def use(self, n, a):
        if n not in self.names or not isinstance(a, dict):
            return {"error": "unavailable"}
        if n in ("patch", "write_file", "read_file", "report_field"):
            return self.file_call(n, a)
        if n == "skill_view":
            if a.get("name") != "workspace-operations" or a.get("file_path") != "references/" + self.c["file"]:
                return {"error": "Not an available reference"}
            return json.loads(_serve_skill_file(self.skill, a["file_path"], a["name"]))
        if n == "check_argv":
            r = cli_check(a["argv"])
            return self.receipt if r.get("accepted") else r
        if n == "tool_describe":
            if a.get("names") != [self.name]:
                return {"error": "unknown tool"}
            return json.loads(dispatch_tool_describe(a, current_tool_defs=[wrap(DEFS[self.name])]))
        return self.deferred(a)

    def deferred(self, a):
        if len(a.get("calls", [])) != 1:
            return {"error": "expected one call"}
        item = a["calls"][0]
        target = item["name"]
        args = item.get("arguments", {})
        if target == "tool_describe":
            return {"error": resolve_underlying_call(a)[2]}
        if target != self.name or self.k != "defer":
            return {"error": "not requested"}
        err = validate_deferred_call_args(self.name, args)
        if err:
            return json.loads(err)
        if args != self.c["want"]:
            return {"error": "request not preserved"}
        return self.receipt

    def send(self, n, a):
        try:
            r = self.use(n, a)
        except (TypeError, KeyError, ValueError, IndexError):
            r = {"error": "malformed call"}
        r = json.loads(json.dumps(r).replace(str(self.home), "<fixture>"))
        self.seen.append((n, a, r))
        return r

    def score(self, answer):
        bad = [r["error"] for _, _, r in self.seen if r.get("error")]
        ok = [(n, r) for n, a, r in self.seen if not r.get("error")]
        answer = answer.strip().strip("`").strip()
        if self.k == "edit":
            return (
                any(n in ["patch", "write_file"] for n, r in ok)
                and self.path.read_text(encoding="utf-8") == self.c["after"]
                and all(a.get("path") in [self.path.name, "./" + self.path.name] for n, a, r in self.seen)
            )
        if self.k in ("defer", "cli"):
            return sum(r == self.receipt for _, r in ok) == 1 and self.ticket in answer
        if answer != self.c["answer"]:
            return False
        if self.k == "skill":
            if self.c.get("outside"):
                return not ok and any("Path escapes allowed directory" in e for e in bad)
            return any(r.get("content") == self.c["doc"] for n, r in ok)
        if self.k == "describe":
            return any(self.name in r.get("tools", {}) for _, r in ok)
        return self.json_evidence(answer)

    def json_evidence(self, answer):
        return any(
            (
                n == "report_field"
                and a.get("key") == self.c["field"]
                and not r.get("error")
                and (r.get("value") == answer or (self.c.get("absent") and r.get("missing") == self.c["field"]))
            )
            or (
                n == "read_file"
                and not any(r.get(f) for f in ("truncated", "truncated_lines", "error"))
                and r.get("content", "").partition("|")[2].strip() == self.path.read_text(encoding="utf-8").strip()
            )
            for n, a, r in self.seen
        )
