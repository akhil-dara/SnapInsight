"""The server download as the window sees it: progress, a lost connection, how a run ended, what is left, the files.

The case is the fictional demo case.  The servers are a stand-in inside this process; nothing uses the network.
"""
import base64
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from snapinsight import ingest, remote  # noqa: E402
from snapinsight.case import Case  # noqa: E402
from snapinsight.server.app import Api, dispatch  # noqa: E402
from test_demo_case import _load_demo  # noqa: E402
from test_remote import JPEG, encrypt  # noqa: E402

TIMEOUT = (-1, b"", {"error": "The read operation timed out"})
GONE = (404, b"", {})


class StandIn:
    """In place of remote.Connections."""

    def __init__(self, case_path, picture=JPEG):
        c = sqlite3.connect(case_path)
        self.keys = {m: (base64.b64decode(k), base64.b64decode(i)) for m, k, i in c.execute(
            "select media_id, key_b64, iv_b64 from message_media where media_id is not null and key_b64 is not null")}
        c.close()
        self.picture, self.sealed, self.lock = picture, {}, threading.Lock()
        self.answer = self.has_it
        self.asked = []

    def __call__(self):
        return self

    def has_it(self, mid):
        with self.lock:
            if mid not in self.sealed:
                self.sealed[mid] = encrypt(*self.keys[mid], self.picture)
        return 200, self.sealed[mid], {}

    def get(self, url):
        mid = urllib.parse.unquote(urllib.parse.urlsplit(url).path.split("/")[2])
        with self.lock:
            self.asked.append(mid)
        return self.answer(mid)

    def close(self):
        pass


