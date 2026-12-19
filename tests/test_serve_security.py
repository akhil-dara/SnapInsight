"""The optional local web server (python snapinsight.py serve) answers only requests addressed to itself.

A web page the examiner opens elsewhere can point its own domain at 127.0.0.1 (DNS rebinding); the browser then
sends that page's requests to this server with the page's host name. Such requests, and cross-origin writes, are
refused. A file name from the evidence can never break a response header."""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_e2e import build_tree  # noqa: E402

from snapinsight import ingest  # noqa: E402
from snapinsight.server.app import Api, attachment_header, make_handler  # noqa: E402


class Serve(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="si_srv_")
        ev = build_tree(cls.tmp)
        cls.api = Api(ingest.run(ev, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.api))
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.api.prov.close()
        if cls.api._slim_keeper is not None:
            cls.api._slim_keeper.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, host, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Host": host, "Cookie": f"si={self.api.token}"}   # the launch cookie every request must carry
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def test_requests_addressed_to_this_server_are_answered(self):
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            self.assertEqual(self.req("GET", "/api/overview", host)[0], 200, host)

    def test_a_page_rebound_to_localhost_reads_nothing(self):
        status, data = self.req("GET", "/api/session", f"attacker.example:{self.port}")
        self.assertEqual(status, 403)
        self.assertNotIn(self.api.token.encode(), data, "the write token never reaches another site")
        self.assertEqual(self.req("GET", "/api/messages", f"attacker.example:{self.port}")[0], 403)
        self.assertEqual(self.req("GET", f"/?k={self.api.token}", f"attacker.example:{self.port}")[0], 403,
                         "the launch secret is not honoured for another site's host name")
        self.assertEqual(self.req("GET", "/", f"127.0.0.1.attacker.example:{self.port}")[0], 403)
        self.assertEqual(self.req("GET", "/api/overview", "127.0.0.1:1")[0], 403, "another port is another site")

    def test_a_cross_origin_write_is_refused_even_with_the_token(self):
        body = json.dumps({"kind": "message", "ref": "1", "tag": "x"}).encode()
        status, _ = self.req("POST", "/api/tag", f"127.0.0.1:{self.port}", body,
                             {"X-SI-Token": self.api.token, "Origin": "http://attacker.example", "Content-Type": "application/json"})
        self.assertEqual(status, 403)

    def test_a_request_without_the_launch_secret_reads_nothing(self):
        host = f"127.0.0.1:{self.port}"
        self.assertEqual(self.req("GET", "/api/overview", host, headers={"Cookie": ""})[0], 403)
        status, data = self.req("GET", "/api/session", host, headers={"Cookie": ""})
        self.assertEqual(status, 403)
        self.assertNotIn(self.api.token.encode(), data)


class Header(unittest.TestCase):
    def test_an_evidence_file_name_cannot_break_the_header(self):
        for name in ('a"b\r\nSet-Cookie: x=1.bin', "фото_снимок.jpg", "plain.jpg"):
            v = attachment_header(name)
            self.assertNotIn("\r", v)
            self.assertNotIn("\n", v)
            v.encode("latin-1")                      # what Python's server requires of every header value
            self.assertTrue(v.startswith("attachment; filename=\""))
            self.assertEqual(v.count('"'), 2, v)
        self.assertIn("filename*=UTF-8''%D1%84", attachment_header("фото.jpg"), "the real name survives for browsers")
        self.assertEqual(attachment_header("plain.jpg"), 'attachment; filename="plain.jpg"')


if __name__ == "__main__":
    unittest.main()
