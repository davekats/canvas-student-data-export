"""Offline tests: no Canvas account, browser or network needed.

Run from the project root:  python -m unittest discover -s tests
"""
import collections
import contextlib
import io
import os
import sys
import tempfile
import threading
import unittest
from subprocess import CalledProcessError
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import singlefile  # noqa: E402
from snapshot_pool import SnapshotPool, add_rate_limit_handling  # noqa: E402


class QuietTestCase(unittest.TestCase):
    def setUp(self):
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = temp.name


class SnapshotPoolTests(QuietTestCase):
    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def test_priority_retries_and_safe_saving(self):
        calls = collections.Counter()
        order = []
        started, release = threading.Event(), threading.Event()

        def capture(url, cookies, directory, name, extra, verbose):
            started.set()
            release.wait(5)
            calls[url] += 1
            order.append(url)
            with open(os.path.join(directory, name), "w") as f:
                throttled = url == "throttled" and calls[url] == 1
                f.write("429 Rate Limit Exceeded" if throttled else "ok")
            if url == "broken":
                raise RuntimeError("boom")

        pool = SnapshotPool("cookies", 1, capture=capture, backoff=0.05)
        pool.submit("first", self.path("a", "homepage.html"))
        self.assertTrue(started.wait(5))
        pool.submit("module", self.path("a", "modules", "m", "item.html"))
        pool.submit("submission", self.path("a", "assignments", "q", "submission.html"))
        pool.submit("throttled", self.path("a", "assignments", "q", "assignment.html"))
        pool.submit("broken", self.path("b", "grades.html"))
        pool.submit("other", self.path("a", "homepage.html"))  # same path, new page
        pool.submit("first", self.path("a", "homepage.html"))  # exact duplicate
        release.set()
        pool.wait()

        self.assertEqual(calls["first"], 1)
        self.assertEqual(calls["throttled"], 2)
        self.assertEqual(calls["broken"], 3)
        self.assertLess(order.index("submission"), order.index("module"))
        self.assertEqual(pool.saved, 5)
        self.assertEqual(len(pool.failures), 1)
        self.assertTrue(os.path.exists(self.path("a", "homepage_2.html")))
        self.assertFalse(os.path.exists(self.path("b", "grades.html")))
        leftovers = [f for _, _, files in os.walk(self.dir)
                     for f in files if f.startswith(".part")]
        self.assertEqual(leftovers, [])

    def test_existing_page_is_skipped(self):
        target = self.path("homepage.html")
        with open(target, "w") as f:
            f.write("saved earlier")
        pool = SnapshotPool("cookies", 1, capture=mock.Mock(side_effect=AssertionError))
        pool.submit("url", target)
        pool.wait()
        self.assertEqual((pool.skipped, pool.saved, pool.failures), (1, 0, []))

    def test_expired_cookies_stop_remaining_captures(self):
        def capture(*args):
            raise RuntimeError("Authentication failed, downloaded a login page.")

        pool = SnapshotPool("cookies", 2, capture=capture)
        for i in range(5):
            pool.submit(f"url{i}", self.path(f"{i}.html"))
        pool.wait()
        self.assertTrue(pool.auth_failed.is_set())
        self.assertEqual(len(pool.failures), 5)


class Response:
    def __init__(self, status, remaining="700"):
        self.status_code = status
        self.text = "" if status == 200 else "Rate Limit Exceeded"
        self.headers = {"X-Rate-Limit-Remaining": remaining}


class RateLimitTests(QuietTestCase):
    def request(self, *responses):
        queue = list(responses)
        session = mock.Mock()
        session.request = lambda *args: queue.pop(0)
        slept = []
        add_rate_limit_handling(session, sleep=slept.append)
        return session.request("GET"), slept

    def test_throttled_requests_are_retried(self):
        response, slept = self.request(Response(429), Response(403), Response(200))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(slept), 2)

    def test_low_quota_pauses(self):
        _, slept = self.request(Response(200, "50"))
        self.assertEqual(slept, [5.0])

    def test_healthy_quota_adds_no_delay(self):
        _, slept = self.request(Response(200))
        self.assertEqual(slept, [])


class RunSingleFileTests(QuietTestCase):
    """Uses small Python subprocesses as stand-ins for SingleFile."""

    def setUp(self):
        super().setUp()
        grace = mock.patch.object(singlefile, "SAVED_GRACE", 1.0)
        grace.start()
        self.addCleanup(grace.stop)
        self.output = os.path.join(self.dir, "page.html")

    def run_fake(self, code, timeout=15):
        command = [sys.executable, "-c", f"import sys, time\nout = sys.argv[1]\n{code}", self.output]
        return singlefile._run_singlefile(command, False, self.output, timeout)

    def test_saved_then_hung_counts_as_success(self):
        result = self.run_fake("open(out, 'w').write('page'); time.sleep(60)")
        self.assertEqual(result.returncode, 0)

    def test_normal_exit(self):
        self.assertEqual(self.run_fake("open(out, 'w').write('page')").returncode, 0)

    def test_nothing_saved_times_out(self):
        with self.assertRaisesRegex(Exception, "timed out"):
            self.run_fake("time.sleep(60)", timeout=2)

    def test_crash_is_reported(self):
        with self.assertRaises(CalledProcessError):
            self.run_fake("raise SystemExit(3)")

    def test_old_file_does_not_count_as_saved(self):
        with open(self.output, "w") as f:
            f.write("old")
        with self.assertRaisesRegex(Exception, "timed out"):
            self.run_fake("time.sleep(60)", timeout=3)

    def test_file_still_being_written_is_not_cut_off(self):
        self.run_fake("f = open(out, 'w')\n"
                      "for _ in range(8):\n"
                      "    f.write('x'); f.flush(); time.sleep(0.4)")
        with open(self.output) as f:
            self.assertEqual(f.read(), "x" * 8)


if __name__ == "__main__":
    unittest.main()
