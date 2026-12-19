"""Hardening tests for the carver (sqlite_forensics), messaging stage and proto decoder against
crafted evidence.  Only tiny synthetic databases built in a temp dir; no real evidence."""
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import time
import tracemalloc
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight import proto  # noqa: E402
from snapinsight.case import Case  # noqa: E402
from snapinsight.ingest import Context  # noqa: E402
from snapinsight.parsers import messaging  # noqa: E402
from snapinsight.sqlite_forensics import RecordCarver, _default_value, open_copy, read_header  # noqa: E402

BUDGET = 3.0


def fl(num, payload: bytes):
    def v(n):
        out = bytearray()
        while n > 0x7F:
            out.append((n & 0x7F) | 0x80)
            n >>= 7
        out.append(n)
        return bytes(out)
    return v(num << 3 | 2) + v(len(payload)) + payload


def fv(num, val):
    def v(n):
        out = bytearray()
        while n > 0x7F:
            out.append((n & 0x7F) | 0x80)
            n >>= 7
        out.append(n)
        return bytes(out)
    return v(num << 3) + v(val)


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hardening_carver_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def p(self, name):
        return os.path.join(self.tmp, name)

    def carve(self, path, **kw):
        t = time.time()
        carver = RecordCarver(path)
        with open_copy(path, self.tmp) as con:
            rows = carver.carve(con, **kw)
        return rows, time.time() - t


# --------------------------------------------------------------------------------------------
class DefaultLiteralAndHeader(TmpCase):
    def test_huge_default_literal_is_skipped(self):
        self.assertIsNone(_default_value("1" * 5000))
        self.assertEqual(_default_value("42"), 42)
        path = self.p("d.db")
        con = sqlite3.connect(path)
        con.execute("create table t(id integer primary key, a text, b integer default %s)" % ("7" * 5000))
        con.executemany("insert into t(a) values(?)", [("row%d" % i,) for i in range(5)])
        con.commit()
        con.execute("delete from t where id=3")
        con.commit()
        con.close()
        rows, _ = self.carve(path)                       # must not raise
        self.assertIsInstance(rows, list)

    def test_short_file_and_bad_page_size(self):
        short = self.p("short.db")
        with open(short, "wb") as fh:
            fh.write(b"SQLite format 3\x00" + b"\x00" * 20)
        mem = sqlite3.connect(":memory:")
        self.assertEqual(RecordCarver(short).carve(mem), [])
        good = self.p("good.db")
        con = sqlite3.connect(good)
        con.execute("create table t(a)")
        con.commit()
        con.close()
        blob = bytearray(open(good, "rb").read())
        blob[16:18] = struct.pack(">H", 3)               # not a power of two
        bad = self.p("bad.db")
        with open(bad, "wb") as fh:
            fh.write(blob)
        self.assertEqual(RecordCarver(bad).carve(mem), [])
        read_header(bytes(blob))                         # must not raise either


