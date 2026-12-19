"""Hardening of the local web server and the provenance resolver (security-audit fixes)."""
import http.client
import json
import os
import shutil
import socket
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_e2e import build_tree  # noqa: E402

from snapinsight import ingest  # noqa: E402
from snapinsight.server import app as appmod, provenance  # noqa: E402
from snapinsight.server.app import Api, make_handler  # noqa: E402

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "snapinsight", "server", "static")


class ServeAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="si_hard_")
        ev = build_tree(cls.tmp)
        cls.api = Api(ingest.run(ev, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.api))
        cls.port = cls.httpd.server_address[1]
        cls.host = f"127.0.0.1:{cls.port}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.api.prov.close()
        if cls.api._slim_keeper is not None:
            cls.api._slim_keeper.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Host": self.host}
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        hd = r.getheaders()
        c.close()
        return r.status, data, hd

    def raw(self, payload: bytes) -> bytes:
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        s.sendall(payload)
        out = b""
        try:
            while True:
                d = s.recv(65536)
                if not d:
                    break
                out += d
        except socket.timeout:
            pass
        s.close()
        return out

    # ---- F-0803a1bb60
    def test_no_credential_no_answer(self):
        some_rel = self.api.db().execute("select relpath from evidence_files limit 1").fetchone()[0]
        for path in ("/", "/app.js", "/api/session", "/api/overview", "/api/messages", f"/file?rel={some_rel}",
                     f"/thumb?rel={some_rel}", "/remote?rel=x"):
            self.assertEqual(self.req("GET", path)[0], 403, path)
        st, data, _ = self.req("GET", "/api/session")
        self.assertNotIn(self.api.token.encode(), data)
        self.assertEqual(self.req("POST", "/api/tag", {"Content-Type": "application/json"}, b"{}")[0], 403)

    def test_wrong_credential_refused(self):
        self.assertEqual(self.req("GET", "/api/overview", {"Cookie": "si=wrong"})[0], 403)
        self.assertEqual(self.req("GET", "/api/overview", {"X-SI-Token": "wrong"})[0], 403)
        self.assertEqual(self.req("GET", "/?k=wrong")[0], 403)

    def test_launch_url_sets_cookie_and_redirects(self):
        st, _, hd = self.req("GET", f"/?k={self.api.token}")
        self.assertEqual(st, 302)
        h = {k.lower(): v for k, v in hd}
        self.assertEqual(h["location"], "/")
        sc = h["set-cookie"]
        self.assertIn(f"si={self.api.token}", sc)
        for part in ("HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(part, sc)

    def test_cookie_or_header_opens_everything(self):
        ck = {"Cookie": f"si={self.api.token}"}
        for hdrs in (ck, {"X-SI-Token": self.api.token}):
            self.assertEqual(self.req("GET", "/", hdrs)[0], 200)
            self.assertEqual(self.req("GET", "/app.js", hdrs)[0], 200)
            self.assertEqual(self.req("GET", "/api/overview", hdrs)[0], 200)
            st, data, _ = self.req("GET", "/api/session", hdrs)
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(data)["token"], self.api.token)
        body = json.dumps({"kind": "message", "ref": "1", "tag": "x"}).encode()
        st, _, _ = self.req("POST", "/api/tag", {**ck, "X-SI-Token": self.api.token, "Content-Type": "application/json"}, body)
        self.assertEqual(st, 200)
        st, _, _ = self.req("POST", "/api/tag", {"X-SI-Token": self.api.token, "Content-Type": "application/json"}, body)
        self.assertEqual(st, 200)

    def test_token_compared_in_constant_time(self):
        import inspect
        self.assertIn("compare_digest", inspect.getsource(appmod.make_handler))

    # ---- F-6a78da7d5d
    def test_framing_is_refused_on_every_response(self):
        self.assertIn("frame-ancestors 'none'", appmod.CSP)
        ck = {"Cookie": f"si={self.api.token}"}
        for path, hdrs in (("/", ck), ("/api/overview", ck), ("/api/overview", {}), (f"/?k={self.api.token}", {})):
            _, _, hd = self.req("GET", path, hdrs)
            h = {k.lower(): v for k, v in hd}
            self.assertEqual(h.get("x-frame-options"), "DENY", path)

    # ---- F-a0e4087cc4
    def test_content_length_must_be_sane(self):
        tok = self.api.token
        def post(cl):
            return self.raw((f"POST /api/tag HTTP/1.1\r\nHost: {self.host}\r\nX-SI-Token: {tok}\r\n"
                             f"Content-Type: application/json\r\nContent-Length: {cl}\r\nConnection: close\r\n\r\n{{}}").encode())
        for cl in ("-1", "abc", str((1 << 20) + 1), "1.5"):
            self.assertTrue(post(cl).startswith(b"HTTP/1.0 400") or post(cl).startswith(b"HTTP/1.1 400"), cl)
        ok = post("2")
        self.assertIn(b" 200 ", ok.split(b"\r\n")[0])


