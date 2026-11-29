"""Parallel, prioritized, throttle-aware HTML snapshot capture."""
import itertools
import os
import queue
import random
import threading
import time

from singlefile import download_page

THROTTLE_TEXT = "Rate Limit Exceeded"
MAX_ATTEMPTS = 3
# Canvas error pages are far smaller than a real snapshot. The size limit stops
# course content that merely mentions rate limits from counting as throttling.
ERROR_PAGE_MAX_BYTES = 500_000

# Unused-style removal is very CPU heavy on Canvas pages (about 5x slower in
# testing). Turning it off makes files much larger.
FAST_ARGS = ("--remove-unused-styles=false",)


def page_priority(path):
    """Lower numbers are captured first."""
    name = os.path.basename(path)
    parts = path.split(os.sep)
    if name in ("homepage.html", "grades.html", "course_list.html"):
        return 0
    if name == "submission.html":
        return 1
    if "modules" in parts:
        return 4
    if "attempts" in parts or "announcements" in parts or "discussions" in parts:
        return 3
    return 2


def _is_throttle_page(path):
    if os.path.getsize(path) > ERROR_PAGE_MAX_BYTES:
        return False
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return THROTTLE_TEXT in f.read()


class SnapshotPool:
    def __init__(self, cookies_path, workers, verbose=False, capture=download_page, backoff=20.0):
        self.cookies_path = cookies_path
        self.max_workers = workers
        self.limit = workers  # current allowed concurrency, lowered on trouble
        self.verbose = verbose
        self.capture = capture
        self.backoff = backoff

        self.saved = 0
        self.skipped = 0
        self.queued = 0
        self.failures = []  # (url, path, reason)
        self.auth_failed = threading.Event()

        self._jobs = queue.PriorityQueue()
        self._seq = itertools.count()
        self._claimed = {}  # path -> url
        self._cond = threading.Condition()
        self._active = 0
        self._pause_until = 0.0
        self._bad_streak = 0
        self._good_streak = 0
        self._started = time.monotonic()
        for _ in range(workers):
            threading.Thread(target=self._work, daemon=True).start()

    def submit(self, url, path, extra_args=(), postprocess=None):
        path = os.path.normpath(path)
        with self._cond:
            # Two different pages can map to one path (e.g. courses sharing a code).
            stem, ext = os.path.splitext(path)
            number = 2
            while path in self._claimed:
                if self._claimed[path] == url:
                    return
                path = f"{stem}_{number}{ext}"
                number += 1
            self._claimed[path] = url
            if os.path.exists(path):
                self.skipped += 1
                return
            self.queued += 1
        job = (url, path, tuple(extra_args), postprocess, 1)
        self._jobs.put((page_priority(path), next(self._seq), job))

    def wait(self, report_every=60):
        last = time.monotonic()
        while self._jobs.unfinished_tasks:
            time.sleep(0.5)
            if time.monotonic() - last >= report_every:
                last = time.monotonic()
                self.report()
        self.report()

    def report(self):
        minutes = max(time.monotonic() - self._started, 1) / 60
        left = self.queued - self.saved - len(self.failures)
        print(f"== {time.strftime('%H:%M:%S')} saved {self.saved} | waiting {left} | "
              f"failed {len(self.failures)} | already had {self.skipped} | "
              f"{self.saved / minutes:.1f}/min | {self.limit} workers ==", flush=True)

    def _work(self):
        while True:
            priority, _, job = self._jobs.get()
            try:
                with self._cond:
                    while self._active >= self.limit or time.monotonic() < self._pause_until:
                        self._cond.wait(0.5)
                    self._active += 1
                try:
                    self._run(priority, job)
                finally:
                    with self._cond:
                        self._active -= 1
                        self._cond.notify_all()
            finally:
                self._jobs.task_done()

    def _run(self, priority, job):
        url, path, extra_args, postprocess, attempt = job
        if self.auth_failed.is_set():
            self._fail(url, path, "not attempted: cookies expired")
            return

        directory = os.path.dirname(path) or "."
        # Capture to a temporary name so an interrupted or bad capture is never
        # mistaken for a finished page on the next run.
        part_name = f".part-{os.getpid()}-{next(self._seq)}.html"
        part_path = os.path.join(directory, part_name)
        try:
            os.makedirs(directory, exist_ok=True)
            self.capture(url, self.cookies_path, directory, part_name,
                         FAST_ARGS + extra_args, self.verbose)
            if _is_throttle_page(part_path):
                raise RuntimeError(THROTTLE_TEXT)
            os.replace(part_path, path)
        except Exception as e:
            if os.path.exists(part_path):
                os.remove(part_path)
            reason = str(e)
            if "Authentication failed" in reason:
                self.auth_failed.set()
                print("!! COOKIES EXPIRED. Export fresh cookies and run the same command again.", flush=True)
                self._fail(url, path, reason)
                return
            self._slow_down(THROTTLE_TEXT in reason)
            if attempt < MAX_ATTEMPTS:
                # Requeued at the same priority, before this task is marked done.
                retry = (url, path, extra_args, postprocess, attempt + 1)
                self._jobs.put((priority, next(self._seq), retry))
            else:
                self._fail(url, path, reason)
            return

        if postprocess:
            try:
                postprocess(path)
            except Exception as e:
                print(f"  Warning: saved but could not post-process {path}: {e}", flush=True)
        with self._cond:
            self.saved += 1
            self._bad_streak = 0
            self._good_streak += 1
            if self._good_streak >= 25 and self.limit < self.max_workers:
                self.limit += 1
                self._good_streak = 0
        print(f"  saved {path}", flush=True)

    def _slow_down(self, throttled):
        with self._cond:
            self._good_streak = 0
            self._bad_streak += 1
            # Throttling is acted on at once; other errors only if they repeat.
            if not throttled and self._bad_streak < 3:
                return
            now = time.monotonic()
            if now < self._pause_until:
                return  # already backing off for this burst
            self.limit = max(1, self.limit // 2)
            self._bad_streak = 0
            self._pause_until = now + self.backoff * (1 + random.random() / 2)
            why = "Canvas throttling" if throttled else "repeated failures"
            print(f"!! Slowing down ({why}): {self.limit} workers after a short pause", flush=True)

    def _fail(self, url, path, reason):
        with self._cond:
            self.failures.append((url, path, reason))
        print(f"  FAILED {url}: {reason.splitlines()[0] if reason else 'unknown'}", flush=True)


def add_rate_limit_handling(session, low_water=150.0, sleep=time.sleep):
    """Make API requests on this requests.Session respect Canvas rate limits.

    Retries throttled responses with backoff, and pauses briefly when
    X-Rate-Limit-Remaining runs low. Otherwise adds no delay.
    """
    original = session.request

    def request(*args, **kwargs):
        for attempt in range(6):
            response = original(*args, **kwargs)
            throttled = response.status_code == 429 or (
                response.status_code == 403 and THROTTLE_TEXT in response.text)
            if throttled and attempt < 5:
                delay = 2 ** attempt + random.random()
                print(f"!! API throttled, retrying in {delay:.0f}s", flush=True)
                sleep(delay)
                continue
            try:
                remaining = float(response.headers.get("X-Rate-Limit-Remaining", ""))
            except ValueError:
                remaining = None
            if remaining is not None and remaining < low_water:
                print(f"!! API quota low ({remaining:.0f}), pausing", flush=True)
                sleep(min((low_water - remaining) / 20, 10))
            return response

    session.request = request
