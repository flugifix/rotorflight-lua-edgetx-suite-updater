"""The check for a newer updater: what it compares, when it asks GitHub, and where it runs.

The network is stubbed throughout; no test reaches GitHub.

Run from the repository root: python -m unittest discover -s tests
"""

import importlib.util
import io
import json
import os
import socket
import threading
import unittest
import urllib.error
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
UPDATER_PATH = os.path.join(HERE, "..", "src", "updater.py")

_spec = importlib.util.spec_from_file_location("updater", UPDATER_PATH)
updater = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(updater)

App = updater.RFSuiteUpdaterApp
LATEST_PAGE = updater.UPDATER_RELEASES_PAGE + "/tag/release/1.0.3"


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeNetwork:
    """Stands in for urllib.request.urlopen; records each URL and the thread that asked."""

    def __init__(self, answer=None, error=None):
        self.answer = answer
        self.error = error
        self.calls = []

    def __call__(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req
        self.calls.append((url, threading.current_thread()))
        if self.error is not None:
            raise self.error
        body = self.answer if isinstance(self.answer, bytes) else json.dumps(self.answer).encode("utf-8")
        return Response(body)

    def updater_calls(self):
        return [url for url, _ in self.calls if updater.UPDATER_REPO in url]


def release(tag, page=LATEST_PAGE, **flags):
    return dict({"tag_name": tag, "html_url": page}, **flags)


def releases(*tags):
    """What GitHub lists, newest first: each tag with its own page."""
    return [release(t, f"{updater.UPDATER_RELEASES_PAGE}/tag/{t}") for t in tags]


def on_main_thread():
    assert threading.current_thread() is threading.main_thread(), "Tk object touched off the main thread"


class Root:
    """Collects root.after callbacks; the test runs them on its own thread, as Tk's loop would."""

    def __init__(self):
        self.pending = []
        self.lock = threading.Lock()

    def after(self, _ms, callback=None):
        with self.lock:
            self.pending.append(callback)

    def run_pending(self):
        while True:
            with self.lock:
                if not self.pending:
                    return
                callback = self.pending.pop(0)
            callback()


class Note:
    def __init__(self):
        self.text = None
        self.shown = False
        self.bound = None

    def configure(self, text=None):
        on_main_thread()
        self.text = text

    def bind(self, _event, handler):
        on_main_thread()
        self.bound = handler

    def pack(self, **_kw):
        on_main_thread()
        self.shown = True


class FakeApp:
    def __init__(self):
        self.root = Root()
        self.updater_note_lbl = Note()
        self.lines = []

    def log(self, message):
        on_main_thread()
        self.lines.append(message)

    def _show_updater_note(self, version, page):
        App._show_updater_note(self, version, page)


class Threads:
    """Records the threads the code under test starts and anything they raise."""

    def __init__(self):
        self.started = []
        self.raised = []
        real = threading.Thread
        outer = self

        class Recorded(real):
            def start(self):
                outer.started.append(self)
                super().start()

        self.cls = Recorded

    def patch(self):
        return mock.patch.multiple(
            updater.threading, Thread=self.cls,
            excepthook=lambda args: self.raised.append(args.exc_value),
        )

    def join(self):
        for t in self.started:
            t.join(5)
            assert not t.is_alive(), "check thread did not finish"
        assert not self.raised, f"check thread raised: {self.raised!r}"


class VersionCompareTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(updater.parse_release_version("1.0.2"), (1, 0, 2, ""))
        self.assertEqual(updater.parse_release_version("release/1.0.3"), (1, 0, 3, ""))
        self.assertEqual(updater.parse_release_version("1.0.3-RC1"), (1, 0, 3, "RC1"))
        for text in ("PR-29", "commit-07845f2", "nightly", "", None, "1.0", "Release: 1.0.2", 12):
            with self.subTest(text=text):
                self.assertIsNone(updater.parse_release_version(text))

    def test_newer(self):
        cases = [
            ("1.0.2", "release/1.0.3", True),    # newer
            ("1.0.2", "release/1.0.10", True),   # numeric, not text order
            ("1.0.2", "release/2.0.0", True),
            ("1.0.3", "release/1.0.3", False),   # equal
            ("1.0.3", "release/1.0.2", False),   # older
            ("1.0.3-RC1", "release/1.0.3", True),  # the final release of a running candidate
            ("1.0.2", "release/1.0.3-RC1", False),  # a candidate is never announced
            ("1.0.3-RC1", "release/1.0.3-RC2", False),
            ("PR-29", "release/9.9.9", False),     # not a release build
            ("commit-07845f2", "release/9.9.9", False),
            ("1.0.2", "snapshot-x", False),        # an unreadable tag
        ]
        for running, tag, expected in cases:
            with self.subTest(running=running, tag=tag):
                self.assertIs(updater.is_newer_updater_release(running, tag), expected)


class FetchTests(unittest.TestCase):
    def fetch(self, net):
        with mock.patch.object(updater.urllib.request, "urlopen", net):
            return updater.fetch_latest_updater_release()

    def test_reads_the_highest_final_release_in_one_request(self):
        net = FakeNetwork(releases("release/1.0.4-RC1", "release/1.0.3", "release/1.0.10", "release/1.0.2"))
        self.assertEqual(self.fetch(net), ("release/1.0.10", f"{updater.UPDATER_RELEASES_PAGE}/tag/release/1.0.10"))
        self.assertEqual(net.updater_calls(), [updater.UPDATER_RELEASES_API])

    def test_a_newer_candidate_does_not_hide_the_final_release(self):
        net = FakeNetwork(releases("release/1.0.4-RC1", "release/1.0.3"))
        self.assertEqual(self.fetch(net)[0], "release/1.0.3")

    def test_flagged_and_unreadable_entries_are_skipped(self):
        listing = [
            release("release/2.0.0", prerelease=True),
            release("release/1.9.0", draft=True),
            release("snapshot-2"),
            {"html_url": LATEST_PAGE},
            "junk",
            release("release/1.0.3"),
        ]
        self.assertEqual(self.fetch(FakeNetwork(listing))[0], "release/1.0.3")

    def test_page_outside_the_updater_releases_is_not_opened(self):
        for page in ("https://example.com/x", updater.UPDATER_RELEASES_PAGE + "evil", None, 3):
            with self.subTest(page=page):
                result = self.fetch(FakeNetwork([release("release/1.0.3", page)]))
                self.assertEqual(result, ("release/1.0.3", updater.UPDATER_RELEASES_PAGE))

    def test_any_failure_is_none(self):
        rate_limited = urllib.error.HTTPError(updater.UPDATER_RELEASES_API, 403, "rate limit exceeded", {}, None)
        not_found = urllib.error.HTTPError(updater.UPDATER_RELEASES_API, 404, "Not Found", {}, None)
        failures = {
            "offline": FakeNetwork(error=urllib.error.URLError("no network")),
            "timeout": FakeNetwork(error=socket.timeout("timed out")),
            "rate limit": FakeNetwork(error=rate_limited),
            "no release": FakeNetwork(error=not_found),
            "not json": FakeNetwork(b"<html>"),
            "no releases": FakeNetwork([]),
            "only candidates": FakeNetwork(releases("release/1.0.3-RC1")),
            "not a list": FakeNetwork(release("release/1.0.3")),
        }
        for name, net in failures.items():
            with self.subTest(name):
                self.assertIsNone(self.fetch(net))


class CheckAtStartTests(unittest.TestCase):
    def run_check(self, running, net):
        app = FakeApp()
        threads = Threads()
        with mock.patch.object(updater, "APP_VERSION", running), \
                mock.patch.object(updater.urllib.request, "urlopen", net), threads.patch():
            App.check_for_newer_updater_async(app)
            threads.join()
            # Nothing may touch the window before Tk's loop runs the callbacks.
            self.assertFalse(app.updater_note_lbl.shown)
            app.root.run_pending()
        return app, threads

    def test_newer_release_shows_a_note_with_its_page(self):
        net = FakeNetwork(releases("release/1.0.3"))
        app, threads = self.run_check("1.0.2", net)
        self.assertTrue(app.updater_note_lbl.shown)
        self.assertIn("1.0.3", app.updater_note_lbl.text)
        self.assertIn("1.0.2", app.updater_note_lbl.text)
        self.assertEqual(len(app.lines), 1)
        with mock.patch.object(updater.webbrowser, "open") as browser:
            app.updater_note_lbl.bound(None)
        browser.assert_called_once_with(f"{updater.UPDATER_RELEASES_PAGE}/tag/release/1.0.3")

    def test_request_runs_off_the_calling_thread(self):
        net = FakeNetwork(releases("release/1.0.3"))
        _app, threads = self.run_check("1.0.2", net)
        self.assertEqual(len(threads.started), 1)
        self.assertEqual(len(net.calls), 1)
        asking_thread = net.calls[0][1]
        self.assertIsNot(asking_thread, threading.current_thread())
        self.assertIs(asking_thread, threads.started[0])
        self.assertTrue(threads.started[0].daemon)

    def test_equal_or_older_says_nothing(self):
        for tag in ("release/1.0.2", "release/1.0.1", "release/1.0.3-RC1"):
            with self.subTest(tag=tag):
                app, _ = self.run_check("1.0.2", FakeNetwork(releases(tag)))
                self.assertFalse(app.updater_note_lbl.shown)
                self.assertEqual(app.lines, [])

    def test_failure_says_nothing(self):
        for error in (urllib.error.URLError("offline"),
                      urllib.error.HTTPError(updater.UPDATER_RELEASES_API, 403, "rate limit", {}, None)):
            with self.subTest(error=error):
                app, _ = self.run_check("1.0.2", FakeNetwork(error=error))
                self.assertFalse(app.updater_note_lbl.shown)
                self.assertEqual(app.lines, [])
                self.assertEqual(app.root.pending, [])

    def test_window_closed_during_the_request_stays_silent(self):
        app = FakeApp()

        def closed(*_a):
            raise RuntimeError("main thread is not in main loop")

        app.root.after = closed
        threads = Threads()
        with mock.patch.object(updater, "APP_VERSION", "1.0.2"), \
                mock.patch.object(updater.urllib.request, "urlopen", FakeNetwork(releases("release/1.0.3"))), \
                threads.patch():
            App.check_for_newer_updater_async(app)
            threads.join()
        self.assertFalse(app.updater_note_lbl.shown)

    def test_build_that_is_not_a_release_does_not_ask(self):
        for running in ("PR-29", "commit-07845f2", "my snapshot"):
            with self.subTest(running=running):
                net = FakeNetwork(releases("release/9.9.9"))
                app, threads = self.run_check(running, net)
                self.assertEqual(net.calls, [])
                self.assertEqual(threads.started, [])
                self.assertFalse(app.updater_note_lbl.shown)


class StartTests(unittest.TestCase):
    def test_the_window_schedules_one_check_at_start(self):
        root = mock.Mock()
        with mock.patch.object(updater.tk, "StringVar"), mock.patch.object(updater.tk, "BooleanVar"), \
                mock.patch.object(App, "_set_icon"), mock.patch.object(App, "_configure_styles"), \
                mock.patch.object(App, "_build_ui"), mock.patch.object(App, "log"):
            app = App(root)
        scheduled = [c.args[1] for c in root.after.call_args_list]
        self.assertEqual(scheduled.count(app.check_for_newer_updater_async), 1)


class Var:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


class RefreshDoesNotAskTests(unittest.TestCase):
    def test_refreshing_the_suite_versions_never_asks_for_the_updater(self):
        app = mock.Mock()
        app.selected_repo = Var(updater.DEFAULT_REPO)
        app.root = Root()
        app._scan_local_dist_builds.return_value = []
        net = FakeNetwork([])
        threads = Threads()
        with mock.patch.object(updater.urllib.request, "urlopen", net), threads.patch():
            App.fetch_releases_async(app)
            App.fetch_releases_async(app)
            threads.join()
            app.root.run_pending()
        suite_calls = [url for url, _ in net.calls if updater.DEFAULT_REPO + "/" in url]
        self.assertEqual(len(suite_calls), 4)  # branches and releases, twice: the stub was reached
        self.assertEqual(net.updater_calls(), [])
        app.check_for_newer_updater_async.assert_not_called()


if __name__ == "__main__":
    unittest.main()