class IndexPolicy(unittest.TestCase):
    def test_index_html_carries_its_own_csp(self):
        html = open(os.path.join(STATIC, "index.html"), encoding="utf-8").read()
        self.assertIn('http-equiv="Content-Security-Policy"', html)
        self.assertIn("script-src", html)
        self.assertNotIn("unsafe-eval", html)


class _Ev:
    """Just enough of Api for _safe: an evidence_files table and a root."""
    def __init__(self, root, rels):
        self.root = root
        self._c = sqlite3.connect(":memory:")
        self._c.execute("create table evidence_files(relpath text)")
        for r in rels:
            self._c.execute("insert into evidence_files values(?)", (r,))

    def db(self):
        return self._c


class SafePath(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="si_safe_")
        self.root = os.path.join(self.tmp, "ev")
        os.makedirs(self.root)
        os.makedirs(self.root + "_evil")
        open(os.path.join(self.root, "ok.bin"), "wb").write(b"x")
        open(os.path.join(self.root + "_evil", "secret.bin"), "wb").write(b"s")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_sibling_directory_with_same_prefix_is_outside(self):
        ev = _Ev(self.root, ["ok.bin", "../ev_evil/secret.bin"])
        self.assertTrue(Api._safe(ev, "ok.bin"))
        self.assertIsNone(Api._safe(ev, "../ev_evil/secret.bin"))

    def test_symlink_out_of_the_root_is_refused(self):
        link = os.path.join(self.root, "lnk.bin")
        try:
            os.symlink(os.path.join(self.root + "_evil", "secret.bin"), link)
        except (OSError, NotImplementedError):
            self.skipTest("cannot create symlinks here")
        ev = _Ev(self.root, ["lnk.bin"])
        self.assertIsNone(Api._safe(ev, "lnk.bin"))


class PartsElsewhere(unittest.TestCase):
    def test_work_does_not_depend_on_the_claimed_size(self):
        parts = {0: {"media": [], "conv_ids": {"a", "b"}, "example": ("m", "c")},
                 2: {"media": [], "conv_ids": {"b"}, "example": ("m2", "c2")}}
        stub = types.SimpleNamespace(_bundle_map=lambda: ({"B": parts}, {}), _attach_remote=lambda m: None)
        t = time.time()
        out = Api._parts_elsewhere(stub, "a", "B", {0}, 3 * 10 ** 7)
        self.assertLess(time.time() - t, 1.0)
        self.assertEqual([p["bundle_index"] for p in out], [2])
        out = Api._parts_elsewhere(stub, "a", "B", set(), 2)
        self.assertEqual([p["bundle_index"] for p in out], [0], "parts beyond the claimed size stay out")


class _CatalogApi(Api):
    def __init__(self, con):
        self._con = con

    def db(self):
        return self._con


