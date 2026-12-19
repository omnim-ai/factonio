"""Run the contention test through unittest, yielding at the end of the correction call."""

import os
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

TARGET = ("tests.test_workstream_modes.TestInterventionProducer."
          "test_a_resume_waits_for_a_correction_already_inside_its_trail_append")


class TestResumeEnvironment(unittest.TestCase):
    def test_trail_read_can_run_as_the_request_returns(self):
        from hermes_cli import kanban_db_connect as board

        owner = threading.current_thread()
        connect, write = board.connect_closing, board.write_txn
        clear, join, home = os.environ.clear, threading.Thread.join, Path.home
        locked, proceed, observed = threading.Event(), threading.Event(), threading.Event()
        reader = None

        def connecting(*args, **kwargs):
            nonlocal reader
            if threading.current_thread() is not owner:  # before the contention probe releases the correction
                reader = threading.current_thread()
            return connect(*args, **kwargs)

        @contextmanager
        def transaction(conn, **kwargs):
            with write(conn, **kwargs) as result:
                if threading.current_thread() is not reader or observed.is_set():
                    yield result
                    return
                locked.set()
                self.assertTrue(proceed.wait(15))
                try:
                    yield result  # real at-lock read, real stores
                finally:
                    observed.set()

        def restore():
            if reader is None or observed.is_set():
                return clear()
            self.assertTrue(locked.wait(15))
            clear()  # yield in the actual clear/update gap, only if teardown precedes join
            proceed.set()
            observed.wait(15)

        def joining(thread, *args, **kwargs):
            if thread is reader:
                proceed.set()  # a stable binding lets the reader finish before teardown
            return join(thread, *args, **kwargs)

        # When both home variables vanish, keep even the OS fallback away from the real user.
        with TemporaryDirectory() as empty, \
                mock.patch.object(Path, "home", lambda: home() if "HOME" in os.environ else Path(empty)), \
                mock.patch.object(board, "connect_closing", connecting), \
                mock.patch.object(board, "write_txn", transaction), \
                mock.patch.object(threading.Thread, "join", joining), \
                mock.patch.object(os.environ, "clear", restore):
            result = unittest.TestResult()
            unittest.defaultTestLoader.loadTestsFromName(TARGET).run(result)
        self.assertEqual(result.testsRun, 1)
        self.assertTrue(result.wasSuccessful(), "\n".join(msg for _, msg in result.errors + result.failures))
        self.assertTrue(observed.is_set())


if __name__ == "__main__":
    unittest.main()
