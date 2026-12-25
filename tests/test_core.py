"""Unit tests on synthetic fixtures only (no real user data).

Run:  python -m unittest discover -s tests -v
"""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from snapinsight import proto  # noqa: E402
from snapinsight.case import Case  # noqa: E402
from snapinsight.parsers.messaging import decode_message  # noqa: E402
from snapinsight.parsers.people import birthday  # noqa: E402
from snapinsight.sqlite_forensics import RecordCarver, open_copy, parse_record  # noqa: E402


# --- tiny protobuf encoder for fixtures --------------------------------------
def _v(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def fv(num, val):
    return _v(num << 3) + _v(val)


def fl(num, payload: bytes):
    return _v(num << 3 | 2) + _v(len(payload)) + payload


def _read(p):
    with open(p, "rb") as fh:
        return fh.read()


OWNER = uuid.UUID("0f0f0f0f-1234-4abc-9def-000000000001")
FRIEND = uuid.UUID("11111111-2222-3333-4444-555555555555")
CONV = uuid.UUID("99999999-8888-7777-6666-555555555555")


def chat_message(text: str, sender=OWNER, saved=False, seen=(), created=1700000000000):
    meta = fv(1, created) + b"".join(fl(4, fl(1, u.bytes)) for u in seen)
    if saved:
        meta += fl(6, fl(1, sender.bytes))
    return (fv(1, 42) + fl(2, fl(1, sender.bytes)) + fl(3, fl(1, fl(1, fl(1, CONV.bytes))))
            + fl(4, fv(2, 1) + fl(4, fl(2, fl(1, text.encode())))) + fl(6, meta))


def snap_message(media_id="AbCdEfGhIjKlMnOpQrStU", created=1700000001000):
    key, iv = os.urandom(32), os.urandom(16)
    # the caption is one of the short words that are valid protobuf by accident
    media = fl(5, fl(1, fl(2, fl(1, b"HAHA")))) + fl(1, fl(1, fl(19, fl(1, key) + fl(2, iv)) + fl(5, fv(1, 1080) + fv(2, 1920))))
    refs = fl(5, fl(1, fl(2, f"https://cf-st.sc-cdn.net/o/{media_id}?x=1".encode()) + fl(3, fl(2, fl(2, media_id.encode())))))
    # real layout: payload at 4.4.11, remote media references at 4.5
    return fl(2, fl(1, FRIEND.bytes)) + fl(4, fl(4, fl(11, media)) + refs) + fl(6, fv(1, created)), key, iv


class ProtoTests(unittest.TestCase):
    def test_roundtrip_paths(self):
        f = proto.decode(chat_message("hello world"))
        self.assertEqual(proto.get_text(f, (4, 4, 2, 1)), "hello world")
        self.assertEqual(proto.get_uuid(f, (2, 1)), str(OWNER))
        self.assertEqual(proto.get_int(f, (6, 1)), 1700000000000)

    def test_garbage_returns_none(self):
        self.assertIsNone(proto.decode(b"\xff\xff\xff"))
        self.assertIsNone(proto.decode(b"\x0a\x10abc"))  # length exceeds buffer

    def test_tree_is_json_safe(self):
        import json
        json.dumps(proto.to_tree(proto.decode(chat_message("x"))))


class MessageDecodeTests(unittest.TestCase):
    def test_chat(self):
        d = decode_message(chat_message("hi", saved=True, seen=[OWNER, FRIEND]), str(OWNER))
        self.assertEqual(d["kind"], "text")
        self.assertEqual(d["text"], "hi")
        self.assertEqual(d["lists"]["saved_by"], [str(OWNER)])
        self.assertEqual(set(d["lists"]["seen_by"]), {str(OWNER), str(FRIEND)})

    def test_snap_media_key_and_id(self):
        blob, key, iv = snap_message()
        d = decode_message(blob, str(OWNER))
        self.assertEqual(d["kind"], "snap")
        self.assertEqual(len(d["media"]), 1)
        m = d["media"][0]
        self.assertEqual(m["media_id"], "AbCdEfGhIjKlMnOpQrStU")
        self.assertEqual(m["key_b64"], proto.b64(key))
        self.assertEqual(m["iv_b64"], proto.b64(iv))
        self.assertEqual((m["width"], m["height"]), (1080, 1920))


class CarverTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        con = sqlite3.connect(self.db)
        con.execute("pragma journal_mode=wal")
        con.execute("pragma secure_delete=off")
        con.execute("create table msg(cid text not null, mid integer not null, body text, primary key(cid, mid))")
        for i in range(400):
            con.execute("insert into msg values(?,?,?)", ("c1", i, f"message number {i} " + "x" * 40))
        con.commit()
        con.execute("pragma wal_checkpoint(TRUNCATE)")
        con.execute("delete from msg where mid % 10 = 3")          # 40 deletions after checkpoint
        con.execute("update msg set body='edited' where mid = 5")   # one edit
        con.commit()
        # keep the WAL: copy files while the connection is still open
        self.snap = os.path.join(self.dir, "snap")
        os.makedirs(self.snap)
        for suf in ("", "-wal", "-shm"):
            if os.path.exists(self.db + suf):
                shutil.copyfile(self.db + suf, os.path.join(self.snap, "t.db" + suf))
        con.close()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_recovers_deleted_and_superseded(self):
        src = os.path.join(self.snap, "t.db")
        with open_copy(src) as con:
            self.assertEqual(con.execute("select count(*) from msg").fetchone()[0], 360)
            rows = RecordCarver(src).carve(con)
        deleted = {r.values[1] for r in rows if r.status == "deleted"}
        superseded = [r for r in rows if r.status == "superseded"]
        self.assertTrue({i for i in range(400) if i % 10 == 3} <= deleted, sorted(deleted)[:10])
        self.assertTrue(any(r.values[1] == 5 and r.values[2].startswith("message number 5") for r in superseded))

    def test_source_never_modified(self):
        src = os.path.join(self.snap, "t.db")
        before = {f: _read(os.path.join(self.snap, f)) for f in os.listdir(self.snap)}
        with open_copy(src) as con:
            RecordCarver(src).carve(con)
        after = {f: _read(os.path.join(self.snap, f)) for f in os.listdir(self.snap)}
        self.assertEqual(before, after)

    def test_parse_record(self):
        # header: size 3, types int8(1), text len 2 -> (2*2+13)=17
        self.assertEqual(parse_record(bytes([3, 1, 17, 7]) + b"hi"), [7, "hi"])


class MiscTests(unittest.TestCase):
    def test_birthday(self):
        self.assertEqual(birthday((6 << 32) | 6), "06 Jun")
        self.assertEqual(birthday((2 << 32) | 16), "16 Feb")
        self.assertIsNone(birthday(0))

    def test_custody_chain(self):
        d = tempfile.mkdtemp()
        try:
            c = Case(os.path.join(d, "c.db"))
            c.custody("a", {"x": 1})
            c.custody("b", "y")
            self.assertTrue(c.verify_custody())
            c.db.execute("update custody set detail='tampered' where seq=1")
            self.assertFalse(c.verify_custody())
            c.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
