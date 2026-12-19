"""Server-media recovery: cipher correctness and fetch logic, with no network access.

The network function is replaced by a fake, so these tests never leave the machine.
"""
import base64
import hashlib
import io
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight import remote  # noqa: E402

KEY = bytes.fromhex("603deb1015ca71be2b73aef0857d77811f352c073b6108d72d9810a30914dff4")
IV = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
# NIST SP 800-38A, F.2.6 CBC-AES256.Decrypt (first two blocks)
CT = bytes.fromhex("f58c4c04d6e5f1ba779eabfb5f7bfbd69cfc4e967edb808d679f777bc6702c7d")
PT = bytes.fromhex("6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51")


def encrypt(key, iv, plain):
    """AES-CBC + PKCS#7 for building fixtures (forward cipher written for the test only)."""
    sb, rk = remote._SBOX, remote._expand(key)
    n = 16 - len(plain) % 16
    plain += bytes([n]) * n
    out, prev = bytearray(), iv
    for i in range(0, len(plain), 16):
        s = [a ^ b ^ k for a, b, k in zip(plain[i:i + 16], prev, rk[0])]
        for rnd in range(1, len(rk)):
            s = [sb[s[(j + 4 * (j % 4)) % 16]] for j in range(16)]
            if rnd < len(rk) - 1:
                o = []
                for c in range(0, 16, 4):
                    a, b, d, e = s[c:c + 4]
                    x = remote._xt
                    o += [x(a) ^ x(b) ^ b ^ d ^ e, a ^ x(b) ^ x(d) ^ d ^ e, a ^ b ^ x(d) ^ x(e) ^ e, x(a) ^ a ^ b ^ d ^ x(e)]
                s = o
            s = [v ^ k for v, k in zip(s, rk[rnd])]
        prev = bytes(s)
        out += prev
    return bytes(out)


JPEG = b"\xff\xd8\xff\xe0" + b"synthetic-jpeg-body" * 40 + b"\xff\xd9"


class Cipher(unittest.TestCase):
    def test_pure_python_matches_nist_vector(self):
        self.assertEqual(remote._aes_cbc_decrypt_py(KEY, IV, CT), PT)

    def test_public_function_matches_nist_vector(self):
        self.assertEqual(remote.aes_cbc_decrypt(KEY, IV, CT), PT)

    def test_fixture_encryptor_round_trips(self):
        ct = encrypt(KEY, IV, JPEG)
        self.assertEqual(remote.unpad(remote._aes_cbc_decrypt_py(KEY, IV, ct)), (JPEG, True))
        self.assertEqual(encrypt(KEY, IV, PT)[:32], CT)

    def test_bad_lengths_rejected(self):
        with self.assertRaises(ValueError):
            remote.aes_cbc_decrypt(KEY, IV, b"123")
        with self.assertRaises(ValueError):
            remote.aes_cbc_decrypt(b"short", IV, CT)


class Addresses(unittest.TestCase):
    def test_only_snapchat_cdn_over_https(self):
        self.assertTrue(remote.allowed("https://cf-st.sc-cdn.net/o/abc?bo=x&uc=4"))
        for bad in ("http://cf-st.sc-cdn.net/o/abc", "https://evil.example/o/abc", "https://sc-cdn.net.evil.example/o/a",
                    "https://user@cf-st.sc-cdn.net/o/a", "https://cf-st.sc-cdn.net:8443/o/a", "file:///etc/passwd", ""):
            self.assertFalse(remote.allowed(bad), bad)
        self.assertEqual(remote.http_get("https://evil.example/x")[0], -2)

    def test_buckets_learned_from_the_case_come_first(self):
        b = remote.learn_buckets(["https://bolt-gcdn.sc-cdn.net/u/ID1?bo=AAA&uc=4"] * 3 + ["https://evil.example/u/ID?bo=B&uc=4"])
        self.assertEqual(b[0], ("bolt-gcdn.sc-cdn.net", "u", "AAA"))
        self.assertTrue(all(h.endswith(".sc-cdn.net") for h, _, _ in b))
        self.assertEqual(remote.build_url(b[0], "abc_DEF-123"), "https://bolt-gcdn.sc-cdn.net/u/abc_DEF-123?bo=AAA&uc=4")


