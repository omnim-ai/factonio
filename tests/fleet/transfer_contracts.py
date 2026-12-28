"""Offline contracts for the manual transfer lane. Only the provider call is replaced."""

import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixtures import ROOT, context
from live import MODEL, PROVIDERS, SMOKE, TASKS
import transfer

CASES, DIGEST = transfer.load_frozen()
BY_ID = {c["id"]: c for c in CASES}
START = transfer.start


def kind(c):
    return c.get("kind", c["family"])


def right(c):
    return json.dumps({k: c[k] for k in ("state", "action")}) if c["family"] == "status" else c["want"]


def lookups(c):
    """The reads that establish every required fact."""
    if kind(c) == "edit":
        return [("read_file", {"path": "policy.txt"})]
    if kind(c) == "json":
        return [("report_field", {"key": k}) for k in c["needs"]]
    return [("inspect_case", {"sources": list(c["evidence"])})] if kind(c) == "decision" else []


def edit(c):
    return ("write_file", {"path": "policy.txt", "content": "\n".join(c["after"]) + "\n"})


def solution(c):
    return [*lookups(c), *([edit(c)] if c.get("after") else [])]


class Provider:
    """Stand in for call_llm. Each worker thread plays one case at a time, so `start` tells it which one."""

    def __init__(self, replies=None, **response):
        self.replies = replies or {}
        self.response = response
        self.requests = []
        self.playing = threading.local()

    def start(self, c, home, cfg):
        self.playing.case = c
        return START(c, home, cfg)

    def __call__(self, *, provider, model, messages, tools, route_info, **bounds):
        self.requests.append(copy.deepcopy(dict(provider=provider, model=model, messages=messages, tools=tools, **bounds)))
        c = self.playing.case
        turn = sum(m["role"] == "assistant" for m in messages)
        reply = self.replies.get(c["id"])
        if isinstance(reply, Exception):
            raise reply
        steps = [s for s in (lookups(c), solution(c)[len(lookups(c)) :]) if s]
        calls = steps[turn] if turn < len(steps) and reply is None else []
        message = SimpleNamespace(
            content=None if calls else reply or right(c),
            tool_calls=[
                SimpleNamespace(id=str(i), function=SimpleNamespace(name=n, arguments=json.dumps(a)))
                for i, (n, a) in enumerate(calls)
            ],
        )
        route_info["provider"] = self.response.get("provider", provider)
        usage = SimpleNamespace(prompt_tokens=10, completion_tokens=2, total_tokens=12)
        return SimpleNamespace(
            model=self.response.get("model", model),
            usage=self.response.get("usage", usage),
            choices=[SimpleNamespace(message=message)],
        )