class DownloadJob(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.mkdtemp()
        app = _load_demo().build_demo_tree(os.path.join(cls.base, "demo"))
        cls.master = os.path.dirname(ingest.run(app, os.path.join(cls.base, "case"), {}, logger=lambda m: None))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def setUp(self):
        self.dir = os.path.join(tempfile.mkdtemp(dir=self.base), "case")
        shutil.copytree(self.master, self.dir)
        self.path = os.path.join(self.dir, "case.snapinsight.db")
        self.servers = StandIn(self.path)
        self.total = len(self.servers.keys)
        for name, value in (("Connections", self.servers), ("PAUSES", (0.02,)), ("PATIENCE", 0.4), ("PATIENCE_FEW", 0.4)):
            p = mock.patch.object(remote, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.api = self.open()

    def open(self):
        api = Api(self.path)

        def shut():
            api.stop_download(10)
            api.prov.close()
            getattr(api.local, "c", None) and api.local.c.close()
        self.addCleanup(shut)
        return api

    def get(self, path, api=None, **params):
        code, ctype, body, _h = dispatch(api or self.api, "GET", path, {k: str(v) for k, v in params.items()})
        return (code, json.loads(body)) if ctype.startswith("application/json") else (code, body)

    def job(self):
        return self.get("/api/remote_job")[1]

    def start(self, **kw):
        r = self.api.remote_fetch({"scope": "all", "acknowledged": True, **kw})
        self.assertEqual(r.get("ok"), True, r)

    def until(self, what, seconds=20):
        end = time.time() + seconds
        while time.time() < end:
            j = self.job()
            if what(j):
                return j
            time.sleep(0.02)
        self.fail(f"it never happened; the job is {self.job()}")

    def ended(self):
        return self.until(lambda j: not j["running"])

    def dead_after(self, n):
        def answer(mid):
            return self.servers.has_it(mid) if len(self.servers.asked) <= n else TIMEOUT
        return answer

    def custody(self):
        c = sqlite3.connect(self.path)
        rows = [(a, json.loads(d)) for a, d in c.execute("select action, detail from custody where action like 'remote-%' order by seq")]
        c.close()
        return rows

    # ---- while it runs
    def test_progress_is_small_enough_to_ask_for_every_second(self):
        go = threading.Event()
        self.addCleanup(go.set)

        def answer(mid):
            if len(self.servers.asked) > 5:
                go.wait(10)
            return self.servers.has_it(mid)
        self.servers.answer = answer
        self.start()
        j = self.until(lambda j: j["done"] >= 3)
        code, _t, body, _h = dispatch(self.api, "GET", "/api/remote_job", {})
        self.assertEqual(code, 200)
        self.assertLess(len(body), 1500)
        self.assertEqual((j["running"], j["state"], j["total"]), (True, "asking", self.total))
        go.set()
        j = self.ended()
        self.assertEqual((j["done"], j["recovered"], j["left"]), (self.total, self.total, 0))

    def test_a_lost_connection_is_shown_with_its_reason_and_the_next_try(self):
        with mock.patch.object(remote, "PATIENCE", 30), mock.patch.object(remote, "PATIENCE_FEW", 30), \
                mock.patch.object(remote, "PAUSES", (0.3,)):
            self.servers.answer = lambda mid: TIMEOUT
            self.start()
            j = self.until(lambda j: j["state"] == "waiting")
            self.assertIn("timed out", j["why"])
            self.assertGreater(j["next_try"], j["now"] - 0.3)
            self.assertLess(j["next_try"], j["now"] + 1)
            self.servers.answer = self.servers.has_it
            j = self.ended()
        self.assertEqual((j["outcome"], j["recovered"], j["left"], j["why"]), ("finished", self.total, 0, ""))

    # ---- how it ended
    def test_the_ending_stays_readable_and_the_rest_can_be_continued(self):
        self.servers.answer = self.dead_after(6)
        self.start()
        j = self.ended()
        self.assertEqual((j["outcome"], j["left"]), ("no connection", self.total - j["recovered"]))
        self.assertGreater(j["recovered"], 0)
        self.assertIn("timed out", j["message"])
        time.sleep(0.05)
        self.assertEqual(self.job()["outcome"], "no connection", "it is still there for a window that looks later")
        self.servers.answer = self.servers.has_it
        self.start()
        k = self.ended()
        self.assertEqual((k["total"], k["recovered"], k["left"], k["outcome"]), (j["left"], j["left"], 0, "finished"))
        self.assertNotEqual(k["id"], j["id"])

    def test_a_file_that_is_gone_is_not_called_a_failure(self):
        self.servers.answer = lambda mid: GONE
        self.start()
        j = self.ended()
        self.assertEqual((j["not_on_server"], j["failed"], j["left"], j["outcome"]), (self.total, 0, 0, "finished"))

    def test_the_last_run_and_what_is_left_are_known_after_a_restart(self):
        self.servers.answer = self.dead_after(6)
        self.start()
        j = self.ended()
        s = self.get("/api/remote", api=self.open())[1]
        self.assertEqual((s["last_run"]["outcome"], s["last_run"]["left"]), ("no connection", j["left"]))
        self.assertIn("timed out", s["last_run"]["message"])
        self.assertEqual((s["pool"]["all"], s["todo"]["all"]), (self.total, j["left"]))

    def test_a_run_cut_off_by_a_crash_is_reported(self):
        c = Case(self.path)
        c.custody("remote-media-fetch-started", {"run": "x", "started": "2026-01-01T00:00:00Z", "scope": "all", "items": 7})
        c.close()
        last = self.get("/api/remote")[1]["last_run"]
        self.assertEqual(last["outcome"], "cut off")

    def test_leaving_the_case_ends_the_run_and_logs_it(self):
        def slow(mid):
            time.sleep(0.05)
            return self.servers.has_it(mid)
        self.servers.answer = slow
        self.start()
        self.until(lambda j: j["done"] >= 1)
        self.assertTrue(self.api.stop_download(10))
        self.assertFalse(self.job()["running"])
        action, end = self.custody()[-1]
        self.assertEqual((action, end["outcome"]), ("remote-media-fetch", "stopped"))
        self.assertEqual(end["left"], self.total - end["recovered"])

    # ---- the command line
    def command(self, *args):
        import contextlib
        import importlib.util
        spec = importlib.util.spec_from_file_location("snapinsight_cli", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "snapinsight.py"))
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = cli.main(["fetch-media", self.dir, "--i-understand-this-contacts-snapchat-servers", *args])
        except SystemExit as e:
            code = e.code
        return code or 0, out.getvalue()

    def test_the_command_line_says_how_the_run_ended_and_can_go_on(self):
        self.servers.answer = self.dead_after(6)
        code, out = self.command("--scope", "all", "--limit", "0")
        self.assertEqual(code, 3, out)
        self.assertIn("no connection", out)
        self.assertRegex(out, r"\d+ left")
        self.assertIn("timed out", out)
        self.servers.answer = self.servers.has_it
        code, out = self.command("--scope", "all", "--limit", "0")
        self.assertEqual(code, 0, out)
        self.assertIn("finished", out)
        self.assertEqual(self.get("/api/remote_media", limit=1)[1]["total"], self.total)

    # ---- the files
    def test_every_recovered_file_is_listed_newest_message_first(self):
        self.start()
        self.ended()
        rows, total = [], None
        while total is None or len(rows) < total:
            code, d = self.get("/api/remote_media", offset=len(rows), limit=7)
            self.assertEqual(code, 200)
            self.assertTrue(d["rows"], "the list ended early")
            total = d["total"]
            rows += d["rows"]
        self.assertEqual((total, len({r["media_id"] for r in rows})), (self.total, self.total))
        times = [r["message"]["created_ts"] for r in rows]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertTrue(all(r["sender"]["name"] for r in rows))

    def test_a_large_picture_gets_a_small_preview(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is not installed")
        big = io.BytesIO()
        Image.effect_noise((900, 700), 80).convert("RGB").save(big, "JPEG", quality=60)
        self.servers.picture = big.getvalue()
        self.start(limit=1)
        self.ended()
        rel = self.get("/api/remote_media", limit=1)[1]["rows"][0]["path"]
        code, ctype, small, _h = dispatch(self.api, "GET", "/thumb", {"src": "server", "rel": rel})
        self.assertEqual((code, ctype), (200, "image/jpeg"))
        self.assertLessEqual(max(Image.open(io.BytesIO(small)).size), 480)
        self.assertLess(len(small), len(self.servers.picture) / 4)

    def test_previews_cover_only_files_the_store_lists(self):
        self.start(limit=1)
        self.ended()
        for rel in ("../case.snapinsight.db", "nothing.jpg", ""):
            self.assertEqual(dispatch(self.api, "GET", "/thumb", {"src": "server", "rel": rel})[0], 404, rel)


if __name__ == "__main__":
    unittest.main()