class QuotedColumns(unittest.TestCase):
    def test_a_quote_in_a_column_name_stays_a_column_name(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.execute("create table artifact_catalog(name text, title text, category text, rows int, columns text, sort_col text)")
        con.execute('create table a_x("na""me" text, b text)')
        con.execute("insert into a_x values('v','w')")
        con.execute("insert into artifact_catalog values('x','X','c',1,?,?)", (json.dumps(['na"me', "b"]), 'na"me'))
        r = _CatalogApi(con).artifact({"name": "x", "q": "v", "sort": 'na"me'})
        self.assertNotIn("error", r)
        self.assertEqual(r["total"], 1)


class ProvResolver(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="si_prov_")
        self.api = types.SimpleNamespace(_safe=lambda rel: os.path.join(self.tmp, rel) if os.path.isfile(os.path.join(self.tmp, rel)) else None,
                                         db=lambda: self._db)
        self._db = sqlite3.connect(":memory:")
        self._db.execute("create table evidence_files(relpath text)")
        self.r = provenance.Resolver(self.api)

    def tearDown(self):
        self.r.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _mk(self, name, sql):
        p = os.path.join(self.tmp, name)
        c = sqlite3.connect(p)
        c.executescript(sql)
        c.commit()
        c.close()
        return p

    def test_split_rejects_unbounded_sources(self):
        self.assertEqual(self.r.split("x" * 5000), (None, "x" * 5000))
        many = ":".join(["a"] * 40)
        calls = []
        orig = self._db.execute
        class W:
            def execute(s, *a):
                calls.append(1)
                return orig(*a)
        self.api.db = lambda: W()
        self.assertEqual(self.r.split(many)[0], None)
        self.assertEqual(calls, [], "no database lookup for an absurd reference")

    def test_percent_sequences_in_a_path_do_not_open_another_file(self):
        self._mk("x%41.db", "create table which(v); insert into which values('percent')")
        self._mk("xA.db", "create table which(v); insert into which values('decoded')")
        old = provenance.BIG_DB
        provenance.BIG_DB = 0
        try:
            con, how = self.r._con("x%41.db")
            self.assertEqual(con.execute("select v from which").fetchone()[0], "percent")
        finally:
            provenance.BIG_DB = old

    def test_table_name_is_exact_tables_only(self):
        self._mk("d.db", "create table a(v); insert into a values(1); create table \"a.b\"(v); insert into \"a.b\" values(2);"
                         "create view vw as select * from a;")
        r = self.r._row("d.db", "a.b", "rowid=?", (1,))
        self.assertEqual(r["rows"][0][1]["v"], 2, "a.b is the table a.b, not a")
        self.assertIn("error", self.r._row("d.db", "vw", "rowid=?", (1,)))

    def test_runaway_query_is_aborted(self):
        self._mk("d.db", "create table a(v); insert into a values(1);")
        t = time.time()
        r = self.r._row("d.db", "a", "rowid in (with recursive c(x) as (select 1 union all select x+1 from c) select x from c where x < 0)", ())
        self.assertLess(time.time() - t, 20)
        self.assertIn("error", r)
        # the connection stays usable afterwards
        self.assertEqual(self.r._row("d.db", "a", "rowid=?", (1,))["rows"][0][1]["v"], 1)

    def _wal(self, ps, frames, hdr_ps=None):
        p = os.path.join(self.tmp, "w.db-wal")
        salt = (7, 9)
        with open(p, "wb") as f:
            f.write(struct.pack(">IIIIII", 0x377F0682, 3007000, hdr_ps or ps, 1, *salt) + b"\0" * 8)
            for pg, commit in frames:
                f.write(struct.pack(">IIII", pg, commit, *salt) + b"\0" * 8 + b"\0" * ps)
        return os.path.join(self.tmp, "w.db")

    def test_wal_latest_frame_per_page_and_page_size_checked(self):
        full = self._wal(512, [(1, 0), (1, 0), (2, 0), (1, 3), (1, 0)])
        i, off = self.r._latest_wal_copy(full, 1, 512)
        self.assertEqual(i, 3, "newest committed copy; the frame after the last commit does not count")
        for bad in (0, 3, 100, 1 << 30, 131072):
            self.assertIsNone(self.r._latest_wal_copy(full, 1, bad), bad)

    def test_invalid_header_page_size_is_rejected(self):
        p = self._mk("bad.db", "create table t(v)")
        with open(p, "r+b") as f:
            f.seek(16)
            f.write(struct.pack(">H", 3))
        with self.assertRaises(ValueError):
            self.r._page_size(p)
        with open(p, "r+b") as f:
            f.seek(16)
            f.write(struct.pack(">H", 1))
        self.assertEqual(self.r._page_size(p), 65536)


if __name__ == "__main__":
    unittest.main()


class ThumbnailDecoders(unittest.TestCase):
    """Thumbnails of evidence images only ever use the decoders for formats Snapchat stores."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_other_image_formats_are_not_decoded(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is not installed")
        from snapinsight.server.app import make_thumb
        for fmt in ("BMP", "TIFF"):
            src = os.path.join(self.tmp, "x." + fmt.lower())
            Image.new("RGB", (40, 30), "red").save(src, fmt)
            self.assertFalse(make_thumb(src, os.path.join(self.tmp, fmt + ".jpg")), fmt)
            self.assertFalse(os.path.exists(os.path.join(self.tmp, fmt + ".jpg")))

    def test_snapchat_formats_get_a_thumbnail(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is not installed")
        from snapinsight.server.app import make_thumb
        for fmt in ("JPEG", "PNG", "WEBP", "GIF"):
            src = os.path.join(self.tmp, "y." + fmt.lower())
            Image.new("RGB", (800, 600), "blue").save(src, fmt)
            dst = os.path.join(self.tmp, fmt + "-t.jpg")
            self.assertTrue(make_thumb(src, dst), fmt)
            with Image.open(dst) as im:
                self.assertLessEqual(max(im.size), 360)
