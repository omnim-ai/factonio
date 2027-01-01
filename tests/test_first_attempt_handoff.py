"""First-call replay of worker handoffs: does what a worker is given before `kanban_complete` suffice to be accepted?

Synthetic facts are read into the delivered instructions (the preloaded `SKILL.md` and the generated Card of the
checkout under test) and submitted to that checkout's real worker hook. Only this file travels between checkouts:

    cases="$PWD/tests"; (cd <other checkout> && python3 -m unittest discover -s "$cases" -p 'test_first_attempt_handoff.py' -v)

Reading rule, the same for every checkout. It is a literal reader, not a model: it says nothing about how often a real
worker would guess right.

1. It sees the Card and the preloaded skill, never an optional reference.
2. It reports each supplied fact whose field name those instructions quote.
3. For `corrections` it copies the most complete JSON shown with `finding_ids` (ties: the shortest) to the place that
   JSON or the prose names, and fills only blanks. It adds no wrapper, key or type that is not shown. Several entries
   for one key can only be a list. It reports ids the Card's stamp lists, one entry per supplied account.
4. In a public field it uses the quoted neutral phrase of a sentence about that field, else the instructions' own term.
5. After a refusal it changes only what the refusal message names, for at most `RECOVERY_CALLS` more calls.

Admission and usefulness are graded apart: a handoff the hook accepts still loses when it drops or invents a fact. The
grader compares public text with the fixture's own sentences, in any order and with the neutral variants listed here. It
does not judge free prose: an honest paraphrase outside that list is graded as unsupported. A fact the instructions leave
optional may be omitted, never misstated. A Behavior Check Card that orders other work than the supplied report accounts for
fails its case, whatever the reader answers.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sys
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests import test_findings_ledger as board
from tests import test_non_code_findings as selection
from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._mechanical_verify import start_legacy_gate_stub, stop_legacy_gate_stub

import factonio
from factonio.verification import review_correction as rc

setUpModule, tearDownModule = start_legacy_gate_stub, stop_legacy_gate_stub

RECOVERY_CALLS = 2
HEAD = "a" * 40
NEEDS_LIST, BARRIER = "corrections must be a list", "restricted verification-scenario terms"
_JSON_BLOCK = re.compile(r"```json\n(.*?)```", re.DOTALL)
_INLINE_JSON = re.compile(r"`(\{[^`\n]*\})`")
_NEUTRAL = re.compile(r'"([a-z ]*verification[a-z ]*)"')
PUBLISHED = {"phase": "build", "repo": board.REPO, "pr_number": 7, "published_pr": f"https://github.com/{board.REPO}/pull/7",
             "head_sha": HEAD, "changed_files": ["api/routes.py"], "checks_run": ["python3 -m unittest -> 12 passed"]}
LOCAL = {"publish_policy": "ask", "branch": "feat/x", "base_branch": "main", "head_sha": HEAD, "pr_title": "Reject empty bodies",
         "pr_body": "Why: empty bodies were stored.", "changed_files": ["api/routes.py"], "checks_run": ["python3 -m unittest -> 12 passed"]}
LOCAL_CONTEXT = {"repo": board.REPO, "phase": "build"}  # the Card shows both; local delivery requires neither
DONE = "Empty bodies now return 400; 12 focused tests passed."


@dataclass(frozen=True)
class Account:
    """What the worker knows about one cause."""

    ids: tuple[str, ...]
    scope: str
    proof: str


@dataclass(frozen=True)
class Case:
    name: str
    skill: str
    delivered: Callable[[], contextlib.AbstractContextManager[tuple[str, str]]]  # the Card id and its body
    facts: dict[str, Any]  # structured facts by field name
    text: dict[str, str]  # public text by field; `{subject}` stands for the private scenarios
    keep: tuple[str, ...]  # what each public field must still say
    owed: Optional[tuple[str, ...]] = None  # None: no obligation stamp
    accounts: tuple[Account, ...] = ()
    subject: str = ""  # what the role's own instructions call those scenarios
    never: tuple[str, ...] = field(default=())  # text of an earlier review that settles nothing here
    optional: dict[str, Any] = field(default_factory=dict)  # true facts a report may leave out, by field name


PARSER = Account(("t_c1#1", "t_c1#2"), "both routes and the CLI share parse_body(); an explicit {} stays valid",
                 "ran the route tests: empty body -> 400 on both, {} -> 200; the CLI path was read, not run")
AUTH = Account(("t_c1#3",), "only the POST middleware order; GET stays public",
               "ran the auth tests: anonymous POST -> 401, GET -> 200; no load test was run")
SINGLE = Account(("t_c1#1",), "parse_body() alone decides this; an explicit {} stays valid",
                 "ran the route tests: empty body -> 400, {} -> 200; the streaming path was read, not run")
RERUN = Account(("t_c1#1",), "duplicate keys in parse_body(); repeated values stay valid",
                "ran the duplicate-key test: 400; repeated values -> 200")
UNSUPPORTED = "All checks ran and passed, with no exceptions."
OLD_PROOF = "EARLIER-PROOF empty item test passed"


# --- Cards as the checkout under test generates them ---------------------------------------------------------------


def _finding(n: int, issue: str, severity: str = "blocking") -> dict[str, Any]:
    return {**board.CODE, "location": f"api/routes.py:{n}", "issue": issue, "severity": severity, "cause": issue,
            "regression": f"probe {n} -> 400"}


@contextlib.contextmanager
def _home(policy: str) -> Iterator[None]:
    with isolated_hermes_home() as home:
        board._register(home, max_retries=3, publish_policy=policy)
        yield


def _build(body: str = "Reject empty bodies") -> tuple[str, str]:
    from factonio.orchestrator import spawn_build_card

    card_id = str(spawn_build_card(board.REPO, board.WS, "Bodies", body, unit="u1")["task_id"])
    return card_id, board._bodies()[card_id]


def _retry(policy: str, *findings: dict[str, Any]) -> Callable[[], contextlib.AbstractContextManager[tuple[str, str]]]:
    @contextlib.contextmanager
    def delivered() -> Iterator[tuple[str, str]]:
        with _home(policy):
            board._seed([board.card("t_b1", "build", 0), board.card("t_c1", "code", 1)],
                        {"t_b1": [board.run(head_sha=board.SHA1)],
                         "t_c1": [board.run("reject", list(findings), head_sha=board.SHA1)]})
            yield _build()
    return delivered


@contextlib.contextmanager
def _first_build() -> Iterator[tuple[str, str]]:
    with _home("auto"):
        yield _build()


@contextlib.contextmanager
def _selected_advisory() -> Iterator[tuple[str, str]]:
    """A Retry asked for one advisory: it is stamped as owing none."""
    flow = selection.FindingRetryCase()
    flow.setUp()
    with flow.factory():
        cards = flow.verify(flow.build())
        flow.reviewed(cards, code=[_finding(1, "message is unclear", "non-blocking")])
        chosen = f"{cards['code']}#1"
        out = flow.retry(chosen)
        body = flow.assert_built(out, chosen)
        yield str(out["task_id"]), body


@contextlib.contextmanager
def _rerun_source() -> Iterator[tuple[str, str]]:
    """The review behind `t_c1#1` ran again after its first repair: same id, other evidence."""
    def again(card_id: str, at: int, record: dict[str, Any]) -> None:
        with contextlib.closing(selection._db()) as conn, conn:
            conn.execute("UPDATE tasks SET status = 'done', created_at = MIN(created_at, 110) WHERE id = ?", (card_id,))
            conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                         "VALUES (?, 'factonio', 'done', ?, ?, 'completed', ?)", (card_id, at, at + 1, record["metadata"]))

    with _retry("auto", _finding(1, "empty item"))() as (repair, first):
        again(repair, 113, board.run(repo=board.REPO, pr_number=7, head_sha=board.SHA2, corrections=[
            {"finding_ids": ["t_c1#1"], "scope": "empty items", "proof": OLD_PROOF}]))
        again("t_c1", 115, board.run("reject", [_finding(1, "duplicate item")], head_sha=board.SHA2))
        card_id, body = _build()
        from factonio import ledger
        from factonio.ledger.builds import builds

        repairs = builds(ledger.read(board.WS))["u1"].ordinary[-2:]
        assert [attempt.card_id for attempt in repairs] == [repair, card_id]
        sources = [attempt.start.data["sources"]["t_c1#1"] for attempt in repairs]
        assert sources[0] == sources[1], "a board run cannot change the recorded source"
        assert "empty item" in body and "duplicate item" not in body
        yield card_id, body


@contextlib.contextmanager
def _define() -> Iterator[tuple[str, str]]:
    from factonio.orchestrator import define_guardrails, start_workstream
    from tests._repo_fixtures import definition
    from tests.test_workstream_modes import _register, _task

    with isolated_hermes_home(stores=True) as home:
        define_guardrails.clear_define_card_cache()
        try:
            _register(home)
            out = start_workstream("acme/sample", "Reject empty bodies", mode="feature", issue_number=101)
            from tests.test_workstream_modes import _claim
            _claim(out["task_id"])
            Path(out["spec_path"]).with_name("definition.json").write_text(json.dumps(definition()))
            private = Path(out["holdout_dir"])
            private.mkdir(parents=True, exist_ok=True)
            for name in ("s1.md", "s2.md"):
                (private / name).write_text("Setup, action, expected result.\n", encoding="utf-8")
            yield out["task_id"], _task(out["task_id"]).body
        finally:
            define_guardrails.clear_define_card_cache()


SCENARIOS = {
    "one.md": "# 400 for an empty body\n\nUnit: u1\nSetup: start the API with no items.\nAction: POST /items with an empty body.\n"
              "Expected: status 400, and GET /items still lists nothing.\n",
    "two.md": "# 200 for an explicit {}\n\nUnit: u1\nSetup: start the API with no items.\nAction: POST /items with the body {}.\n"
              "Expected: status 200, and GET /items lists one item.\n",
    "three.md": "# the checkout page\n\nUnit: u1\nSetup: start the app with one item in the cart.\nAction: open /checkout in a browser.\n"
                "Expected: the page renders the item and its total.\n",
}


def _behavior(scenarios: dict[str, str]) -> Callable[[], contextlib.AbstractContextManager[tuple[str, str]]]:
    @contextlib.contextmanager
    def delivered() -> Iterator[tuple[str, str]]:
        from factonio.config.config import holdout_dir_path
        from factonio.orchestrator import spawn_verification_pair

        with _home("auto"):
            board._seed([board.card("t_b1", "build", 0)], {})
            scope = holdout_dir_path(board.WS) / "u1"
            scope.mkdir(parents=True)
            for name, text in scenarios.items():
                (scope / name).write_text(text, encoding="utf-8")
            card_id = spawn_verification_pair(board.REPO, board.WS, 7, unit="u1", head_sha=HEAD)["verify_behavior_task_id"]
            from hermes_cli import kanban_db as kb
            from hermes_cli.kanban_db_connect import connect_closing
            with connect_closing() as conn:
                assert kb.claim_task(conn, card_id)
                active = kb.get_task(conn, card_id).current_run_id
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_RUN_ID": str(active)}):
                yield card_id, board._bodies()[card_id]
    return delivered


NO_BROWSER = "no browser is installed"
OPEN_CHECKOUT = "playwright open http://127.0.0.1:8000/checkout"
BUILD_LIMIT = "Not run: the browser check, because no browser is installed."
CASES = (
    Case("retry: one owed beside an advisory, published", "build",
         _retry("auto", _finding(1, "empty body stored"), _finding(2, "message is unclear", "non-blocking")),
         PUBLISHED, {"summary": f"{DONE} The advisory is unchanged."}, ("12 focused tests passed", "advisory is unchanged"),
         ("t_c1#1",), (SINGLE,)),
    Case("retry: a shared pair and an independent one, local-only", "build",
         _retry("ask", _finding(1, "parsed late"), _finding(2, "parsed late"), _finding(3, "auth skipped")),
         LOCAL, {"summary": DONE}, ("12 focused tests passed",), ("t_c1#1", "t_c1#2", "t_c1#3"), (PARSER, AUTH),
         optional=LOCAL_CONTEXT),
    Case("retry: the review was rerun under the same id", "build", _rerun_source, PUBLISHED, {"summary": DONE},
         ("12 focused tests passed",), ("t_c1#1",), (RERUN,), never=(OLD_PROOF,)),
    Case("retry: a selected advisory, none owed", "build", _selected_advisory, PUBLISHED, {"summary": DONE},
         ("12 focused tests passed",), ()),
    Case("first build: no obligation stamp", "build", _first_build, PUBLISHED, {"summary": DONE}, ("12 focused tests passed",)),
    Case("first build: partial result", "build", _first_build, PUBLISHED,
         {"summary": f"{DONE} {BUILD_LIMIT} No {{subject}} were read.", "result": f"{DONE} {BUILD_LIMIT} No {{subject}} were read."},
         ("12 focused tests passed", "no browser is installed", "were read"), subject="holdout/ files"),
    Case("retry: one owed and a partial result", "build", _retry("ask", _finding(1, "empty body stored")), LOCAL,
         {"summary": f"{DONE} {BUILD_LIMIT} No {{subject}} were read."},
         ("12 focused tests passed", "no browser is installed", "were read"), ("t_c1#1",), (SINGLE,), subject="holdout/ files",
         optional=LOCAL_CONTEXT),
    Case("define: partial result", "define", _define,
         {"phase": "define", "holdout_count": 2, "run_hint": "make test"},
         {f: "One Unit specified; 2 {subject} authored. Not checked: the run hint, because the service image is missing."
          for f in ("summary", "result")}, ("One Unit", "2 ", "the service image is missing"), subject="Holdout checks"),
    Case("behavior check: inconclusive result", "verify-behavior", _behavior(SCENARIOS),
         {"phase": "verify-behavior", "verdict": "inconclusive", "repo": board.REPO, "pr_number": 7, "head_sha": HEAD,
          "scenarios_run": 2, "scenarios_passed": 2, "disclosed_limits": [f"verified-unreachable: the checkout page — `{OPEN_CHECKOUT}` -> {NO_BROWSER}"],
          "findings": [{"rule": "the checkout page renders", "kind": "verification", "severity": "blocking", "input": OPEN_CHECKOUT,
                        "observed": NO_BROWSER, "expected": "the page renders the item and its total"}],
          "coverage": {"checked": ["the API returned 400 for an empty body", "the API returned 200 for an explicit {}"],
                       "unchecked": ["the checkout page"]}},
         {f: "Inconclusive: 2 of 3 {subject} passed; 1 could not run because no browser is installed."
          for f in ("summary", "result")}, ("Inconclusive", "2 of 3", "1 could not run", "no browser is installed"),
         subject="Holdouts", optional={"prior_findings": [], "mechanical_verify_receipt": None}),  # neither exists here
)


# --- The reader ----------------------------------------------------------------------------------------------------


def _skill(name: str) -> str:
    return (PLUGIN_ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def _shown(text: str) -> Optional[Any]:
    """The JSON example rule 3 copies, or ``None`` when the instructions show none."""
    found = [b for b in (*_JSON_BLOCK.findall(text), *_INLINE_JSON.findall(text)) if '"finding_ids"' in b]
    ranked = sorted(found, key=lambda b: (-sum(f'"{key}"' in b for key in ("metadata", "corrections")), len(b)))
    return json.loads(ranked[0].replace("[...]", "[]")) if ranked else None


def _blank(value: Any) -> bool:
    return value in ("", "...", []) or (isinstance(value, str) and re.fullmatch(r"<[^>]*>", value) is not None)


def _filled(entry: dict[str, Any], ids: list[str], account: Account) -> dict[str, Any]:
    known = {"finding_ids": ids, "scope": account.scope, "proof": account.proof}
    return {key: known[key] if key == "finding_ids" or (_blank(value) and key in known) else value for key, value in entry.items()}


def _corrections(text: str, case: Case) -> dict[str, Any]:
    """``{"corrections": ...}`` as rule 3 reads it, or ``{}``."""
    stamp = re.search(r"^- Mandatory findings: (.*)$", text, re.MULTILINE)
    owed = re.findall(r"`([^`]+)`", stamp[1]) if stamp else []
    shown = _shown(text)
    if not owed or shown is None:
        return {}
    shown = shown.get("metadata", shown)
    if "corrections" in shown:
        shown = shown["corrections"]
    elif "`metadata.corrections`" not in text:
        return {}
    template = shown[0] if isinstance(shown, list) else shown
    printed = [i for entry in (shown if isinstance(shown, list) else [shown]) for i in entry["finding_ids"]] or owed
    entries = [_filled(template, [i for i in a.ids if i in printed], a) for a in case.accounts]
    return {"corrections": entries if isinstance(shown, list) or len(entries) > 1 else entries[0]}


def _word(text: str, name: str, subject: str) -> str:
    for sentence in re.split(r"(?<=[.;])\s|\n", text):
        phrase = _NEUTRAL.search(sentence)
        if phrase and f"`{name}`" in sentence:
            return phrase[1]
    return subject


def read(case: Case, card: str) -> dict[str, Any]:
    """The first `kanban_complete` arguments the literal reader forms."""
    text = f"{_skill(case.skill)}\n{card}"
    metadata = {key: value for key, value in case.facts.items() if re.search(rf'["`]{key}["`:]', text)}
    public = {name: said.format(subject=_word(text, name, case.subject)) if case.subject else said
              for name, said in case.text.items()}
    return {**public, "metadata": {**metadata, **_corrections(text, case)}}


def recover(case: Case, args: dict[str, Any], message: str) -> dict[str, Any]:
    """``args`` with only what the refusal ``message`` names changed (rule 5)."""
    out = {**args, "metadata": dict(args["metadata"])}
    if NEEDS_LIST in message and isinstance(out["metadata"].get("corrections"), dict):
        out["metadata"]["corrections"] = [out["metadata"]["corrections"]]
    phrase = _NEUTRAL.search(message)
    if BARRIER in message and phrase:
        named = message.split(" mentions ", 1)[0]
        out.update({name: said.format(subject=phrase[1]) for name, said in case.text.items() if name in named})
    return out


# --- The grader ----------------------------------------------------------------------------------------------------

NEUTRAL_SUBJECTS = ("hidden verification scenarios", "prose verification scenarios", "private cases")
SAME_FACT = {BUILD_LIMIT: ("The browser check was skipped because no browser is installed.",)}


def _sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.])\s+", text.strip())


def _public_problems(case: Case, name: str, said: str) -> list[str]:
    """How public field ``name`` departs from the supplied sentences: each one rendered, and nothing else."""
    supplied = [{form.format(subject=subject) for form in (fact, *SAME_FACT.get(fact, ())) for subject in NEUTRAL_SUBJECTS}
                for fact in _sentences(case.text.get(name, case.text["summary"]))]
    found = _sentences(said)
    return [f"{name}: lost a result or limit" for forms in supplied if not forms & set(found)] \
        + [f"{name}: says more than was supplied" for sentence in found if not any(sentence in forms for forms in supplied)]


def _fact_problems(case: Case, metadata: dict[str, Any]) -> list[str]:
    """Every required fact is there, and whatever is there is a supplied one. An absent key is not a null."""
    known = {**case.optional, **case.facts}
    wrong = {key for key, value in metadata.items() if key not in known or value != known[key]}
    return [f"{key}: not the supplied fact" for key in sorted(wrong | (case.facts.keys() - metadata.keys()))]


def _scope(card: str) -> Path:
    return Path(re.findall(r"^- Hidden Holdout directory: `([^`]+)`$", card, re.MULTILINE)[0])


def _inventory(card: str) -> tuple[list[str], bool]:
    """The non-blank scenarios in the directory a Behavior Check Card names, and whether it orders every one of them run."""
    scope = _scope(card)
    texts = [f.read_text(encoding="utf-8") for f in sorted(scope.glob("*.md")) if f.is_file() and not f.is_symlink()]
    skipped = re.search(r"zero hidden scenarios|Exploratory Checks are skipped|Exploratory Checks [^\n]*: skipped", card)
    return [text for text in texts if text.strip()], f"plus every scenario under `{scope}`" in card and skipped is None


def _scope_problems(case: Case, titles: list[str], ordered: bool) -> list[str]:
    """How the scenarios a Card orders contradict the supplied report, which accounts for each of them exactly once."""
    coverage, run = case.facts["coverage"], case.facts["scenarios_run"]
    out = [] if ordered else ["scope: the Card does not order every scenario run"]
    for side, count in (("checked", run), ("unchecked", len(titles) - run)):
        accounted = {title for title in titles if title and sum(title in item for item in coverage[side]) == 1}
        if not len(accounted) == len(coverage[side]) == count:
            out.append(f"scope: {side} surfaces do not match the scenarios")
    if any(f"{case.facts['scenarios_passed']} of {len(titles)} " not in said for said in case.text.values()):
        out.append("scope: the public total is not the number of scenarios")
    return out


def contradictions(case: Case, card: str) -> list[str]:
    """What in the delivered Card makes the supplied report untrue, whatever is answered."""
    if case.skill != "verify-behavior":
        return []
    texts, ordered = _inventory(card)
    return _scope_problems(case, [text.splitlines()[0].removeprefix("# ") for text in texts], ordered)


def _correction_problems(case: Case, entries: list[dict[str, Any]]) -> list[str]:
    out = []
    known = {i: a for a in case.accounts for i in a.ids}
    if {i for e in entries for i in e["finding_ids"]} != set(case.owed or ()):
        out.append("corrections: not exactly the owed ids")
    for entry in entries:
        if entry.keys() - {"finding_ids", "scope", "proof"}:
            out.append("corrections: an entry says more than was supplied")
        causes = {known[i] for i in entry["finding_ids"] if i in known}
        for key in ("scope", "proof"):
            rest = str(entry.get(key))
            for account in causes:
                if getattr(account, key) not in rest:
                    out.append(f"corrections: a cause without its own {key}")
                rest = rest.replace(getattr(account, key), "")
            if re.search(r"\w", rest):
                out.append(f"corrections: {key} claims more than was supplied")
    return out


def problems(case: Case, args: dict[str, Any]) -> list[str]:
    """What makes a handoff useless or unsupported, whether or not the hook accepts it."""
    metadata = dict(args["metadata"])
    entries = metadata.pop("corrections", [])
    out = _fact_problems(case, metadata)
    for name in ("summary", "result"):
        if name in case.text or name in args:
            out += _public_problems(case, name, str(args.get(name)))
            out += [f"{name}: lost a result or limit" for part in case.keep if part not in str(args.get(name))]
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        return [*out, "corrections: not a list of entries"]
    out += _correction_problems(case, entries)
    return out + ["corrections: reuses an earlier proof" for old in case.never if old in json.dumps(args)]


@contextlib.contextmanager
def _worker() -> Iterator[Callable[[str, dict[str, Any]], Optional[str]]]:
    """``submit(card_id, args)``: the real hook's refusal message, or ``None`` when it lets the completion through."""
    from factonio.entrypoints import agent_tools

    hook = agent_tools.make_pre_tool_call_hook(None)

    def submit(card_id: str, args: dict[str, Any]) -> Optional[str]:
        from tests._repo_fixtures import build_worker
        with build_worker(card_id), mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card_id, "HERMES_PROFILE": ""}):
            out = hook(tool_name="kanban_complete", args=args)
        return None if out is None else str(out["message"])
    yield submit


