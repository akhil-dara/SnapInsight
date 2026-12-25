"""What an examiner sees of a bulk download in the desktop window (the steps are in window_download_drill.py)."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
from snapinsight import ingest  # noqa: E402
from test_demo_case import _load_demo  # noqa: E402

try:
    import PySide6.QtWebEngineCore  # noqa: F401
    HAVE_QT = True
except ImportError:               # the desktop app is optional
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class DownloadWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        app = _load_demo().build_demo_tree(os.path.join(cls.tmp, "demo"))
        cls.case = os.path.dirname(ingest.run(app, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None))
        settings = os.path.join(cls.tmp, "settings")
        os.makedirs(settings)
        r = subprocess.run([sys.executable, "-W", "ignore", os.path.join(HERE, "window_download_drill.py"), cls.case, settings],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=150,
                           env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        lines = [x for x in r.stdout.splitlines() if x.startswith("{")]
        if r.returncode or not lines:
            raise AssertionError(f"the drill ended with {r.returncode}: {(lines or [r.stdout[-600:]])[-1][:1500]}\n{r.stderr[-800:]}")
        cls.seen = json.loads(lines[-1])
        c = sqlite3.connect(os.path.join(cls.case, "case.snapinsight.db"))
        cls.log = [(a, json.loads(d)) for a, d in c.execute("select action, detail from custody where action like 'remote-%' order by seq")]
        cls.total = c.execute("select count(distinct media_id) from message_media where media_id is not null and key_b64 is not null").fetchone()[0]
        c.close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_a_lost_connection_is_named_while_the_run_waits(self):
        self.assertIn("timed out", self.seen["while waiting"])
        self.assertIn("Stop", self.seen["while waiting"])

    def test_the_ending_stays_on_the_screen_with_what_is_left(self):
        for step in ("ended", "ended, a while later", "on another page"):
            self.assertIn("no connection", self.seen[step], step)
            self.assertIn("Continue", self.seen[step], step)
            self.assertRegex(self.seen[step], r"\d+ left", step)

    def test_the_rest_can_be_continued_from_the_same_place(self):
        self.assertIn("Download finished", self.seen["continued"])
        self.assertNotIn("Continue", self.seen["continued"])

    def test_the_recovery_page_lists_every_file_and_the_last_run(self):
        self.assertIn(str(self.total), self.seen["listed"])
        self.assertIn("finished", self.seen["last run line"].lower())

    def test_a_closed_message_does_not_come_back(self):
        self.assertEqual(self.seen["after closing the card"], "")

    def test_the_status_bar_tells_the_truth_about_the_network(self):
        self.assertIn("off", self.seen["network label before"].lower())
        self.assertNotIn("off", self.seen["network label during"].lower())

    def test_the_window_does_not_close_over_a_running_download(self):
        self.assertTrue(self.seen["close refused"])
        self.assertEqual((self.seen["close asked"], self.seen["running after close"]), (2, False))
        self.assertEqual((self.log[-1][0], self.log[-1][1]["outcome"]), ("remote-media-fetch", "stopped"))

    def test_closing_the_case_returns_to_the_start_page(self):
        self.assertTrue(self.seen["start page after closing the case"])

    def test_the_page_reports_no_script_error(self):
        self.assertEqual(self.seen["console errors"], [])


if __name__ == "__main__":
    unittest.main()
