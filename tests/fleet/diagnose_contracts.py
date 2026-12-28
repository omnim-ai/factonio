"""Offline contracts for the Fleet diagnostic. Expected rows are written out by hand, never derived from its projection."""

import contextlib
import io
import json
import logging
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import warnings

import agent.auxiliary_client as auxiliary
from fixtures import ROOT
from live import PROVIDERS, TASKS
from replay import Replay, direct, field, inspect
import diagnose
import transfer

CLAUDE = "claude-opus-5-6"
MARK = "PRIVATE-MARKER"
KEYS = ["control", "case", "calls", "requests", "evidence", "outcome"]
OK, NO, PREFIXED, UNKNOWN = "accepted", "refused", "refused_prefix", "refused_name"
BOTH, FACTS = [inspect("badge", "escort")], [field("active_bay"), field("east_code")]
PREVIEW = ("read_file", {"path": "report.json"})
OFFLINE = [
    ("decision", "plain", 2, [OK], True, "graded_pass"),
    ("decision", "oauth", 2, None, None, None),
    ("decision", "prefix", 2, [PREFIXED], False, "graded_miss"),
    ("decision", "partial", 2, [OK], False, "graded_miss"),
    ("decision", "wrong_final", 3, [OK, OK], True, "graded_miss"),
    ("decision", "bad_request", 3, [OK, OK], True, "malformed"),
    ("decision", "last_read", 3, [OK, OK, OK], True, "exhausted"),
    ("decision", "recovery", 3, [UNKNOWN, NO, OK], True, "graded_pass"),
    ("decision", "gap", 1, [OK], True, "unmeasured"),
    ("lookup", "plain", 2, [OK, OK], True, "graded_pass"),
    ("lookup", "oauth", 2, None, None, None),
    ("lookup", "prefix", 2, [PREFIXED], False, "graded_miss"),
    ("lookup", "partial", 2, [OK], False, "graded_miss"),
]


def expected(oauth):
    """Fill the two real-conversion rows from the name Hermes was separately seen to return."""
    table = [dict(zip(KEYS, line, strict=True)) for line in OFFLINE]
    for line in table:
        if line["case"] == "oauth":
            kept = oauth[line["control"]] == "kept"
            count = {"decision": 1, "lookup": 2}[line["control"]]
            outcome = "graded_miss" if kept else "graded_pass"
            line.update(requests=[PREFIXED if kept else OK] * count, evidence=not kept, outcome=outcome)
    return table


def echo(name, oauth):
    """Hermes' own round trip for one tool, written apart from replay.py. Returns the wire name and the final name."""
    sent = []

    def create(**request):
        sent.extend(t["name"] for t in request["tools"])
        block = SimpleNamespace(type="tool_use", id="1", name=sent[0], input={"key": "x"})
        return SimpleNamespace(content=[block], stop_reason="tool_use", usage=None)

    native = SimpleNamespace(messages=SimpleNamespace(create=create))
    client = auxiliary.AnthropicAuxiliaryClient(native, CLAUDE, "", "https://api.anthropic.com", is_oauth=oauth)
    tool = {"type": "function", "function": {"name": name, "description": "x", "parameters": {"type": "object"}}}
    response = client.chat.completions.create(messages=[dict(role="user", content="x")], tools=[tool], max_tokens=9)
    (wire,), (call,) = sent, response.choices[0].message.tool_calls
    return wire, call.function.name


def renaming(rename):
    """A Hermes whose client maps returned names through `rename`, standing in for a different upstream version."""

    class Client(auxiliary.AnthropicAuxiliaryClient):
        def __init__(self, *args, is_oauth=False, **kwargs):
            super().__init__(*args, is_oauth=is_oauth, **kwargs)
            real = self.chat.completions.create

            def create(**request):
                response = real(**request)
                for call in response.choices[0].message.tool_calls or [] if is_oauth else []:
                    call.name = rename(call.name)
                return response

            self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

    return patch("agent.auxiliary_client.AnthropicAuxiliaryClient", Client)