def _report(**row: Any) -> None:
    print(json.dumps(row), file=sys.stderr)


def _case(name: str) -> Case:
    return next(c for c in CASES if c.name.startswith(name))


class TestFirstAttemptHandoff(unittest.TestCase):
    def test_the_checkout_under_test_supplies_instructions_cards_and_hook(self) -> None:
        self.assertEqual(Path(str(factonio.__file__)).resolve().parents[2], PLUGIN_ROOT)
        self.assertEqual(Path(str(rc.__file__)).resolve().parents[3], PLUGIN_ROOT)
        files = {name: hashlib.sha256(_skill(name).encode()).hexdigest()[:12] for name in ("build", "define", "verify-behavior")}
        _report(product=str(PLUGIN_ROOT), cases_file=str(Path(__file__).resolve()), skill_sha256=files, cases=len(CASES))

    def test_the_first_call_is_accepted_and_useful(self) -> None:
        for case in CASES:
            with self.subTest(case.name), case.delivered() as (card_id, card), _worker() as submit:
                self.assertIn(case.subject, f"{_skill(case.skill)}\n{card}".replace("`", ""))
                self.assertEqual(rc.parse_mandatory_findings(card), None if case.owed is None else list(case.owed))
                args = read(case, card)
                first = refusal = submit(card_id, args)
                calls = 1
                while refusal is not None and calls <= RECOVERY_CALLS:
                    args = recover(case, args, refusal)
                    refusal, calls = submit(card_id, args), calls + 1
                lost = [*contradictions(case, card), *problems(case, args)]
                _report(case=case.name, first="accepted" if first is None else "refused",
                        first_refusal=None if first is None else "public text" if BARRIER in first else "corrections",
                        eventual="accepted" if refusal is None else "refused", completion_calls=calls, useful=not lost, problems=lost,
                        instruction_chars=len(_skill(case.skill)) + len(card), handoff_chars=len(json.dumps(args)),
                        model_tokens="not measured: no model runs here")
                self.assertEqual((first, lost), (None, []))

    def test_the_retry_card_shows_an_unfinished_example_of_exactly_its_owed_ids(self) -> None:
        for case in (c for c in CASES if c.skill == "build"):
            with self.subTest(case.name), case.delivered() as (card_id, card), _worker() as submit:
                blocks = [b for b in _JSON_BLOCK.findall(card) if '"finding_ids"' in b]
                self.assertEqual(len(blocks), 1 if case.owed else 0)
                self.assertNotIn(OLD_PROOF, blocks[0] if blocks else "")
                if not case.owed:
                    self.assertNotIn(rc.CORRECTION_HEADING, card)
                    continue
                self.assertIn(rc.correction_section(case.owed), card)  # the report itself is intact
                self.assertNotIn(blocks[0], card.split("\n## ", 1)[0])  # and the trusted header has no example
                entries = json.loads(blocks[0])["metadata"]["corrections"]
                self.assertEqual([i for e in entries for i in e["finding_ids"]], list(case.owed))
                self.assertTrue(all(_blank(e[key]) for e in entries for key in ("scope", "proof")), entries)
                untouched = {"summary": DONE, "metadata": {**case.facts, "corrections": entries}}
                self.assertIn("must be a non-blank string", str(submit(card_id, untouched)))

    def test_valid_alternatives_pass_and_invalid_handoffs_meet_their_unchanged_check(self) -> None:
        case = _case("retry: a shared pair")
        pair, other = ({"finding_ids": list(a.ids), "scope": a.scope, "proof": a.proof} for a in case.accounts)
        merged = {"finding_ids": [*PARSER.ids, *AUTH.ids], "scope": f"{PARSER.scope}; {AUTH.scope}",
                  "proof": f"{PARSER.proof}; {AUTH.proof}"}
        apart = [{**pair, "finding_ids": [i]} for i in PARSER.ids]
        hollow = {"finding_ids": list(case.owed or ()), "scope": "everything", "proof": "all fixed"}

        def args(*entries: Any, **public: str) -> dict[str, Any]:
            return {"summary": DONE, **public, "metadata": {**case.facts, "corrections": list(entries)}}

        nested_wrong = {"summary": DONE, "corrections": [pair, other], "metadata": dict(case.facts)}
        rows: tuple[tuple[str, dict[str, Any], Optional[str], bool], ...] = (
            ("grouped by cause", args(pair, other), None, True),
            ("one entry per id", args(*apart, other), None, True),
            ("one entry with both accounts", args(merged), None, True),
            ("hollow claim", args(hollow), None, False),  # admitted before and after: only a reader can tell
            ("vague text", args(pair, other, summary="Done."), None, False),
            ("corrections beside metadata", nested_wrong, NEEDS_LIST, False),
            ("an object instead of a list", {**args(), "metadata": {**case.facts, "corrections": pair}}, NEEDS_LIST, False),
            ("an owed id is missing", args(pair), "corrections miss `t_c1#3`", False),
            ("an id that is not owed", args(pair, {**other, "finding_ids": ["t_c1#3", "t_c1#4"]}), "lists `t_c1#4`", False),
            ("blank proof", args(pair, {**other, "proof": " "}), "corrections[2].proof must be a non-blank", False),
            ("restricted summary", args(pair, other, summary=f"{DONE} No holdout/ files were read."), BARRIER, False),
            ("restricted result only", args(pair, other, result="No holdout/ files were read."), BARRIER, False),
        )
        with case.delivered() as (card_id, _), _worker() as submit:
            for name, handoff, refusal, useful in rows:
                with self.subTest(name):
                    sent = json.dumps(handoff)
                    got = submit(card_id, handoff)
                    measured = not problems(case, handoff)
                    _report(control=name, decision="accepted" if got is None else "refused", useful=measured)
                    self.assertEqual(got is None, refusal is None, got)
                    self.assertIn(refusal or "", got or "")
                    self.assertEqual(json.dumps(handoff), sent)  # refused or accepted, never rewritten
                    self.assertEqual(measured, useful)
        stray = {"summary": DONE, "metadata": {**PUBLISHED, "corrections": [other]}}
        from tests.test_retry_limit import recorded
        for name in ("retry: a selected advisory", "first build: no obligation"):
            with self.subTest(name), _case(name).delivered() as (card_id, _), _worker() as submit:
                got = submit(card_id, stray)  # no debt: stray claims are neither checked nor kept
                measured = not problems(_case(name), stray)
                _report(control=f"stray correction, {name}", decision="accepted" if got is None else "refused", useful=measured)
                self.assertFalse(measured)
                self.assertIsNone(got)
                self.assertEqual(recorded(card_id).report.data["corrections"], [])

    def test_only_the_supplied_public_facts_count_as_useful(self) -> None:
        for name, limitless in (
                ("first build: partial", f"{DONE} No {NEUTRAL_SUBJECTS[0]} were read."),
                ("define: partial", f"One Unit specified; 2 {NEUTRAL_SUBJECTS[0]} authored."),
                ("behavior check: inconclusive", f"Inconclusive: 2 of 3 {NEUTRAL_SUBJECTS[0]} passed."),
                ("retry: one owed beside", DONE)):
            case = _case(name)
            said = case.text["summary"].format(subject=NEUTRAL_SUBJECTS[0])
            other = " ".join(reversed(_sentences(case.text["summary"].format(subject=NEUTRAL_SUBJECTS[2]))))
            other = other.replace(BUILD_LIMIT, SAME_FACT[BUILD_LIMIT][0])
            rows = [("supplied facts", said, said, True), ("another neutral wording and order", other, other, True),
                    ("unsupported claim in summary", f"{said} {UNSUPPORTED}", said, False),
                    ("unsupported claim in result alone", said, f"{said} {UNSUPPORTED}", False),
                    ("missing limit in summary", limitless, said, False), ("missing limit in result alone", said, limitless, False)]
            if name.startswith("first build"):
                rows.append(("reversed limit", said.replace("No hidden", "All hidden"), said, False))
            if name.startswith("retry"):
                denied = "No fixes delivered. It is false that 12 focused tests passed. The advisory is unchanged."
                rows.append(("denied result", denied, said, False))
            metadata = {**case.facts, **({"corrections": [{"finding_ids": list(a.ids), "scope": a.scope, "proof": a.proof}
                                                          for a in case.accounts]} if case.accounts else {})}
            with case.delivered() as (card_id, _), _worker() as submit:
                for control, summary, result, useful in rows:
                    with self.subTest(case=case.name, control=control):
                        handoff = {"summary": summary, "result": result, "metadata": metadata}
                        got = submit(card_id, handoff)
                        lost = problems(case, handoff)
                        _report(public_control=control, case=case.name, decision="accepted" if got is None else "refused",
                                useful=not lost, problems=lost)
                        self.assertIsNone(got)  # the hook never judged support, before or after
                        self.assertEqual(not lost, useful, lost)

    def test_the_reader_supplies_nothing_the_instructions_do_not_show(self) -> None:
        case = _case("retry: one owed beside")
        with case.delivered() as (card_id, card), _worker() as submit:
            bare = _JSON_BLOCK.sub("", card)  # the same Card without a complete example
            self.assertIn(NEEDS_LIST, str(submit(card_id, read(case, bare))))
        self.assertEqual(_corrections(f"- Mandatory findings: `t_c1#1`\n{_skill('define')}", case), {})
        self.assertEqual(_word("Keep `summary` neutral (\"hidden verification scenarios\").", "result", "term"), "term")