# --------------------------------------------------------------------------------------------
class OverflowChainCost(TmpCase):
    PAGES = 800                                          # < one freelist trunk's worth of leaves
    CELLS = 1700

    def build(self):
        path = self.p("ovf.db")
        U = 4096
        per = U - 4
        minl = (U - 12) * 32 // 255 - 23
        payload = minl + per * self.PAGES                # (P - M) % per == 0 -> local part = M
        blob = b"\xab" * (payload - 5)                   # record header = 5 bytes
        con = sqlite3.connect(path)
        con.execute("pragma page_size=4096")
        con.execute("create table pad(a)")
        con.execute("insert into pad values(1)")
        con.execute("create table u(id integer primary key, b blob)")
        con.execute("insert into u values(1, ?)", (blob,))
        con.commit()
        con.execute("drop table pad")                    # its page becomes the freelist trunk
        con.execute("drop table u")                      # root + chain become freelist leaves, content intact
        con.commit()
        con.close()
        data = bytearray(open(path, "rb").read())
        root = None
        for n in range(1, len(data) // U):
            pg = data[n * U:(n + 1) * U]
            if pg[0] == 0x0D and struct.unpack(">H", pg[3:5])[0] == 1:
                root = n
        self.assertIsNotNone(root)
        pg = data[root * U:(root + 1) * U]
        cell = struct.unpack(">H", pg[8:10])[0]
        self.assertGreater((cell - 8) // 2, self.CELLS)
        pg[3:5] = struct.pack(">H", self.CELLS)
        for i in range(self.CELLS):                      # every pointer aims at the same cell
            pg[8 + 2 * i:10 + 2 * i] = struct.pack(">H", cell)
        data[root * U:(root + 1) * U] = pg
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def test_many_cells_one_chain_is_not_cells_times_chain(self):
        path = self.build()
        rows, dt = self.carve(path)
        self.assertLess(dt, BUDGET)


# --------------------------------------------------------------------------------------------
class FreeSpaceScanCost(TmpCase):
    def test_many_freed_records_in_one_page(self):
        path = self.p("free.db")
        con = sqlite3.connect(path)
        con.execute("pragma page_size=65536")
        con.execute("create table t(id integer primary key, a text, b text, c integer, d integer)")
        con.executemany("insert into t(a,b,c,d) values(?,?,?,?)",
                        [("x%d" % (i % 7), "y", i, 1000 + i) for i in range(60000)])
        con.commit()
        con.execute("delete from t where id%2=0")
        con.commit()
        con.close()
        rows, dt = self.carve(path)
        self.assertGreater(len(rows), 10000)             # recovery itself is unchanged
        self.assertLess(dt, FreeSpaceScanCost.LIMIT)

    LIMIT = 4.0


# --------------------------------------------------------------------------------------------
class _FailingLive:
    """Connection proxy whose live-row queries fail (a table that cannot be read)."""

    def __init__(self, con):
        self.con = con

    def execute(self, sql, *a):
        if sql.lstrip().lower().startswith("select rowid"):
            raise sqlite3.OperationalError("simulated")
        return self.con.execute(sql, *a)

    def __getattr__(self, n):
        return getattr(self.con, n)


class IdentifiersAndLiveFailure(TmpCase):
    def _deleted_db(self, table, col):
        path = self.p("q.db")
        con = sqlite3.connect(path)
        q = lambda s: '"' + s.replace('"', '""') + '"'
        con.execute("create table %s(id integer primary key, %s text, n integer, note text)" % (q(table), q(col)))
        con.executemany("insert into %s(%s, n, note) values(?,?,?)" % (q(table), q(col)),
                        [("value-%d" % i, 1700000000 + i, "keep-this-note-%d" % i) for i in range(6)])
        con.commit()
        con.execute("delete from %s where id=6" % q(table))
        con.commit()
        con.close()
        return path

    def test_quotes_in_identifiers(self):
        path = self._deleted_db('we"ird', 'a"b')
        rows, _ = self.carve(path)
        self.assertEqual([(r.table, r.rowid, r.status) for r in rows], [('we"ird', 6, "deleted")])

    def test_failed_live_query_is_not_deleted(self):
        path = self._deleted_db("plain", "val")
        carver = RecordCarver(path)
        with open_copy(path, self.tmp) as con:
            rows = carver.carve(_FailingLive(con))
        self.assertTrue(rows)
        self.assertNotIn("deleted", {r.status for r in rows})
        self.assertNotIn("superseded", {r.status for r in rows})


# --------------------------------------------------------------------------------------------
class TempCopyCleanup(TmpCase):
    def _leftovers(self, work):
        return [x for x in os.listdir(work) if x.startswith("snapinsight_")]

    def test_directory_sidecar(self):
        src = self.p("x.db")
        con = sqlite3.connect(src)
        con.execute("create table t(a)")
        con.execute("insert into t values(1)")
        con.commit()
        con.close()
        os.mkdir(src + "-wal")
        work = self.p("work")
        os.mkdir(work)
        try:
            with open_copy(src, work) as c:
                self.assertEqual(c.execute("select count(*) from t").fetchone()[0], 1)
        finally:
            self.assertEqual(self._leftovers(work), [])

    def test_failure_in_enter_cleans_up(self):
        work = self.p("work2")
        os.mkdir(work)
        with self.assertRaises(OSError):
            with open_copy(self.p("missing.db"), work):
                pass
        self.assertEqual(self._leftovers(work), [])


# --------------------------------------------------------------------------------------------
class ProtoDecodeTypes(unittest.TestCase):
    def test_non_bytes_is_none_and_allocates_nothing(self):
        tracemalloc.start()
        try:
            self.assertIsNone(proto.decode(100_000_000))
            self.assertIsNone(proto.decode("text"))
            self.assertIsNone(proto.decode(3.5))
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 10_000_000)

    def test_bytes_like_still_decode(self):
        raw = fv(1, 5)
        for x in (raw, bytearray(raw), memoryview(raw)):
            f = proto.decode(x)
            self.assertEqual(proto.get_int(f, (1,)), 5)
        self.assertIsNone(proto.decode(None))


# --------------------------------------------------------------------------------------------
OWNER = uuid.UUID("0f0f0f0f-1234-4abc-9def-000000000001")
FRIEND = uuid.UUID("11111111-2222-3333-4444-555555555555")
CONV = uuid.UUID("99999999-8888-7777-6666-555555555555")


def msg(text="hello", meta=b"", payload=None, refs=b""):
    body = payload if payload is not None else fl(2, fl(1, text.encode()))
    return (fv(1, 42) + fl(2, fl(1, FRIEND.bytes)) + fl(3, fl(1, fl(1, fl(1, CONV.bytes))))
            + fl(4, fv(2, 1) + fl(4, body) + refs) + fl(6, fv(1, 1700000000000) + meta))


class Decode(unittest.TestCase):
    def test_map_place_is_length_capped(self):
        evil = "1" * 30000
        share = fl(5, fl(1, fl(1, b"story") + fl(2, b"IMAGE") + fl(3, evil.encode())))
        t = time.time()
        d = messaging.decode_message(msg(payload=share), None)
        self.assertLess(time.time() - t, 1.0)
        self.assertEqual(d["details"]["share"]["type"], "map")
        self.assertIsNone(d["details"]["share"]["lat"])

    def test_map_place_still_parsed(self):
        share = fl(5, fl(1, fl(1, b"story") + fl(2, b"IMAGE") + fl(3, b"abc-12.5,-7.25,3")))
        d = messaging.decode_message(msg(payload=share), None)
        self.assertEqual((d["details"]["share"]["lat"], d["details"]["share"]["lon"]), (12.5, -7.25))

    def test_media_id_trailing_newline(self):
        def ids(media_id):
            refs = fl(5, fl(1, fl(3, fl(2, fl(2, media_id.encode())))))
            return [m["media_id"] for m in messaging.decode_message(msg(refs=refs), None)["media"]]
        self.assertEqual(ids("B" * 21), ["B" * 21])
        self.assertEqual(ids("B" * 21 + "\n"), [])

    def test_bundle_size_clamped(self):
        def size(n):
            meta = fl(19, fv(2, 0) + fv(3, n))
            return messaging.decode_message(msg(meta=meta), None).get("bundle_size")
        self.assertEqual(size(5), 5)
        self.assertEqual(size(1000), 1000)
        self.assertIsNone(size(1001))
        self.assertIsNone(size(0))
        self.assertIsNone(size(4_000_000_000))


# --------------------------------------------------------------------------------------------
ARROYO = """
  create table required_values(key text primary key, value text not null);
  create table key_values(key text primary key, value text);
  create table conversation(client_conversation_id text primary key not null, conversation_metadata blob not null,
    send_state_type text not null, creation_timestamp integer, conversation_version integer not null default 0,
    sync_watermark integer not null default 0, tombstoned_at_timestamp integer, source_page integer not null default 0);
  create table feed_entry(client_conversation_id text primary key not null, conversation_title text,
    conversation_type integer not null, display_timestamp integer, streak_count integer, latest_expired_streak_count integer);
  create table conversation_message(client_conversation_id text not null, client_message_id integer not null,
    server_message_id integer, message_content blob not null, message_state_type text not null,
    creation_timestamp integer not null, read_timestamp integer not null, is_saved integer not null,
    content_type integer not null, sender_id text, quoted_server_message_id integer, bundle_id text,
    content_read_release_policy integer not null default 0,
    primary key(client_conversation_id, client_message_id));
"""


class MessagingStage(TmpCase):
    def run_stage(self, contents, patch_carver=None):
        root = self.p("root")
        os.makedirs(os.path.join(root, "databases"))
        a = sqlite3.connect(os.path.join(root, "databases", "arroyo.db"))
        a.executescript(ARROYO)
        a.execute("insert into required_values values('USERID', ?)", (str(OWNER),))
        meta = fl(1, fl(1, CONV.bytes))
        a.execute("insert into conversation values(?,?,?,?,?,?,?,?)", (str(CONV), meta, "COMMITTED", 1, 1, 0, None, 0))
        a.execute("insert into feed_entry values(?,?,?,?,?,?)", (str(CONV), None, 0, 1, 0, 0))
        for i, content in enumerate(contents, 1):
            a.execute("insert into conversation_message values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (str(CONV), i, i, content, "COMMITTED", 1700000000000 + i, 0, 0, 1, str(FRIEND), None, None, 0))
        a.commit()
        a.close()
        case = Case(self.p("case.db"))
        logs = []
        ctx = Context(root, case, {}, logs.append)
        old = messaging.RecordCarver
        try:
            if patch_carver:
                messaging.RecordCarver = patch_carver
            stats = messaging.parse(ctx)
        finally:
            messaging.RecordCarver = old
        texts = [r[0] for r in case.db.execute("select text from messages order by client_message_id")]
        return stats, texts, logs

    def test_carver_failure_does_not_abort_stage(self):
        class Boom:
            def __init__(self, path):
                raise RuntimeError("boom")

            @staticmethod
            def confidence(o):
                return "high"
        stats, texts, logs = self.run_stage([msg("one"), msg("two")], Boom)
        self.assertEqual(texts, ["one", "two"])
        self.assertTrue(any("boom" in x or "carv" in x.lower() for x in logs))

    def test_non_bytes_content_row_is_skipped(self):
        stats, texts, _ = self.run_stage([msg("one"), "just text", 12345, msg("four")])
        self.assertEqual(texts, ["one", "four"])


if __name__ == "__main__":
    unittest.main()