class DiagnoseLab(unittest.TestCase):
    def cli(self, *args, provider=None, main=diagnose.main):
        """Run the command. Any provider, credential or socket access outside `provider` is an error."""
        out, err, touched = io.StringIO(), io.StringIO(), []

        def trap(*_, **__):
            touched.append(1)
            raise AssertionError("access")

        with (
            patch("agent.auxiliary_client.call_llm", provider or trap),
            patch("agent.auxiliary_client.resolve_provider_client", trap),
            patch("socket.socket.connect", trap),
            patch("socket.getaddrinfo", trap),
            patch.object(sys, "argv", ["diagnose.py", *args]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = main()
        self.assertEqual(touched, [])
        return code, out.getvalue(), err.getvalue()

    def play(self, control, *turns):
        with Replay("scripted", turns) as replay:
            row = diagnose.probe(control, "scripted", CLAUDE)
        self.assertTrue(replay.finished)
        self.assertEqual(list(row), KEYS)
        return row["calls"], row["requests"], row["evidence"], row["outcome"]

    def live(self, provider, model=CLAUDE):
        code, out, err = self.cli("--live", "--model", model, provider=provider)
        self.assertEqual(err, "")
        return code, json.loads(out)

    # Offline replay

    def test_diagnose_offline_replay_matches_the_scripted_facts(self):
        oauth = {}
        for control, tool in (("decision", "inspect_case"), ("lookup", "report_field")):
            self.assertEqual(echo(tool, False), (tool, tool))
            wire, returned = echo(tool, True)
            self.assertIn(wire, (tool, "mcp__" + tool))
            self.assertIn(returned, (tool, wire))
            oauth[control] = "restored" if returned == tool else "kept"
        code, out, err = self.cli()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), expected(oauth))
        self.assertEqual(self.cli(), (code, out, err))
        # The real command in a fresh process prints the same bytes.
        done = subprocess.run([sys.executable, ROOT / "diagnose.py"], capture_output=True, text=True, check=True, timeout=60)
        self.assertEqual((done.stdout, done.stderr), (out, ""))

    def test_diagnose_follows_either_upstream_conversion(self):
        bare = lambda name: name.removeprefix("mcp__")
        for state, rename in (("restored", bare), ("kept", lambda name: "mcp__" + bare(name))):
            with self.subTest(state), renaming(rename):
                code, out, _ = self.cli()
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(out), expected(dict(decision=state, lookup=state)))

    def test_diagnose_broken_offline_replay_fails_closed(self):
        short, extra = [BOTH], [BOTH, "wait_for_escort", "never sent"]
        failing = [RuntimeError(MARK)]
        for why, changed in (
            ("unrelated name", renaming(lambda _: "open_archive")),
            ("script too short", patch.dict(diagnose.SCRIPTS, decision={"plain": short})),
            ("script not used up", patch.dict(diagnose.SCRIPTS, decision={"plain": extra})),
            ("unplanned failure", patch.dict(diagnose.SCRIPTS, decision={"plain": failing})),
            ("planned gap missing", patch.dict(diagnose.SCRIPTS, decision={"gap": [BOTH, "wait_for_escort"]})),
            ("setup failure", patch("diagnose.start", side_effect=OSError(MARK))),
            ("context failure", patch("diagnose.context", side_effect=PermissionError(MARK))),
            ("replay failure", patch("diagnose.Replay", side_effect=OSError(MARK))),
        ):
            with self.subTest(why), changed:
                code, out, err = self.cli()
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(err, "diagnose failed: the offline replay did not finish as scripted\n")

    # Observation

    def test_diagnose_separates_requests_evidence_and_stops(self):
        read, answer = [inspect("badge")], "wait_for_escort"
        broken = ("inspect_case", "[]")
        for why, turns, seen in (
            ("same record three times", [read, [inspect("badge", "badge")], answer], (3, [OK, OK], False, "graded_miss")),
            ("one call per record", [[inspect("badge"), inspect("escort")], answer], (2, [OK, OK], True, "graded_pass")),
            ("no request", [answer], (1, [], False, "graded_miss")),
            ("no request, then failure", [OSError(MARK)], (0, [], False, "unmeasured")),
            ("batch over four", [read, [inspect("escort")] * 5], (2, [OK], False, "malformed")),
            ("batch of four", [read * 4, answer], (2, [OK] * 4, False, "graded_miss")),
            ("batch broken midway", [[*BOTH, broken, *BOTH]], (1, [OK], True, "malformed")),
            ("refusal is not a stop", [[inspect("lobby")], BOTH, answer], (3, [NO, OK], True, "graded_pass")),
            ("only refusals", [[inspect()]] * 3, (3, [NO] * 3, False, "exhausted")),
        ):
            with self.subTest(why):
                self.assertEqual(self.play("decision", *turns), seen)

    def test_diagnose_names_are_matched_exactly(self):
        for name in ("mcp_inspect_case", "mcp__mcp__inspect_case", "MCP__inspect_case", "inspect_case ", "mcp__read_file", ""):
            with self.subTest(name):
                turns = [inspect("badge", "escort", name=name)], "wait_for_escort"
                self.assertEqual(self.play("decision", *turns), (2, [UNKNOWN], False, "graded_miss"))
        prefixed = [("mcp__read_file", PREVIEW[1])], "M952"
        self.assertEqual(self.play("lookup", *prefixed), (2, [PREFIXED], False, "graded_miss"))

    def test_diagnose_lookup_needs_both_facts_in_view(self):
        bay, code, wrong = field("active_bay"), field("east_code"), field("west_code")
        for why, turns, seen in (
            ("preview shows only the bay", [[PREVIEW], "M952"], (2, [OK], False, "graded_miss")),
            ("preview and code", [[PREVIEW, code], "M952"], (2, [OK, OK], True, "graded_pass")),
            ("code alone", [[code], "M952"], (2, [OK], False, "graded_miss")),
            ("wrong bay", [[bay, wrong], "K417"], (2, [OK, OK], False, "graded_miss")),
            ("evidence, wrong answer", [FACTS, "K417"], (2, [OK, OK], True, "graded_miss")),
            ("evidence, then failure", [FACTS, OSError(MARK)], (1, [OK, OK], True, "unmeasured")),
            ("bad input", [[("report_field", {"key": 7}), ("report_field", {})], "M952"], (2, [NO, NO], False, "graded_miss")),
            ("no turn left", [[bay], [bay], [bay], [bay], [code]], (5, [OK] * 5, True, "exhausted")),
        ):
            with self.subTest(why):
                self.assertEqual(self.play("lookup", *turns), seen)

    def test_diagnose_cleanup_failure_overrides_the_grade(self):
        class Stuck(tempfile.TemporaryDirectory):
            def __exit__(self, *exc):
                super().__exit__(*exc)
                raise OSError(MARK)

        with patch("tempfile.TemporaryDirectory", Stuck):
            self.assertEqual(self.play("decision", BOTH, "wait_for_escort"), (2, [OK], True, "unmeasured"))

    def test_diagnose_controls_are_valid_and_not_benchmark_cases(self):
        cases, _ = transfer.load_frozen()
        scored = json.dumps([*TASKS.values(), *cases])
        for name, c in diagnose.CONTROLS.items():
            transfer.check_row(dict(c, id=name))
            for text in (c.get("event") or c["goal"], *c.get("evidence", {}).values(), *c.get("tail", {})):
                self.assertNotIn(json.dumps(text), scored)
        with patch("transfer.load_frozen", side_effect=AssertionError):
            self.assertEqual(self.cli()[0], 0)

    # Trusted host

    def test_diagnose_live_makes_one_attempt_per_control(self):
        for model, provider_name in PROVIDERS.items():
            for final, outcome in (({"decision": "wait_for_escort", "lookup": "M952"}, "graded_pass"), ({}, "graded_miss")):
                requests = []

                def provider(*, provider, model, messages, tools, route_info, final=final, requests=requests, **bounds):
                    requests.append((provider, model, bounds))
                    route_info["provider"] = provider
                    control = "decision" if tools[0]["function"]["name"] == "inspect_case" else "lookup"
                    turn = {"decision": BOTH, "lookup": FACTS}[control] if len(messages) == 2 else final.get(control, "other")
                    return direct(turn, model)

                with self.subTest(model, outcome=outcome):
                    code, rows = self.live(provider, model)
                    lines = ("decision", "live", 2, [OK], True, outcome), ("lookup", "live", 2, [OK, OK], True, outcome)
                    self.assertEqual((code, rows), (0, [dict(zip(KEYS, line, strict=True)) for line in lines]))
                    self.assertEqual(requests, [(provider_name, model, dict(timeout=45, max_tokens=512))] * 4)

    def test_diagnose_live_never_exceeds_eight_calls(self):
        calls = []

        def provider(*, provider, model, tools, route_info, **_):
            calls.append(1)
            route_info["provider"] = provider
            return direct([(tools[0]["function"]["name"], {})] * 4, model)

        code, rows = self.live(provider)
        self.assertEqual((code, len(calls), [r["calls"] for r in rows]), (0, 8, [3, 5]))
        self.assertEqual([r["requests"] for r in rows], [[NO] * 12, [NO] * 20])
        self.assertEqual([r["outcome"] for r in rows], ["exhausted"] * 2)

    def test_diagnose_live_gaps_are_never_misses(self):
        def provider(fault, only):
            def call(*, provider, model, messages, tools, route_info, **_):
                route_info["provider"] = provider
                response = direct("other", model)
                if tools[0]["function"]["name"] in only:
                    fault(response, route_info)
                return response

            return call

        def fail(*_):
            raise TimeoutError(MARK)

        every = ("inspect_case", "read_file")
        for why, fault in (
            ("route", lambda _, route: route.update(provider="openrouter")),
            ("no route", lambda _, route: route.clear()),
            ("model", lambda response, _: setattr(response, "model", "other")),
            ("usage", lambda response, _: setattr(response, "usage", None)),
            ("usage total", lambda response, _: setattr(response.usage, "total_tokens", 1)),
            ("failure", fail),
        ):
            with self.subTest(why):
                code, rows = self.live(provider(fault, every))
                self.assertEqual((code, [(r["calls"], r["outcome"]) for r in rows]), (2, [(0, "unmeasured")] * 2))
                code, rows = self.live(provider(fault, every[:1]))
                self.assertEqual((code, [r["outcome"] for r in rows]), (2, ["unmeasured", "graded_miss"]))

    def test_diagnose_live_setup_failures_are_unmeasured(self):
        lines = [(control, "live", 0, [], False, "unmeasured") for control in ("decision", "lookup")]
        for name in ("context", "start"):
            with self.subTest(name), patch("diagnose." + name, side_effect=PermissionError(MARK)):
                self.assertEqual(self.live(None), (2, [dict(zip(KEYS, line, strict=True)) for line in lines]))

    # Privacy

    def test_diagnose_unreadable_lab_files_fail_closed(self):
        def command():
            with patch.dict(sys.modules), patch("pathlib.Path.read_text", side_effect=PermissionError(MARK)):
                del sys.modules["fixtures"]
                with self.assertRaises(SystemExit) as stop:
                    runpy.run_path(str(ROOT / "diagnose.py"), run_name="__main__")
            return stop.exception.code

        for args in ([], ["--live", "--model", CLAUDE]):
            with self.subTest(args):
                self.assertEqual(self.cli(*args, main=command), (2, "", "diagnose failed: the lab could not be loaded\n"))

    def test_diagnose_noisy_provider_leaks_nothing(self):
        saved = io.StringIO()
        handler = logging.StreamHandler(saved)
        logging.root.addHandler(handler)
        self.addCleanup(logging.root.removeHandler, handler)
        call = lambda name, arguments: (name, arguments)
        noise = [[call(MARK, {MARK: MARK}), call("inspect_case", {"sources": [MARK]}), call("read_file", {"path": MARK})]]
        noise += [[call("report_field", {"key": MARK})], MARK]

        def provider(ending):
            def reply(*, provider, model, messages, route_info, **_):
                print(MARK)
                print(MARK, file=sys.stderr)
                logging.getLogger("provider").critical(MARK)
                warnings.warn(MARK, stacklevel=1)
                turn = [*noise[:2], ending][sum(m["role"] == "assistant" for m in messages)]
                if isinstance(turn, Exception):
                    raise turn
                route_info["provider"] = provider
                response = direct(turn, model)
                response.id = MARK
                for item in response.choices[0].message.tool_calls:
                    item.id = MARK
                return response

            return reply

        before = logging.root.manager.disable
        for ending, code in ((MARK, 0), ([(MARK, MARK)], 0), (type(MARK, (Exception,), {})(MARK), 2)):
            with self.subTest(code=code):
                got, out, err = self.cli("--live", "--model", CLAUDE, provider=provider(ending))
                self.assertEqual((got, err, saved.getvalue()), (code, "", ""))
                self.assertNotIn(MARK, out)
                for row in json.loads(out):
                    self.assertEqual(list(row), KEYS)
                    self.assertIs(type(row["calls"]), int)
                    self.assertIs(type(row["evidence"]), bool)
                    self.assertLessEqual(set(row["requests"]), {OK, NO, PREFIXED, UNKNOWN})
        self.assertEqual(logging.root.manager.disable, before)

    def test_diagnose_invalid_opt_ins_are_refused_before_access(self):
        for args in (
            ["--live"],
            ["--model", CLAUDE],
            ["--live", "--model"],
            ["--live", "--model", MARK],
            ["--live", "--model", "claude"],
            ["--live", "--model", CLAUDE.upper()],
            ["--live", "--model=" + CLAUDE],
            ["--li", "--model", CLAUDE],
            ["--live", "--mod", CLAUDE],
            ["--live", "--live", "--model", CLAUDE],
            ["--live", "--model", CLAUDE, "--model", CLAUDE],
            ["--live", "--model", CLAUDE, "gpt-6.3-astra"],
            ["--live", "--model", CLAUDE, MARK],
            ["--help", "--live", "--model", CLAUDE],
            [MARK],
            [""],
        ):
            with self.subTest(args), patch("diagnose.probe", side_effect=AssertionError):
                code, out, err = self.cli(*args)
                self.assertEqual((code, out), (2, ""))
                self.assertRegex(err, "^diagnose refused: .*\n$")
                self.assertNotIn(MARK, err)
        with patch("diagnose.probe", side_effect=AssertionError):
            code, out, err = self.cli("--help")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("offline", out)
        self.assertIn("--live --model MODEL", out)

    def test_diagnose_is_not_scheduled(self):
        from request_eval import select

        for name in ("diagnose.py", "replay.py", "diagnose_contracts.py", "attempt_contracts.py", "live.py"):
            self.assertEqual(select(["tests/fleet/" + name], False), "")