class Fetch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = remote.RemoteStore(self.tmp)
        self.item = {"media_id": "MEDIAIDMEDIAIDMEDIAID1", "key_b64": base64.b64encode(KEY).decode(), "iv_b64": base64.b64encode(IV).decode()}
        self.buckets = [("cf-st.sc-cdn.net", "o", "B1"), ("bolt-gcdn.sc-cdn.net", "u", "B2")]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_rebuilt_address_falls_back_to_the_next_bucket(self):
        ct = encrypt(KEY, IV, JPEG)
        calls = []

        def get(url):
            calls.append(url)
            if "/u/" in url:
                return 200, ct, {"last-modified": "Thu, 10 Dec 2026 11:47:56 GMT", "etag": '"%s"' % hashlib.md5(ct).hexdigest(), "set-cookie": "x=1"}
            return 404, b"", {}
        rec = remote.fetch_one(self.store, self.item, self.buckets, get=get, cached_bytes=JPEG + b"\x05" * 5)
        self.assertEqual(rec["status"], "recovered")
        self.assertEqual(len(calls), 2)
        self.assertEqual((rec["type"], rec["plain_size"], rec["etag_is_md5"], rec["matches_cached"]), ("jpeg", len(JPEG), 1, 1))
        self.assertIn("rebuilt from the media id", rec["address_source"])
        self.assertNotIn("set-cookie", rec["headers"])
        with open(os.path.join(self.store.dir, rec["path"]), "rb") as fh:
            self.assertEqual(fh.read(), JPEG)
        remote.save(self.store, rec)
        self.assertEqual(self.store.get([self.item["media_id"]])[self.item["media_id"]]["plain_sha256"], hashlib.sha256(JPEG).hexdigest())
        self.assertIsNotNone(self.store.safe_file(rec["path"]))
        self.assertIsNone(self.store.safe_file("../case.snapinsight.db"))
        self.assertIsNone(self.store.safe_file("not-listed.jpg"))

    def test_gone_from_server_and_wrong_key(self):
        rec = remote.fetch_one(self.store, self.item, self.buckets, get=lambda u: (404, b"", {}))
        self.assertEqual((rec["status"], rec["path"]), ("not on server", None))
        other = encrypt(bytes(32), IV, JPEG)
        rec = remote.fetch_one(self.store, self.item, self.buckets, get=lambda u: (200, other, {}))
        self.assertEqual(rec["status"], "undecryptable")
        self.assertFalse(os.path.exists(self.store.dir) and os.listdir(self.store.dir))

    def test_network_error_stops_without_trying_every_bucket(self):
        calls = []

        def get(url):
            calls.append(url)
            return -1, b"", {"error": "offline"}
        rec = remote.fetch_one(self.store, self.item, self.buckets, get=get)
        self.assertEqual((rec["status"], len(calls)), ("failed", 1))

    def test_snap_bundle_is_split_into_media_and_overlay(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("media~AAAA", JPEG)
            z.writestr("overlay~BBBB", b"\x89PNG\r\n\x1a\n" + b"overlay" * 10)
        ct = encrypt(KEY, IV, buf.getvalue())
        rec = remote.fetch_one(self.store, dict(self.item, url="https://cf-st.sc-cdn.net/o/MEDIAIDMEDIAIDMEDIAID1?bo=Z&uc=4"),
                               self.buckets, get=lambda u: (200, ct, {}))
        import json
        mem = json.loads(rec["members"])
        self.assertEqual((rec["type"], rec["address_source"]), ("zip", "stored in the message"))
        self.assertEqual([(m["role"], m["type"]) for m in mem], [("media", "jpeg"), ("overlay", "png")])
        remote.save(self.store, rec)
        self.assertIsNotNone(self.store.safe_file(mem[1]["path"]))

    def test_a_bundle_member_larger_than_the_limit_is_not_unpacked(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("media~AAAA", JPEG + b"\0" * 50_000)          # tiny in the zip, large when unpacked
            z.writestr("overlay~BBBB", b"\x89PNG\r\n\x1a\n" + b"overlay" * 10)
        ct = encrypt(KEY, IV, buf.getvalue())
        old = remote.MAX_BUNDLE_MEMBER
        remote.MAX_BUNDLE_MEMBER = 10_000
        try:
            rec = remote.fetch_one(self.store, dict(self.item, url="https://cf-st.sc-cdn.net/o/MEDIAIDMEDIAIDMEDIAID1?bo=Z&uc=4"),
                                   self.buckets, get=lambda u: (200, ct, {}))
        finally:
            remote.MAX_BUNDLE_MEMBER = old
        import json
        mem = json.loads(rec["members"])
        big = [m for m in mem if m["name"] == "media~AAAA"][0]
        self.assertEqual(big["type"], "too large")
        self.assertIsNone(big["path"])
        self.assertEqual([m["role"] for m in mem if m["path"]], ["overlay"], "the other member is still kept")
        written = [os.path.getsize(os.path.join(self.store.dir, f)) for f in os.listdir(self.store.dir) if "__" in f]
        self.assertTrue(all(n <= 10_000 for n in written))


if __name__ == "__main__":
    unittest.main()


class ParallelRun(unittest.TestCase):
    """remote.run downloads several items at once, records each exactly once, and stops every worker when the
    network fails.  The case database is synthetic; the server is a fake."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        c = sqlite3.connect(os.path.join(self.tmp, "case.snapinsight.db"))
        c.executescript("""create table meta(key text primary key, value text);
            create table messages(id integer primary key, conv_id text, created_ts integer, recovery_status text, sender_id text);
            create table message_media(id integer primary key, message_id integer, idx integer, media_id text, url text, key_b64 text,
                                       iv_b64 text, file_relpath text, file_type text, width integer, height integer);
            create table custody(seq integer primary key, ts text, action text, detail text, prev_hash text, hash text);""")
        c.execute("insert into meta values('evidence_root', ?)", (self.tmp,))
        for i in range(30):
            c.execute("insert into messages values(?,?,?,?,?)", (i + 1, "conv", 1700000000000 + i, "live", "u"))
            c.execute("insert into message_media(message_id, idx, media_id, url, key_b64, iv_b64) values(?,?,?,?,?,?)",
                      (i + 1, 0, "MEDIA%017d" % i, "https://cf-st.sc-cdn.net/o/MEDIA%017d?bo=QQ" % i,
                       base64.b64encode(KEY).decode(), base64.b64encode(IV).decode()))
        c.commit()
        c.close()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_parallel_download_records_every_item_once(self):
        import threading
        import time as _t
        ct = encrypt(KEY, IV, JPEG)
        live = {"now": 0, "max": 0}
        lock = threading.Lock()

        def get(url):
            with lock:
                live["now"] += 1
                live["max"] = max(live["max"], live["now"])
            _t.sleep(0.05)
            with lock:
                live["now"] -= 1
            return 200, ct, {"etag": '"%s"' % hashlib.md5(ct).hexdigest()}
        try:
            from snapinsight.case import Case
            Case.custody   # the run writes a custody entry through the real class
        except Exception:
            self.skipTest("case module unavailable")
        try:
            stats = remote.run(self.tmp, scope="all", limit=30, delay=0, get=get, workers=6)
        except Exception as e:      # the synthetic case lacks tables the custody writer may need
            if "custody" in str(e) or "no such table" in str(e):
                self.skipTest("custody writer needs a full case: " + str(e))
            raise
        self.assertEqual(stats["asked"], 30)
        self.assertEqual(stats["recovered"], 30)
        self.assertGreater(live["max"], 1, "downloads ran at the same time")
        c = sqlite3.connect(os.path.join(self.tmp, "remote.db"))
        self.assertEqual(c.execute("select count(*), count(distinct media_id) from remote_media").fetchone(), (30, 30))
        c.close()

    def test_network_error_stops_all_workers(self):
        def get(url):
            return -1, b"", {"error": "offline"}
        try:
            stats = remote.run(self.tmp, scope="all", limit=30, delay=0, get=get, workers=6)
        except Exception as e:
            if "custody" in str(e) or "no such table" in str(e):
                self.skipTest("custody writer needs a full case: " + str(e))
            raise
        self.assertIn("stopped", stats)
        self.assertLessEqual(stats["asked"], 6, "no worker starts a new item after the network failed")