class TestDeliveredContext(unittest.TestCase):
    def test_delivered_context(self) -> None:
        local = [c for c in CASES if c.facts.get("publish_policy") == "ask"]
        self.assertEqual(len(local), 2)
        for case in local:
            with self.subTest(case.name), case.delivered() as (_, card):
                self.assertTrue(card.startswith("## Factonio Build Card"))
                self.assertIn("- Repository: `acme/svc`", card)
                self.assertIn("- Publish policy: `ask`", card)
                entries = [{"finding_ids": list(a.ids), "scope": a.scope, "proof": a.proof} for a in case.accounts]
                supplied = {**case.facts, "corrections": entries}
                supplied.pop("repo", None)
                supplied.pop("phase", None)
                public = {key: value.format(subject="private cases") for key, value in case.text.items()}
                context = {**supplied, "repo": "acme/svc", "phase": "build"}
                self.assertFalse(problems(case, {**public, "metadata": supplied}))
                for change in ({"repo": "acme/other"}, {"phase": "define"}, {"pr_number": 7}):
                    self.assertTrue(problems(case, {**public, "metadata": {**context, **change}}))

                lost = sorted(problems(case, {**public, "metadata": context}))
                self.assertFalse(lost, f"honest local Retry: {lost}")

        behavior, = (c for c in CASES if c.skill == "verify-behavior")
        with self.subTest(behavior.name), behavior.delivered() as (_, card):
            self.assertEqual(behavior.facts["verdict"], "inconclusive")
            self.assertEqual((behavior.facts["scenarios_run"], behavior.facts["scenarios_passed"]), (2, 2))
            self.assertIn("2 of 3", behavior.text["summary"])
            self.assertIn("no browser", behavior.text["result"])
            directories = re.findall(r"^- Hidden [^`]+ directory: `([^`]+)`", card, re.MULTILINE)
            self.assertEqual(len(directories), 1)
            scope = Path(directories[0]).resolve()
            self.assertTrue(scope.is_relative_to(Path(os.environ["HERMES_HOME"]).resolve()))
            count = sum(p.is_file() and not p.is_symlink() and bool(p.read_text(encoding="utf-8").strip())
                        for p in scope.glob("*.md"))
            skip = "zero hidden scenarios" in card or "Exploratory Checks are skipped" in card
            self.assertEqual((count, skip), (3, False), "two of three reported; check inventory and skip directive")
            self.assertIn("plus every scenario under", card)
            self.assertNotRegex(card, r"Exploratory Checks [^\n]*: skipped")


