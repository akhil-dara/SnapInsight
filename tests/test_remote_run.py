"""A bulk download has to survive a bad connection, finish what it started, say how it ended, and log itself.

Nothing here uses the network.  The server is a function and time is a counter, except in KeepAlive, which talks to a
plain web server inside this process.
"""
import base64
import hashlib
import http.client
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from snapinsight import remote  # noqa: E402
from snapinsight.case import Case  # noqa: E402
from test_remote import IV, JPEG, KEY, encrypt  # noqa: E402

CT = encrypt(KEY, IV, JPEG)
TIMEOUT = (-1, b"", {"error": "TimeoutError('The read operation timed out')"})
N = 30


class Clock:
    """Time that only passes when somebody waits."""

    def __init__(self):
        self.t, self.lock = 0.0, threading.Lock()

    def now(self):
        with self.lock:
            return self.t

    def sleep(self, s):
        with self.lock:
            self.t += s


def media_id(i):
    return "MEDIA%016d" % i


def asked_for(url):
    return url.split("/")[4].split("?")[0]


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "case.snapinsight.db")
        c = Case(self.path)
        c.custody("case-created", {"for": "test"})
        c.set_meta("evidence_root", self.tmp)
        key, iv = base64.b64encode(KEY).decode(), base64.b64encode(IV).decode()
        for i in range(N):
            c.db.execute("insert into messages(id, conv_id, created_ts, recovery_status, sender_id) values(?,?,?,?,?)",
                         (i + 1, "conv", 1700000000000 + i, "live", "u"))
            c.db.execute("insert into message_media(message_id, idx, media_id, url, key_b64, iv_b64) values(?,?,?,?,?,?)",
                         (i + 1, 0, media_id(i), f"https://cf-st.sc-cdn.net/o/{media_id(i)}?bo=QQ&uc=4", key, iv))
        c.commit()
        c.close()
        self.clock = Clock()
        self.told = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def go(self, get, **kw):
        kw = {"scope": "all", "limit": 10 ** 9, "delay": 0, "workers": 3, "clock": self.clock,
              "tell": lambda d: self.told.append(dict(d)), **kw}
        return remote.run(self.tmp, get=get, **kw)

    def stored(self):
        c = sqlite3.connect(os.path.join(self.tmp, "remote.db"))
        rows = dict(c.execute("select media_id, status from remote_media").fetchall())
        c.close()
        return rows

    def log(self):
        c = sqlite3.connect(self.path)
        rows = [(a, json.loads(d)) for a, d in c.execute("select action, detail from custody where action like 'remote-%' order by seq")]
        c.close()
        return rows

    # ---- a bad connection
    def test_one_timeout_does_not_end_the_run(self):
        calls = []

        def get(url):
            calls.append(url)
            return TIMEOUT if len(calls) == 7 else (200, CT, {})
        st = self.go(get)
        self.assertEqual((st["recovered"], st["failed"], st["left"], st["outcome"]), (N, 0, 0, "finished"))
        self.assertEqual(set(self.stored().values()), {"recovered"})

    def test_a_lost_connection_is_waited_out(self):
        def get(url):
            t = self.clock.now()
            return TIMEOUT if 2 <= t < 60 else (200, CT, {})
        st = self.go(get, delay=0.5, workers=2)
        self.assertEqual((st["recovered"], st["failed"], st["left"], st["outcome"]), (N, 0, 0, "finished"))
        waits = [d for d in self.told if d["state"] == "waiting"]
        self.assertTrue(waits, "the examiner is told that the run is waiting")
        self.assertIn("timed out", waits[0]["why"])
        self.assertGreater(waits[0]["wait_s"], 0)

    def test_a_dead_connection_ends_the_run_with_the_reason_and_what_is_left(self):
        def get(url):
            return (200, CT, {}) if self.clock.now() < 3 else TIMEOUT
        st = self.go(get, delay=0.5, workers=2)
        self.assertEqual(st["outcome"], "no connection")
        self.assertGreater(st["recovered"], 0)
        self.assertEqual(st["left"], N - st["recovered"])
        self.assertIn("timed out", st["message"])
        self.assertNotIn("not on server", self.stored().values(), "silence is not an answer about a file")
        self.assertLess(self.clock.now(), 3600, "it gives up in reasonable time")

    def test_the_next_run_asks_again_for_everything_that_got_no_answer(self):
        self.go(lambda url: (200, CT, {}) if self.clock.now() < 3 else TIMEOUT, delay=0.5, workers=2)
        had = {m for m, s in self.stored().items() if s == "recovered"}
        asked = set()

        def get(url):
            asked.add(asked_for(url))
            return 200, CT, {}
        st = self.go(get)
        self.assertEqual(asked, {media_id(i) for i in range(N)} - had)
        self.assertEqual(st["left"], 0)
        self.assertEqual(set(self.stored().values()), {"recovered"})

    def test_an_address_that_only_works_later_is_asked_again_before_the_run_ends(self):
        bad, others = media_id(3), []

        def get(url):
            if asked_for(url) == bad:
                return (200, CT, {}) if len(set(others)) == N - 1 else TIMEOUT
            others.append(asked_for(url))
            return 200, CT, {}
        st = self.go(get, delay=0.1)
        self.assertEqual((st["recovered"], st["failed"], st["outcome"]), (N, 0, "finished"))

    def test_one_address_that_never_answers_does_not_hold_up_the_rest(self):
        bad = media_id(3)
        st = self.go(lambda url: TIMEOUT if asked_for(url) == bad else (200, CT, {}), delay=0.1)
        self.assertEqual((st["recovered"], st["failed"], st["left"], st["outcome"]), (N - 1, 1, 1, "finished"))
        self.assertEqual(self.stored()[bad], "failed")

    # ---- what the server's answers mean
    def test_a_refusal_is_not_recorded_as_a_missing_file(self):
        st = self.go(lambda url: (403, b"", {}))
        self.assertEqual(st["not on server"], 0)
        self.assertNotIn("not on server", self.stored().values())
        self.assertEqual((st["outcome"], st["left"]), ("refused", N))
        self.assertIn("403", st["message"])

    def test_the_run_waits_as_long_as_the_server_asks(self):
        t_busy = []

        def get(url):
            if not t_busy:
                t_busy.append(self.clock.now())
                return 429, b"", {"retry-after": "90"}
            if self.clock.now() < t_busy[0] + 90:
                raise AssertionError("asked again before the server's pause was over")
            return 200, CT, {}
        st = self.go(get, workers=1)
        self.assertEqual((st["recovered"], st["outcome"]), (N, "finished"))

    def test_a_file_the_server_no_longer_has_is_asked_for_once(self):
        calls = []

        def get(url):
            calls.append(asked_for(url))
            return 404, b"", {}
        st = self.go(get)
        self.assertEqual((st["not on server"], st["left"], st["outcome"]), (N, 0, "finished"))
        first = len(calls)
        self.assertEqual(self.go(get)["asked"], 0)
        self.assertEqual(len(calls), first)

    def test_an_address_outside_the_content_servers_is_skipped_for_the_rebuilt_ones(self):
        c = sqlite3.connect(self.path)
        c.execute("update message_media set url='https://example.com/o/x?bo=QQ' where media_id=?", (media_id(0),))
        c.commit()
        c.close()
        asked = []

        def get(url):
            if not remote.allowed(url):
                return -2, b"", {"error": "address outside sc-cdn.net refused"}
            asked.append(url)
            return 200, CT, {}
        st = self.go(get)
        self.assertEqual((st["recovered"], st["outcome"]), (N, "finished"))

    # ---- what the examiner is told
    def test_the_total_is_known_before_the_first_request(self):
        def get(url):
            self.assertTrue(self.told and self.told[0]["total"] == N, "the size of the run is announced first")
            return 200, CT, {}
        st = self.go(get, workers=1)
        self.assertEqual(st["recovered"], N)

    def test_the_counts_always_add_up(self):
        self.go(lambda url: (200, CT, {}) if int(asked_for(url)[5:]) % 2 else (404, b"", {}))
        for d in self.told:
            self.assertEqual(d["done"], d["recovered"] + d["not on server"] + d["undecryptable"] + d["failed"])
        self.assertEqual((self.told[-1]["done"], self.told[-1]["total"]), (N, N))

    def test_stop_works_while_the_run_is_waiting_for_the_network(self):
        st = self.go(lambda url: TIMEOUT, stop=lambda: self.clock.now() > 10, workers=2)
        self.assertEqual((st["outcome"], st["left"]), ("stopped", N))
        self.assertLess(self.clock.now(), 60)

    def test_a_full_drive_stops_the_run_and_says_so(self):
        real = remote._write_new

        def full(folder, name, data, seen=[]):
            seen.append(name)
            if len(seen) > 4:
                raise OSError(28, "No space left on device")
            return real(folder, name, data)
        with mock.patch.object(remote, "_write_new", full):
            st = self.go(lambda url: (200, CT, {}), workers=1)
        self.assertEqual((st["outcome"], st["recovered"], st["left"]), ("error", 4, N - 4))
        self.assertIn("space", st["message"].lower())
        self.assertEqual(list(self.stored().values()).count("recovered"), 4)

    def test_a_run_with_nothing_to_ask_says_so_and_is_not_logged(self):
        self.go(lambda url: (200, CT, {}))
        entries = len(self.log())
        st = self.go(lambda url: self.fail("nothing should be asked for"))
        self.assertEqual((st["outcome"], st["items"], st["left"]), ("finished", 0, 0))
        self.assertIn("already", st["message"])
        self.assertEqual(len(self.log()), entries)

    def test_the_computer_is_kept_awake_exactly_as_long_as_the_run(self):
        calls = []

        def get(url):
            self.assertEqual(calls, [True])
            return 200, CT, {}
        with mock.patch.object(remote, "_keep_awake", calls.append):
            self.go(get)
            self.assertEqual(calls, [True, False])
            shutil.rmtree(os.path.join(self.tmp, "remote_media"))
            os.remove(os.path.join(self.tmp, "remote.db"))
            with self.assertRaises(RuntimeError):
                self.go(get, tell=mock.Mock(side_effect=RuntimeError("the display broke")))
        self.assertEqual(calls, [True, False, True, False])

    # ---- the custody log
    def test_the_run_is_in_the_custody_log_before_the_first_request(self):
        def get(url):
            log = self.log()
            self.assertEqual([a for a, _ in log], ["remote-media-fetch-started"])
            self.assertEqual(log[0][1]["items"], N)
            return 200, CT, {}
        self.go(get, workers=1)
        self.assertEqual([a for a, _ in self.log()], ["remote-media-fetch-started", "remote-media-fetch"])
        end = self.log()[-1][1]
        self.assertEqual((end["outcome"], end["recovered"], end["left"]), ("finished", N, 0))

    def test_a_run_that_breaks_still_logs_its_end(self):
        def tell(d):
            if d["done"] == 5:
                raise RuntimeError("the display broke")
        with self.assertRaises(RuntimeError):
            self.go(lambda url: (200, CT, {}), workers=1, tell=tell)
        a, end = self.log()[-1]
        self.assertEqual((a, end["outcome"]), ("remote-media-fetch", "error"))
        self.assertIn("the display broke", end["message"])

    def test_a_run_cut_off_by_closing_the_program_is_noted_at_the_next_start(self):
        c = Case(self.path)
        c.custody("remote-media-fetch-started", {"run": "abc", "started": "2026-01-01T00:00:00Z", "scope": "all", "items": 9})
        c.close()
        self.go(lambda url: (200, CT, {}))
        log = self.log()
        self.assertEqual([a for a, _ in log], ["remote-media-fetch-started", "remote-media-fetch-interrupted",
                                               "remote-media-fetch-started", "remote-media-fetch"])
        self.assertEqual(log[1][1]["run"], "abc")
        self.go(lambda url: (200, CT, {}))
        self.assertEqual([a for a, _ in self.log()].count("remote-media-fetch-interrupted"), 1, "noted once")


