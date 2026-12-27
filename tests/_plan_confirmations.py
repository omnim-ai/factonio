"""Overlapping Plan confirmations through the mounted route, with one safe account of what each one read and got.

Each request carries its number into the server's own execution context, so what a stage saw is never attributed by
completion order. The account holds only fixed labels, public ids, statuses, flags, counts and allowlisted error names:
never a message, input, path, document or traceback. A missing answer or a failed read is named, never counted as zero.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import threading
from contextvars import ContextVar
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from factonio import orchestrator, trail
from factonio.orchestrator import desktop_gates, plan_choice, plan_review, plan_revision
from factonio.trail import store
from factonio.verification.plan_review import Producer, plan_state

BOUND_S = 20.0  # for one step of a schedule; a wait that ends here is reported as missing
HEADER = b"x-plan-attempt"
STAGES = ("target", "validation", "append", "delivery")
OBSERVED, ROWS_READ = "first complete observation", "first Trail query inside its guard"
MISSING, NOT_REACHED = "missing", "not_reached"
_ERRORS = ("StoreChangedError", "PlanNotFound", "PlanUnavailable", "PlanRefused", "TrailUnavailable", "BoardUnavailable",
           "StateUnknown", "OperationalError", "DatabaseError", "PermissionError", "TimeoutError", "OSError", "ValueError")
_CODES = ("forbidden", "not_found", "conflict", "invalid_request", "store_unavailable")
_CURRENT: ContextVar[Optional["Attempt"]] = ContextVar("plan_attempt", default=None)


def error_name(exc: BaseException) -> str:
    return next((c.__name__ for c in type(exc).__mro__ if c.__name__ in _ERRORS), "other_error")


def _id(value: Any, prefix: str) -> Optional[str]:
    if value is None:
        return None
    return value if isinstance(value, str) and re.fullmatch(prefix + r"_[0-9a-f]{8,12}", value) else "unsafe_id"


def _one_of(value: Any, allowed: tuple[Any, ...]) -> Any:
    return value if value is None or value in allowed else "unexpected"


class Attempt:
    def __init__(self, number: int) -> None:
        self.number = number
        self.answer: Any = MISSING
        self.stage = "target"
        self.stages: dict[str, dict[str, Any]] = {}
        self.pair: Optional[list[Any]] = None  # the observations of the plan read in progress
        self.wants = self.paused = self.done = False
        self.overdue = False  # it went on before its release
        self.held = 0  # locks

    def at(self, stage: str) -> dict[str, Any]:
        return self.stages.setdefault(stage, {"result": "entered", "routing": NOT_REACHED, "plans": []})

    def answered(self, name: str) -> Any:
        return self.answer.get(name) if isinstance(self.answer, dict) else None

    @property
    def status(self) -> int:
        return int(self.answered("status") or 0)

    def report(self) -> dict[str, Any]:
        return {"attempt": self.number, "answer": self.answer, "overdue": self.overdue,
                **{s: self.stages.get(s, NOT_REACHED) for s in STAGES}}


class Confirmations:
    """Requests with the one body ``sent``. `hold` stops some of them once at a named point until `release`.
    A step of the schedule that runs out of time fails the test in its own thread, whatever the requests answer."""

    def __init__(self, api: Any, fx: Any, sent: dict[str, Any], path: str, count: int = 4) -> None:
        self.fx, self.sent, self.path = fx, sent, path
        self.attempts = [Attempt(n) for n in range(count)]
        self.overlap: dict[str, list[int]] = {}
        self._threads: list[threading.Thread] = []
        self._moved, self._go = threading.Condition(), threading.Event()
        self._held: tuple[tuple[int, ...], str] = ((), "")
        app = api.client.app

        async def correlated(scope: Any, receive: Any, send: Any) -> None:
            found = dict(scope.get("headers") or ()).get(HEADER)
            _CURRENT.set(None if found is None else self.attempts[int(found)])
            await app(scope, receive, send)
        self.client = type(api.client)(correlated)

    # --- what the server did ---------------------------------------------------------------------------------------

    def _changed(self, attempt: Attempt, name: str, value: Any) -> None:
        with self._moved:
            setattr(attempt, name, value)
            self._moved.notify_all()

    def _pause(self, point: str) -> None:
        attempt = _CURRENT.get()
        if attempt is None or attempt.paused or attempt.overdue or self._go.is_set() or self._held[1] != point \
                or attempt.number not in self._held[0]:
            return
        self._changed(attempt, "paused", True)
        attempt.overdue = not self._go.wait(BOUND_S)
        self._changed(attempt, "paused", False)

    def _seen(self, plan: Any) -> dict[str, Any]:
        result, sent = plan.result, self.sent
        producer = (result.card_id, result.run_id) if isinstance(result, Producer) else None
        return {"state": plan_state(plan), "choices": len(plan.checkpoint.choices),
                "same_version": plan.version == sent["version"], "same_period": plan.checkpoint.period == sent["period"],
                "same_producer": producer == (sent["producer_card_id"], sent["run_id"])}

    def _observe(self, real: Callable[..., Any]) -> Callable[..., Any]:
        def observe(*args: Any, **kwargs: Any) -> Any:
            plan, attempt = real(*args, **kwargs), _CURRENT.get()
            if attempt is not None and attempt.pair is not None:
                attempt.pair.append(self._seen(plan))
                self._pause(OBSERVED)
            return plan
        return observe

    def _read(self, real: Callable[..., Any]) -> Callable[..., Any]:
        """A Trail read outside a plan read only routes the request."""
        def read(*args: Any, **kwargs: Any) -> Any:
            attempt = _CURRENT.get()
            if attempt is None or attempt.pair is not None:
                return real(*args, **kwargs)
            found = attempt.at(attempt.stage)
            try:
                rows = real(*args, **kwargs)
            except BaseException as exc:
                found["routing"] = error_name(exc)
                raise
            found["routing"] = "read"
            return rows
        return read

    def _plan(self, real: Callable[..., Any]) -> Callable[..., Any]:
        def plan(*args: Any, **kwargs: Any) -> Any:
            attempt = _CURRENT.get()
            if attempt is None:
                return real(*args, **kwargs)
            pair: list[Any] = []
            attempt.pair, outcome = pair, "stable"
            try:
                return real(*args, **kwargs)
            except BaseException as exc:
                outcome = "changed_while_read"
                if len(pair) < 2:
                    outcome = "read_failed"
                    pair.append({"error": error_name(exc.__context__ or exc)})
                raise
            finally:
                attempt.pair = None
                first, second = (*pair, MISSING, MISSING)[:2]
                attempt.at(attempt.stage)["plans"].append({"first": first, "second": second, "outcome": outcome})
        return plan

    def _staged(self, stage: str, label: Callable[[Any], str]) -> Callable[..., Any]:
        def wrap(real: Callable[..., Any]) -> Callable[..., Any]:
            def staged(*args: Any, **kwargs: Any) -> Any:
                attempt = _CURRENT.get()
                if attempt is None:
                    return real(*args, **kwargs)
                before, attempt.stage = attempt.stage, stage
                found = attempt.at(stage)
                try:
                    result = real(*args, **kwargs)
                except BaseException as exc:
                    found["result"] = error_name(exc)
                    raise
                finally:
                    attempt.stage = before
                found["result"] = label(result)
                return result
            return staged
        return wrap

    def _locked(self, real: Callable[..., Any]) -> Callable[..., Any]:
        @contextlib.contextmanager
        def locked(*args: Any, **kwargs: Any) -> Iterator[None]:
            attempt = _CURRENT.get() or Attempt(-1)
            self._changed(attempt, "wants", True)
            with real(*args, **kwargs):
                attempt.held += 1
                self._changed(attempt, "wants", False)
                try:
                    yield
                finally:
                    attempt.held -= 1
        return locked

    def _rows_on_conn(self, real: Callable[..., Any]) -> Callable[..., Any]:
        def rows_on_conn(conn: sqlite3.Connection, *args: Any) -> Any:
            rows = real(conn, *args)
            if not conn.in_transaction:
                self._pause(ROWS_READ)
            return rows
        return rows_on_conn

    def __enter__(self) -> "Confirmations":
        wraps: list[tuple[Any, str, Callable[..., Any]]] = [
            (orchestrator, "current_plan", self._plan), (plan_review, "observe_plan", self._observe),
            (plan_review, "read_workstream_rows", self._read), (store, "workstream_rows_on_conn", self._rows_on_conn),
            (desktop_gates, "commit_choice", self._staged("validation", lambda r: "replayed" if r[1] else "recorded")),
            (plan_choice, "log_decision_once", self._staged("append", lambda r: str(_one_of(r[1], ("written", "existing"))))),
            (desktop_gates, "deliver_recorded", self._staged("delivery", lambda r: "pending" if r[0] is None else "delivered")),
            *((module, name, self._locked) for module in (plan_review, plan_choice, plan_revision)
              for name in ("kanban_spawn_lock", "plan_approval_lock") if hasattr(module, name))]
        with contextlib.ExitStack() as stack:
            for owner, name, wrap in wraps:
                stack.enter_context(mock.patch.object(owner, name, wrap(getattr(owner, name))))
            self._patches = stack.pop_all()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._go.set()
        self.join()
        self._patches.close()
        if any(attempt.overdue for attempt in self.attempts):
            raise AssertionError(f"a stopped request went on before its release: {json.dumps(self.report(), sort_keys=True)}")

    # --- the schedule ---------------------------------------------------------------------------------------------

    def _post(self, attempt: Attempt) -> None:
        answer: dict[str, Any] = {}
        try:
            res = self.client.post(self.path, json=self.sent, headers={HEADER.decode(): str(attempt.number)})
            answer = {"status": res.status_code, "body": "unparsed"}
            body = res.json()
            detail = body.get("detail") or {}
            answer = {
                "status": res.status_code, "replayed": _one_of(body.get("replayed"), (True, False)),
                "decision_id": _id(body.get("decision_id"), "d"), "error": _one_of(detail.get("code"), _CODES),
                "delivery": _one_of(body.get("delivery"), ("delivered", "pending")),
                "revision_card_id": _id(body.get("revision_card_id"), "t")}
        except Exception as exc:
            answer["exception"] = error_name(exc)
        attempt.answer = answer
        self._changed(attempt, "done", True)

    def hold(self, *numbers: int, at: str) -> None:
        self._held = (numbers, at)

    def start(self, *numbers: int) -> None:
        for number in numbers:
            thread = threading.Thread(target=self._post, args=(self.attempts[number],), daemon=True)
            self._threads.append(thread)
            thread.start()

    def _standing(self, attempt: Attempt) -> str:
        """Where it stands while nothing moves; ``moving`` when it may still go on by itself."""
        if attempt.done:
            return "done"
        if attempt.paused:
            return "stopped"
        return "waiting" if attempt.wants and any(a.paused and a.held for a in self.attempts) else "moving"

    def settle(self, *numbers: int) -> None:
        """Until each of these is done, stopped, or waits for a lock while a stopped one holds one."""
        with self._moved:
            if self._moved.wait_for(lambda: all(self._standing(self.attempts[n]) != "moving" for n in numbers), BOUND_S):
                return
            self.release()
        self.join()
        raise AssertionError(f"the requests did not settle: {json.dumps(self.report(), sort_keys=True)}")

    def release(self) -> None:
        """Let the stopped ones go on, after noting who overlapped them."""
        with self._moved:
            for attempt in self.attempts:
                self.overlap.setdefault(self._standing(attempt), []).append(attempt.number)
        self._go.set()

    def join(self) -> None:
        for thread in self._threads:
            thread.join(BOUND_S)

    def run(self) -> "Confirmations":
        """All of them at once, unscripted."""
        self.start(*range(len(self.attempts)))
        self.join()
        return self

    # --- the account ----------------------------------------------------------------------------------------------

    def _stored(self) -> dict[str, Any]:
        """Every stored plan choice, read once apart from Factonio's own readers, with its multiplicity."""
        try:
            uri = f"{trail.trail_db_path().as_uri()}?mode=ro"
            with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
                rows = conn.execute("SELECT id, evidence_json FROM decisions WHERE decision = 'plan_decision' "
                                    "ORDER BY rowid").fetchall()
            pins = [tuple(json.loads(raw).get(name) for name in ("choice", "version", "period")) for _, raw in rows]
        except (sqlite3.Error, OSError, ValueError) as exc:
            return {"readable": False, "error": error_name(exc)}
        wanted = tuple(self.sent[name] for name in ("choice", "version", "period"))
        return {"readable": True, "count": len(rows), "matching": pins.count(wanted), "ids": [_id(r[0], "d") for r in rows]}

    def _revisions(self) -> dict[str, Any]:
        try:
            cards = [_id(card, "t") for card, _ in self.fx.revisions()]
        except (sqlite3.Error, OSError) as exc:
            return {"readable": False, "error": error_name(exc)}
        return {"readable": True, "count": len(cards), "ids": cards}

    def report(self) -> dict[str, Any]:
        return {"attempts": [a.report() for a in self.attempts], "overlap": self.overlap, "stored": self._stored(),
                "revisions": self._revisions()}

    def assert_one_decision(self, case: Any) -> dict[str, Any]:
        """One 201 and exact replays of it, one stored row and, for a request, one revision Card. The whole account is
        assembled first and carried by every failure."""
        report = self.report()
        said = json.dumps(report, sort_keys=True)
        stored, revisions = report["stored"], report["revisions"]
        requested = self.sent["choice"] == "request-changes"
        case.assertEqual(sorted(a.status for a in self.attempts), [*[200] * (len(self.attempts) - 1), 201], said)
        case.assertTrue(stored["readable"] and revisions["readable"], said)
        case.assertEqual((stored["count"], stored["matching"]), (1, 1), said)
        case.assertEqual({a.answered("decision_id") for a in self.attempts}, {*stored["ids"]}, said)
        case.assertEqual([a.answered("replayed") for a in self.attempts], [a.status == 200 for a in self.attempts], said)
        case.assertEqual(revisions["count"], int(requested), said)
        case.assertEqual({(a.answered("delivery"), a.answered("revision_card_id")) for a in self.attempts},
                         {("delivered", revisions["ids"][0]) if requested else (None, None)}, said)
        return report

    def assert_nothing_recorded(self, case: Any, statuses: set[int]) -> dict[str, Any]:
        report = self.report()
        said = json.dumps(report, sort_keys=True)
        case.assertLessEqual({a.status for a in self.attempts}, statuses, said)
        case.assertEqual({a.answered("decision_id") for a in self.attempts}, {None}, said)
        case.assertEqual((report["stored"].get("count"), report["revisions"].get("count")), (0, 0), said)
        return report