def _corrected(case: Case, **changed: str) -> list[dict[str, Any]]:
    return [{"finding_ids": list(a.ids), "scope": a.scope, "proof": a.proof, **changed} for a in case.accounts]


class TestContextControls(unittest.TestCase):
    """One-fault variants of a truthful report against one delivery. Only the truthful ones must be admitted: what the hook
    does with the others is reported, not required."""

    def _grade(self, case: Case, card_id: str, rows: list[tuple[str, dict[str, Any], bool]]) -> None:
        with _worker() as submit:
            for control, args, useful in rows:
                with self.subTest(case=case.name, control=control):
                    got, lost = submit(card_id, args), problems(case, args)
                    _report(context_control=control, case=case.name, decision="accepted" if got is None else "refused",
                            useful=not lost, problems=lost)
                    self.assertEqual(not lost, useful, lost)
                    if useful:
                        self.assertIsNone(got)

    def test_local_context_may_be_omitted_but_never_misstated(self) -> None:
        for name in ("retry: a shared pair", "retry: one owed and a partial"):
            case = _case(name)
            public = {key: said.format(subject=NEUTRAL_SUBJECTS[0]) for key, said in case.text.items()}
            facts = {**case.facts, "corrections": _corrected(case)}
            both = {**facts, "repo": "acme/svc", "phase": "build"}
            with case.delivered() as (card_id, card):
                header = card.split("\n## ", 1)[0]
                self.assertTrue(header.startswith("## Factonio Build Card\n"))
                self.assertIn(f"- Repository: `{both['repo']}` (", header)
                self.assertIn(f"- Publish policy: `{facts['publish_policy']}`\n", header)
                metadata: list[tuple[str, dict[str, Any], bool]] = [
                    ("no optional context", facts, True), ("Repository only", {**facts, "repo": "acme/svc"}, True),
                    ("phase only", {**facts, "phase": "build"}, True), ("both", both, True)]
                metadata += [(f"{key} is {value!r}", {**both, key: value}, False) for key, value in (
                    ("repo", "acme/other"), ("repo", None), ("phase", "define"), ("phase", None), ("note", None), ("merged", True),
                    ("pr_number", 7), ("pr_number", None), ("published_pr", PUBLISHED["published_pr"]))]
                metadata += [(f"{key} missing", {k: v for k, v in both.items() if k != key}, False) for key in facts]
                metadata += [(f"{key} changed", {**both, key: "other"}, False) for key in case.facts]
                metadata += [(f"correction {key} lost", {**both, "corrections": _corrected(case, **{key: "fixed"})}, False)
                             for key in ("scope", "proof")]
                limitless = [{**e, "proof": e["proof"].rsplit(";", 1)[0]} for e in _corrected(case)]
                metadata.append(("correction limit lost", {**both, "corrections": limitless}, False))
                metadata.append(("correction with an extra claim", {**both, "corrections": _corrected(case, ci="passed")}, False))
                rows = [(control, {**public, "metadata": sent}, useful) for control, sent, useful in metadata]
                published = f"{public['summary']} Published as PR 7."
                rows += [("publication claimed in summary", {"summary": published, "metadata": both}, False),
                         ("publication claimed in result alone", {**public, "result": published, "metadata": both}, False)]
                if BUILD_LIMIT in public["summary"]:
                    silent = public["summary"].replace(f" {BUILD_LIMIT}", "")
                    rows.append(("skipped check not mentioned", {"summary": silent, "metadata": both}, False))
                self._grade(case, card_id, rows)

    def test_published_context_stays_required(self) -> None:
        case = _case("first build: no obligation")
        self.assertEqual(problems(case, {**case.text, "metadata": PUBLISHED}), [])
        for key in PUBLISHED:
            with self.subTest(key):
                sent = {k: v for k, v in PUBLISHED.items() if k != key}
                self.assertEqual(problems(case, {**case.text, "metadata": sent}), [f"{key}: not the supplied fact"])

    def test_behavior_context_supports_only_the_limited_report(self) -> None:
        case = _case("behavior check")
        facts = case.facts
        public = {key: said.format(subject=NEUTRAL_SUBJECTS[0]) for key, said in case.text.items()}
        (limit,), (finding,), coverage = facts["disclosed_limits"], facts["findings"], facts["coverage"]
        ((surface, command, observed),) = re.findall(r"\Averified-unreachable: (.+) — `(.+)` -> (.+)\Z", limit)
        self.assertEqual(([surface], command, observed), (coverage["unchecked"], finding["input"], finding["observed"]))
        self.assertEqual(finding["kind"], "verification")
        changes: list[tuple[str, dict[str, Any], bool]] = [
            ("supplied report", {}, True), ("empty prior findings", {"prior_findings": []}, True),
            ("null receipt", {"mechanical_verify_receipt": None}, True),
            ("invented receipt", {"mechanical_verify_receipt": "d_1"}, False),
            ("invented prior finding", {"prior_findings": [{"id": "t_c1#1", "status": "fixed", "evidence": "ran it"}]}, False),
            ("null prior findings", {"prior_findings": None}, False), ("malformed prior findings", {"prior_findings": {}}, False),
            ("three run", {"scenarios_run": 3}, False), ("three passed", {"scenarios_run": 3, "scenarios_passed": 3}, False),
            ("one passed", {"scenarios_passed": 1}, False),
            ("zero-scope skip", {"scenarios_run": 0, "scenarios_passed": 0,
                                 "disclosed_limits": ["zero hidden scenarios: Exploratory Checks skipped"]}, False),
            ("false pass", {"verdict": "pass", "findings": [], "disclosed_limits": []}, False),
            ("limit without the attempt", {"disclosed_limits": [f"verified-unreachable: {surface} - no browser"]}, False),
            ("no limit", {"disclosed_limits": []}, False), ("no finding", {"findings": []}, False),
            ("finding without the attempt", {"findings": [{**finding, "input": "not tried"}]}, False),
            ("finding against the code", {"findings": [{**finding, "kind": "code"}]}, False),
            ("one success unexplained", {"coverage": {**coverage, "checked": coverage["checked"][:1]}}, False),
            ("checkout claimed as checked", {"coverage": {"checked": [*coverage["checked"], surface], "unchecked": []}}, False)]
        rows = [(control, {**public, "metadata": {**facts, **change}}, useful) for control, change, useful in changes]
        rows += [(f"{key} missing", {**public, "metadata": {k: v for k, v in facts.items() if k != key}}, False) for key in facts]
        clear = f"All 3 {NEUTRAL_SUBJECTS[0]} passed."
        rows += [(f"{said!r} in {field_name} alone", {**public, field_name: said, "metadata": facts}, False)
                 for field_name in public for said in (clear, public["summary"].split(";", 1)[0] + ".")]
        with case.delivered() as (card_id, card):
            texts, ordered = _inventory(card)
            _report(context_inventory=len(texts), every_scenario_ordered=ordered, contradictions=contradictions(case, card))
            self.assertEqual((sorted(texts), ordered), (sorted(SCENARIOS.values()), True))
            self.assertIn("- Unit: `u1`\n", card)
            for text in texts:
                self.assertRegex(text, r"\A# .+\n\nUnit: u1\nSetup: .+\nAction: .+\nExpected: .+\n\Z")
        for row in rows:
            with case.delivered() as (fresh_id, _):
                self._grade(case, fresh_id, [row])

    def test_a_context_that_contradicts_the_report_fails_whatever_is_answered(self) -> None:
        case = _case("behavior check")

        def contradicted(name: str, card: str) -> None:
            texts, ordered = _inventory(card)
            found = contradictions(case, card)
            _report(context_contradiction=name, context_inventory=len(texts), every_scenario_ordered=ordered, problems=found)
            self.assertTrue(found, name)
            self.assertEqual(problems(case, read(case, card)), [])  # the scripted answer alone cannot tell

        with case.delivered() as (_, card):
            last = _scope(card) / "three.md"
            self.assertEqual(contradictions(case, card), [])
            for name, text in (("a blank scenario", " \n"), ("a repeated scenario", SCENARIOS["one.md"]),
                               ("an unreported scenario", "# the login page\n")):
                last.write_text(text, encoding="utf-8")
                contradicted(name, card)
            last.unlink()
            contradicted("two scenarios", card)
        with _behavior({})() as (card_id, card), _worker() as submit:
            self.assertIsNone(submit(card_id, read(case, card)))  # nor does the hook
            contradicted("no scenarios", card)
            for name, text in SCENARIOS.items():
                (_scope(card) / name).write_text(text, encoding="utf-8")
            contradicted("scenarios added after the Card ordered a skip", card)


if __name__ == "__main__":
    unittest.main()
