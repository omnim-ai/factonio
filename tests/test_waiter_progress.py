"""Exercise the withdrawal test via unittest, observing real OS stop and lock events."""

import fcntl
import os
import signal
import stat
import unittest
from unittest import mock


class TestWaiterProgress(unittest.TestCase):
    def test_confirmed_stop_allows_an_immediate_queue_lock(self) -> None:
        target = 'tests.test_resource_queue.TestHostSlots.test_withdrawal_of_a_killed_waiter_and_holder_unblocks_the_queue'
        kill, waitpid, flock = os.kill, os.waitpid, fcntl.flock
        pending: set[int] = set()
        stopped: set[int] = set()
        progressed: set[int] = set()

        def send(pid: int, sig: int) -> None:
            kill(pid, sig)
            if sig == signal.SIGSTOP:
                pending.add(pid)
            elif sig in (signal.SIGKILL, signal.SIGCONT):
                pending.discard(pid)
                stopped.discard(pid)

        def observe(pid: int, flags: int) -> tuple[int, int]:
            child, status = waitpid(pid, flags)
            if child and os.WIFSTOPPED(status) and os.WSTOPSIG(status) == signal.SIGSTOP:
                pending.discard(child)
                stopped.add(child)
            return child, status

        def check_lock(fd: int, operation: int) -> None:
            if operation == fcntl.LOCK_EX and stat.S_ISDIR(os.fstat(fd).st_mode):
                # Never actually block on a suspended lock owner, even on a broken checkout.
                self.assertFalse(pending, 'parent tried the queue lock before confirming the waiter stopped')
                if stopped:
                    flock(fd, operation | fcntl.LOCK_NB)
                    progressed.update(stopped)
                    return
            flock(fd, operation)

        with mock.patch.object(os, 'kill', send), mock.patch.object(os, 'waitpid', observe), \
                mock.patch.object(fcntl, 'flock', check_lock):
            result = unittest.TestResult()
            unittest.defaultTestLoader.loadTestsFromName(target).run(result)
        self.assertTrue(result.wasSuccessful(), '\n'.join(msg for _, msg in result.errors + result.failures))
        self.assertEqual(len(progressed), 1, 'no queue progress with a confirmed stopped waiter')