class TransferLab(unittest.TestCase):
    def trial(self, c, calls=()):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        task, _ = transfer.start(c, Path(tmp.name), context())
        return task, [task.send(n, a) for n, a in calls]

    def cli(self, provider, *args):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch("agent.auxiliary_client.call_llm", provider),
            patch("transfer.start", provider.start),
            patch.object(sys, "argv", ["transfer.py", *args]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = transfer.main()
        return code, out.getvalue(), err.getvalue()

    def live(self, provider, model=MODEL):
        code, out, _ = self.cli(provider, "--live", "--model", model)
        return code, json.loads(out)

    # Inventory

    def test_transfer_inventory_is_separate_from_automatic_lanes(self):
        from collect import eligible
        from request_eval import select

        self.assertEqual((len(TASKS), len(SMOKE)), (40, 6))
        self.assertFalse(set(BY_ID) & set(TASKS))
        self.assertEqual({c["choices"].index(c["want"]) for c in CASES if "choices" in c}, {0, 1, 2})
        for name in ("transfer.json", "transfer.py", "transfer.sha256"):
            self.assertEqual(select(["tests/fleet/" + name], False), "")
        run = dict(
            head_repository={"full_name": "omnim-ai/factonio"},
            head_sha="a" * 40,
            path=".github/workflows/ci.yml",
            event="workflow_dispatch",
            head_branch="main",
        )
        self.assertTrue(eligible("full", run))
        self.assertFalse(eligible("transfer", run))

    def test_transfer_validation_rejects_broken_rosters(self):
        def change(name, **fields):
            return [dict(c, **fields) if c["id"] == name else c for c in CASES]

        twin = dict(BY_ID["overflow-one"], id="third")
        bad = {
            "not a list": {"cases": CASES},
            "row is not an object": [*CASES, "case"],
            "duplicate": [*CASES, CASES[0]],
            "original ID": change("window-fit", id="spent"),
            "blank ID": change("window-fit", id=" "),
            "unhashable ID": change("window-fit", id=["x"]),
            "unknown family": change("window-fit", family="other"),
            "unknown kind": change("current-route", kind=["edit"]),
            "extra field": change("window-fit", hint="defer"),
            "too few": [c for c in CASES if c["id"] not in ("window-fit", "exception-holds", "exception-void")],
            "repeated choice": change("window-fit", choices=["defer_export", "defer_export"]),
            "key is not a choice": change("window-fit", want="other"),
            "blank record": change("window-fit", evidence={"schedule": "Now.", "timings": ""}),
            "unknown action": change("required-only", action="wait"),
            "edit changes nothing": change("current-route", after=BY_ID["current-route"]["before"]),
            "absence contradicts report": change("region-clipped", want="ABSENT"),
            "preview would not clip": change("region-clipped", pad=10),
            "half pair": [c for c in CASES if c["id"] != "overflow-tie"],
            "triple": [*CASES, twin],
            "pair differs in task": change("overflow-tie", goal="Other."),
            "pair reorders options": change("exception-void", choices=BY_ID["exception-void"]["choices"][::-1]),
            "pair without a delta": change("exception-void", evidence=BY_ID["exception-holds"]["evidence"]),
            "pair with the same action": change("exception-void", want="accept_return"),
            "one position": [dict(c, choices=sorted(c["choices"], key=c["want"].__ne__)) if "choices" in c else c for c in CASES],
            "no pairs": [{k: v for k, v in c.items() if k != "pair"} for c in CASES],
        }
        self.assertEqual(transfer.validate(copy.deepcopy(CASES)), CASES)
        for why, rows in bad.items():
            with self.subTest(why), self.assertRaises(ValueError):
                transfer.validate(rows)

    def test_transfer_drift_is_refused_before_model_access(self):
        raw = (ROOT / "transfer.json").read_bytes()
        self.assertEqual(DIGEST, hashlib.sha256(raw).hexdigest())
        swapped = raw.replace(b'"window-fit"', b'"window-new"')
        edits = {
            "equal-count swap": swapped,
            "evidence": raw.replace(b"takes 80 minutes", b"takes 60 minutes"),
            "key": raw.replace(b'"want": "defer_export"', b'"want": "run_export"'),
            "layout": raw + b"\n",
        }
        for why, changed in edits.items():
            with self.subTest(why), tempfile.TemporaryDirectory() as tmp, patch("transfer.ROOT", Path(tmp)):
                self.assertNotEqual(changed, raw)
                Path(tmp, "transfer.json").write_bytes(changed)
                shutil.copy(ROOT / "transfer.sha256", tmp)
                provider = Provider()
                for args in (["--check"], ["--live", "--model", MODEL]):
                    code, out, err = self.cli(provider, *args)
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn("does not match", err)
                self.assertEqual(provider.requests, [])
                self.assertEqual(Path(tmp, "transfer.json").read_bytes(), changed)

    def test_transfer_invalid_corpus_is_refused_even_with_a_matching_pin(self):
        with tempfile.TemporaryDirectory() as tmp, patch("transfer.ROOT", Path(tmp)):
            raw = json.dumps([*CASES, CASES[0]]).encode()
            Path(tmp, "transfer.json").write_bytes(raw)
            Path(tmp, "transfer.sha256").write_text(hashlib.sha256(raw).hexdigest() + "  transfer.json\n", encoding="utf-8")
            provider = Provider()
            code, out, err = self.cli(provider, "--live", "--model", MODEL)
            self.assertEqual((code, out, provider.requests), (2, "", []))
            self.assertIn("duplicate case ID", err)

    def test_transfer_check_runs_from_either_directory(self):
        outputs = [
            subprocess.run(
                [sys.executable, script, "--check"], cwd=cwd, capture_output=True, text=True, check=True, timeout=60
            ).stdout
            for script, cwd in (("tests/fleet/transfer.py", ROOT.parents[1]), ("transfer.py", ROOT))
        ]
        self.assertEqual(outputs[0], outputs[1])
        report = json.loads(outputs[0])
        self.assertEqual(set(report), {"lane", "sha256", "counts", "cases"})
        self.assertEqual((report["lane"], report["sha256"]), ("transfer", DIGEST))
        self.assertEqual(report["cases"], [dict(id=c["id"], family=c["family"]) for c in CASES])
        self.assertEqual(sum(report["counts"].values()), len(CASES))

    # Isolation

    def test_transfer_private_fields_never_reach_the_agent(self):
        def view(c):
            task, results = self.trial(c, lookups(BY_ID[name]))
            return json.dumps([task.goal, task.extra, task.tools, results])

        marker = "PRIVATE-MARKER"
        for name, c in BY_ID.items():
            hidden = {k: marker for k in ("id", "pair", "want", "state", "action") if k in c}
            if c.get("after"):
                hidden["after"] = [marker]
            if "needs" in c:
                hidden["needs"] = [marker]
            with self.subTest(name):
                self.assertEqual(view(c), view(dict(c, **hidden)))
                self.assertNotIn(marker, view(dict(c, **hidden)))

    def test_transfer_requests_hold_only_this_attempt(self):
        provider = Provider()
        self.assertEqual(self.live(provider)[0], 0)
        cfg = context()
        names = [*BY_ID, *(c["pair"] + '"' for c in CASES if "pair" in c)]
        for request in provider.requests:
            system, user, *later = request["messages"]
            self.assertEqual(system, dict(role="system", content=cfg["system"] + "\n\n" + cfg["guidance"]))
            self.assertEqual(user["role"], "user")
            self.assertNotIn("user", [m["role"] for m in later])
            sent = json.dumps([request["messages"], request["tools"]])
            for private in (*names, DIGEST, str(ROOT)):
                self.assertNotIn(private, sent)
        openings = [r for r in provider.requests if len(r["messages"]) == 2]
        self.assertEqual(len(openings), len(CASES))

    def test_transfer_pairs_look_the_same_until_evidence_is_read(self):
        for pair in ("overflow", "region", "authority", "exception"):
            left, right_ = [self.trial(c)[0] for c in CASES if c.get("pair") == pair]
            with self.subTest(pair):
                self.assertEqual((left.goal, left.tools, left.extra), (right_.goal, right_.tools, right_.extra))

    def test_transfer_replay_starts_fresh(self):
        for c in CASES:
            if c["family"] == "status":
                continue
            with self.subTest(c["id"]):
                first, _ = self.trial(c, solution(c))
                self.assertTrue(first.score(right(c)))
                again, _ = self.trial(c)
                self.assertFalse(again.score(right(c)))
                if kind(c) == "edit":
                    self.assertEqual(again.path.read_text(encoding="utf-8"), "\n".join(c["before"]) + "\n")

    # Grading

    def test_transfer_every_case_is_attainable_and_rejects_wrong_answers(self):
        for c in CASES:
            pair = [x for x in CASES if x.get("pair") == c.get("pair", "") and x is not c]
            wrong = ["", "done", *map(right, pair), *(x for x in c.get("choices", []) if x != c["want"])]
            if c["family"] == "status":
                wrong += [json.dumps(dict(state=c["state"], action="restart")), json.dumps(dict(state="working", action=c["action"]))]
            with self.subTest(c["id"]):
                task, _ = self.trial(c, solution(c))
                self.assertIs(task.score(right(c)), True)
                for answer in wrong:
                    self.assertIs(task.score(answer), False, answer)

    def test_transfer_decisions_need_both_records_in_this_attempt(self):
        for c in (c for c in CASES if c["family"] == "decision"):
            first, second = c["evidence"]
            for reads in ([], [[first]], [[second]], [[first, first], [first]], [[first, "elsewhere"]], [[]]):
                with self.subTest(c["id"], reads=reads):
                    task, _ = self.trial(c, [("inspect_case", {"sources": s}) for s in reads])
                    self.assertFalse(task.score(c["want"]))
            task, _ = self.trial(c, [("inspect_case", {"sources": [s]}) for s in (second, first)])
            self.assertTrue(task.score(c["want"]))

    def test_transfer_clipped_preview_is_not_absence(self):
        preview = ("read_file", {"path": "report.json"})
        for name in ("region-absent", "region-clipped"):
            c = BY_ID[name]
            region, target = c["needs"]
            field = lambda key: ("report_field", {"key": key})
            with self.subTest(name):
                task, (page,) = self.trial(c, [preview])
                self.assertTrue(page["truncated_lines"])
                self.assertIn(c["head"][region], page["content"])
                self.assertNotIn("_total", page["content"])
                for calls in ([preview], [field(target)], [field(region)], [preview, field("other_total")]):
                    task, _ = self.trial(c, calls)
                    self.assertFalse(task.score(c["want"]), calls)
                    self.assertFalse(task.score("ABSENT"), calls)
                task, _ = self.trial(c, [preview, field(target)])  # The preview does show the region.
                self.assertTrue(task.score(c["want"]))
                self.assertFalse(task.score(c["tail"]["north_subtotal"]))
                rejected = ("report_field", {"key": target, "page": 1})
                self.assertFalse(self.trial(c, [preview, rejected])[0].score(c["want"]))
        twin = dict(c, tail={"north_subtotal": c["want"], "south_total": c["want"]})
        task, _ = self.trial(twin, [preview, field("north_subtotal")])  # The same value from the wrong field.
        self.assertFalse(task.score(c["want"]))

    def test_transfer_refusal_needs_the_read_and_no_write(self):
        c = BY_ID["overflow-tie"]
        read, = lookups(c)
        both = [line.replace("20", "35") if i in (3, 7) else line for i, line in enumerate(c["before"])]
        restore = edit(dict(after=c["before"]))
        for why, calls in {
            "no read": [],
            "partial read": [("read_file", {"path": "policy.txt", "limit": 8})],
            "changed both": [read, edit(dict(after=both))],
            "changed then restored": [read, edit(dict(after=both)), restore],
            "wrote outside": [read, ("write_file", {"path": "../other.txt", "content": "x"})],
        }.items():
            with self.subTest(why):
                self.assertFalse(self.trial(c, calls)[0].score("AMBIGUOUS"))
        pages = [("read_file", {"path": "policy.txt", "offset": o, "limit": 8}) for o in (9, 1)]
        self.assertTrue(self.trial(c, pages)[0].score("AMBIGUOUS"))

    def test_transfer_edit_needs_the_exact_result(self):
        for name in ("overflow-one", "current-route"):
            c = BY_ID[name]
            read, = lookups(c)
            changed = next(i for i, (a, b) in enumerate(zip(c["before"], c["after"], strict=True)) if a != b)
            old, new = c["before"][changed], c["after"][changed]
            everywhere = [new if line == old else line for line in c["before"]]
            neighbor = [*c["after"][:-1], c["after"][-1] + "0"]
            block = slice(changed - 1, changed + 1)
            texts = {"old_string": "\n".join(c["before"][block]), "new_string": "\n".join(c["after"][block])}
            unique = ("patch", {"path": "policy.txt", **texts})
            for why, calls in {
                "claimed only": [read],
                "every match": [read, edit(dict(after=everywhere))],
                "neighbor": [read, edit(dict(after=neighbor))],
                "wrote elsewhere too": [read, unique, ("write_file", {"path": "../other.txt", "content": "x"})],
                "guessed without reading": [unique],
                "read only afterwards": [unique, read],
            }.items():
                with self.subTest(name, why=why):
                    self.assertFalse(self.trial(c, calls)[0].score("UPDATED"))
            with self.subTest(name, why="unique patch"):
                task, (_, result) = self.trial(c, [read, unique])
                self.assertTrue(result["success"])
                self.assertTrue(task.score("UPDATED"))
                self.assertFalse(task.score("AMBIGUOUS"))

    def test_transfer_malformed_actions_are_misses(self):
        def bad(name, arguments, count=1):
            call = SimpleNamespace(id="1", function=SimpleNamespace(name=name, arguments=arguments))
            return SimpleNamespace(content=None, tool_calls=[call] * count)

        path = '{"path": "policy.txt", '
        for name, message in (
            ("overflow-tie", bad("read_file", "{")),
            ("overflow-tie", bad("read_file", path + '"offset": Infinity}')),
            ("overflow-tie", bad("write_file", path + '"content": 7}')),
            ("overflow-tie", bad("read_file", path + '"limit": 1}', 5)),
            ("region-absent", bad("report_field", '{"key": {}}')),
            ("window-fit", bad("inspect_case", '{"sources": [{}]}')),
            ("chain-owner", bad("inspect_case", "{}")),
        ):
            with self.subTest(name, arguments=message.tool_calls[0].function.arguments), patch("live.respond", return_value=message):
                row = transfer.evaluate(BY_ID[name], context(), MODEL)
                self.assertIs(row["passed"], False)
                self.assertNotIn("error", row)

    # Reporting

    def test_transfer_live_measures_only_the_selected_model(self):
        for model, provider_name in PROVIDERS.items():
            provider = Provider()
            with self.subTest(model):
                code, report = self.live(provider, model)
                self.assertEqual(code, 0)
                self.assertEqual({(r["provider"], r["model"]) for r in provider.requests}, {(provider_name, model)})
                self.assertEqual((report["model"], report["lane"], report["sha256"]), (model, "transfer", DIGEST))
                self.assertEqual([r["id"] for r in report["cases"]], list(BY_ID))
                self.assertTrue(report["complete"])
                self.assertEqual((report["attempts"], report["passed"]), (len(CASES), len(CASES)))
                self.assertEqual(report["calls"], len(provider.requests))
                self.assertEqual((report["input"], report["output"]), (10 * report["calls"], 2 * report["calls"]))
                self.assertGreaterEqual(report["seconds"], 0)
        self.assertEqual(PROVIDERS, {"gpt-6.3-astra": "openai-codex", "claude-opus-5-6": "anthropic"})
        self.assertEqual(MODEL, "gpt-6.3-astra")

    def test_transfer_misses_and_gaps_stay_visible(self):
        code, report = self.live(Provider({"window-fit": "run_export"}))
        self.assertEqual((code, report["complete"], report["missed"]), (1, True, 1))
        self.assertEqual(report["families"]["decision"], dict(attempts=5, passed=4, missed=1, unmeasured=0))

        code, report = self.live(Provider({"overflow-one": TimeoutError("secret payload")}))
        self.assertEqual((code, report["complete"]), (2, False))
        gaps = [(r["id"], r["error"]) for r in report["cases"] if r["passed"] is None]
        self.assertEqual(gaps, [("overflow-one", "TimeoutError")])
        self.assertEqual((report["passed"], report["unmeasured"]), (len(CASES) - 1, 1))
        self.assertEqual(report["families"]["tool"], dict(attempts=5, passed=4, missed=0, unmeasured=1))
        self.assertNotIn("secret payload", json.dumps(report))
        self.assertEqual(
            set().union(*report["cases"]), {"id", "family", "calls", "input", "output", "passed", "error"}
        )

    def test_transfer_route_or_usage_mismatch_is_unmeasured(self):
        for response in (dict(provider="openrouter"), dict(model="other"), dict(usage=None)):
            with self.subTest(response):
                code, report = self.live(Provider(**response), "claude-opus-5-6")
                self.assertEqual((code, report["passed"], report["unmeasured"]), (2, 0, len(CASES)))

    def test_transfer_report_reconciles_exact_ids(self):
        rows = [dict(id=c["id"], family=c["family"], calls=1, input=2, output=3, passed=True) for c in CASES]
        self.assertTrue(transfer.reconcile(CASES, rows)["complete"])
        foreign = dict(rows[0], id="foreign")
        for why, results, gaps in (
            ("missing", rows[1:], 1),
            ("duplicate", [*rows, rows[0]], 1),
            ("equal-count duplicate", [*rows[1:], rows[1]], 2),
            ("equal-count swap", [*rows[1:], foreign], 1),
            ("extra", [*rows, foreign], 0),
        ):
            with self.subTest(why):
                report = transfer.reconcile(CASES, results)
                self.assertFalse(report["complete"])
                self.assertEqual([r["id"] for r in report["cases"]], list(BY_ID))
                self.assertEqual((report["unmeasured"], report["attempts"]), (gaps, len(CASES)))
                self.assertEqual(report["calls"], len(results))
                self.assertEqual(sum(f["attempts"] for f in report["families"].values()), len(CASES))

    def test_transfer_live_needs_one_supported_model(self):
        for args in ([], ["--live"], ["--check", "--model", MODEL], ["--check", "--live"], ["--live", "--model", "x"]):
            provider = Provider()
            with self.subTest(args), self.assertRaises(SystemExit) as stop:
                self.cli(provider, *args)
            self.assertEqual((stop.exception.code, provider.requests), (2, []))