class CustodyFromTwoThreads(unittest.TestCase):
    def test_entries_written_at_the_same_time_keep_the_chain_intact(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "case.snapinsight.db")
        c = Case(path)
        c.custody("case-created", {})
        c.close()
        errors = []

        def write(name):
            try:
                k = Case(path)
                for i in range(25):
                    k.custody(name, {"i": i})
                k.close()
            except Exception as e:      # reported below
                errors.append(repr(e))
        ts = [threading.Thread(target=write, args=(f"job-{n}",)) for n in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        c = Case(path)
        self.assertEqual(errors, [])
        self.assertEqual(c.db.execute("select count(*) from custody").fetchone()[0], 101)
        self.assertTrue(c.verify_custody(), "the hash chain is intact and agrees with its anchor")
        self.assertEqual(sorted(n for n, _h in c.read_anchor()), list(range(1, 102)), "one anchor line for each entry")
        c.close()


class _Server(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        s = self.server
        s.peers.add(self.client_address)
        s.paths.append(self.path)
        kind = self.path.split("/")[1]
        if kind == "moved":
            self.send_response(302)
            self.send_header("Location", "https://example.com/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if kind == "drip":
            self.send_response(200)
            self.send_header("Content-Length", "100000")
            self.end_headers()
            try:
                for _ in range(200):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass
            self.close_connection = True
            return
        if kind == "cut":                   # the connection dies in the middle of the file
            self.send_response(200)
            self.send_header("Content-Length", "4096")
            self.end_headers()
            self.wfile.write(b"z" * 1600)
            self.wfile.flush()
            self.close_connection = True
            return
        body = b"gone" if kind == "gone" else b"y" * (5000 if kind == "big" else 300)
        self.send_response(404 if kind == "gone" else 200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", "track=1")
        self.end_headers()
        self.wfile.write(body)
        if kind == "hangup":                # closes without announcing it, as a busy server may
            self.wfile.flush()
            self.close_connection = True

    def log_message(self, *a):
        pass


class KeepAlive(unittest.TestCase):
    """One connection per server and worker, so that asking twenty storage buckets does not take twenty handshakes."""

    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
        self.srv.daemon_threads = True
        self.srv.handle_error = lambda *a: None       # a client that hangs up is part of these tests
        self.srv.peers, self.srv.paths = set(), []
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        port = self.srv.server_address[1]
        self.line = remote.Connections(connect=lambda host, timeout: http.client.HTTPConnection("127.0.0.1", port, timeout=timeout))
        self.addCleanup(self.line.close)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    @staticmethod
    def url(kind, i=0):
        return f"https://cf-st.sc-cdn.net/{kind}/ID{i}?bo=QQ&uc=4"

    def test_many_questions_share_one_connection(self):
        got = [self.line.get(self.url("gone" if i % 2 else "o", i)) for i in range(12)]
        self.assertEqual([c for c, _b, _h in got], [200, 404] * 6)
        self.assertEqual(got[0][1], b"y" * 300)
        self.assertEqual(len(self.srv.peers), 1)

    def test_a_connection_the_server_closed_is_reopened_without_an_error(self):
        codes = [self.line.get(self.url("hangup", i))[0] for i in range(5)]
        self.assertEqual(codes, [200] * 5)

    def test_a_redirect_is_not_followed(self):
        code, _b, _h = self.line.get(self.url("moved"))
        self.assertEqual(code, 302)
        self.assertEqual(self.srv.paths, ["/moved/ID0?bo=QQ&uc=4"])

    def test_no_cookie_or_account_is_ever_sent(self):
        sent = []
        real = http.client.HTTPConnection.putheader
        with mock.patch.object(http.client.HTTPConnection, "putheader", lambda s, k, *v: (sent.append(k.lower()), real(s, k, *v))[1]):
            self.line.get(self.url("o", 1))
            self.line.get(self.url("o", 2))
        self.assertTrue(set(sent) <= {"host", "user-agent", "accept", "accept-encoding", "connection"}, sent)

    def test_only_the_content_servers_are_contacted(self):
        for bad in ("https://example.com/o/x", "http://cf-st.sc-cdn.net/o/x", "https://cf-st.sc-cdn.net.example.com/o/x",
                    "https://user@cf-st.sc-cdn.net/o/x", "https://cf-st.sc-cdn.net:8443/o/x"):
            self.assertEqual(self.line.get(bad)[0], -2, bad)
        self.assertEqual(self.srv.paths, [])

    def test_a_reply_larger_than_the_limit_is_an_answer_not_a_network_error(self):
        with mock.patch.object(remote, "MAX_DOWNLOAD", 1000):
            code, body, headers = self.line.get(self.url("big"))
        self.assertEqual((code, body), (remote.TOO_LARGE, b""))
        self.assertIn("1,000", headers["error"])
        self.assertEqual(self.line.get(self.url("o"))[0], 200, "the next question gets its own answer")

    def test_half_a_file_is_no_answer(self):
        code, body, headers = self.line.get(self.url("cut"))
        self.assertEqual((code, body), (-1, b""))
        self.assertIn("1,600 of 4,096", headers["error"])
        self.assertEqual(self.line.get(self.url("o"))[0], 200)

    def test_a_reply_that_only_drips_is_given_up(self):
        t = time.monotonic()
        with mock.patch.object(remote, "OBJECT_SECONDS", 0.6):
            code, _b, headers = self.line.get(self.url("drip"))
        self.assertEqual(code, -1)
        self.assertLess(time.monotonic() - t, 3)
        self.assertIn("0.6", headers["error"])


if __name__ == "__main__":
    unittest.main()
