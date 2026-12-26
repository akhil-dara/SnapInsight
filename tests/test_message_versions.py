"""A deleted message whose row passed through several states is one recovered message, not one for each state.

The app writes a sent message first as SENDING with the phone's own time, then again as COMMITTED with the number and
time the server gave it, and on deletion replaces its content with an empty status record.  The earlier copies of the
row stay in the write-ahead log.  They are the same message: it is shown once, with every copy named."""
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
_spec = importlib.util.spec_from_file_location("demo_case", os.path.join(os.path.dirname(HERE), "tools", "demo_case.py"))
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)
fv, fl = demo.fv, demo.fl

from snapinsight import ingest  # noqa: E402

CONV, ME, THEM = "5f0d3c1e-8a52-4b7e-9c11-2d6f7a8b9c10", "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d", "9f8e7d6c-5b4a-4c3d-8e2f-1a0b9c8d7e6f"
T = 1_722_115_103_912


def content(payload_type, payload, created, server_id=None, sender=ME):
    return ((fv(1, server_id) if server_id else b"") + fl(2, fl(1, uuid.UUID(sender).bytes))
            + fl(4, fv(2, payload_type) + fl(4, payload)) + fl(6, fv(1, created)))


def text(words, created, server_id=None):
    return content(1, fl(2, fl(1, words.encode())), created, server_id)


TOMBSTONE = content(6, fl(8, b""), T, 14)
ROW = "insert into conversation_message(client_conversation_id, client_message_id, server_message_id, message_content, message_state_type, " \
      "creation_timestamp, read_timestamp, is_saved, content_type, sender_id) values(?,?,?,?,?,?,?,?,?,?)"


def imported(tmp, steps):
    """A case from an arroyo.db in which message 101 went through ``steps``, each one a committed write of its row."""
    root = os.path.join(tmp, "ev", "com.snapchat.android")
    os.makedirs(os.path.join(root, "databases"))
    work = os.path.join(tmp, "arroyo.db")
    con = sqlite3.connect(work)
    con.execute("pragma journal_mode=wal")
    con.execute("pragma wal_autocheckpoint=0")
    con.executescript(demo.ARROYO_SCHEMA)
    meta = fl(3, fl(1, fl(1, uuid.UUID(ME).bytes))) + fl(3, fl(1, fl(1, uuid.UUID(THEM).bytes)))
    con.execute("insert into conversation values(?,?,?,?,?,?,?,?)", (CONV, meta, "COMMITTED", T - 3_600_000, 1, 0, None, 0))
    for n in range(1, 25):                       # other messages of the chat, so the table is more than one row
        con.execute(ROW, (CONV, n, n, text(f"earlier line {n}", T - 600_000 + n * 1000, n), "COMMITTED", T - 600_000 + n * 1000, 0, 0, 1, THEM))
    con.commit()
    con.execute("pragma wal_checkpoint(truncate)")
    first = True
    for server_id, blob, state, created, ctype in steps:
        if first:
            con.execute(ROW, (CONV, 101, server_id, blob, state, created, 0, 0, ctype, ME))
            first = False
        else:
            con.execute("update conversation_message set server_message_id=?, message_content=?, message_state_type=?, creation_timestamp=?, "
                        "content_type=? where client_conversation_id=? and client_message_id=101", (server_id, blob, state, created, ctype, CONV))
        con.commit()
    for suffix in ("", "-wal"):
        shutil.copyfile(work + suffix, os.path.join(root, "databases", "arroyo.db" + suffix))
    con.close()
    case_dir = os.path.join(tmp, "case")
    ingest.run(os.path.join(tmp, "ev"), case_dir, logger=lambda s: None, stages=["messaging"])
    db = sqlite3.connect(os.path.join(case_dir, "case.snapinsight.db"))
    db.row_factory = sqlite3.Row
    rows = [dict(r) for r in db.execute("select * from messages where client_message_id=101 order by recovery_status, created_ts")]
    db.close()
    return rows


class Versions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="versions_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_message_deleted_after_sending_is_recovered_once_with_both_copies_named(self):
        words = "Here is a line that will be deleted in a minute."
        rows = imported(self.tmp, [(None, text(words, T + 263), "SENDING", T + 263, 1),
                                   (14, text(words, T, 14), "COMMITTED", T, 1),
                                   (14, TOMBSTONE, "COMMITTED", T, 6)])
        earlier = [r for r in rows if r["recovery_status"] == "earlier-version"]
        self.assertEqual([r["recovery_status"] for r in rows].count("live"), 1)
        self.assertEqual(len(earlier), 1, "the same words in two states are one message")
        r = earlier[0]
        self.assertEqual((r["text"], r["server_message_id"], r["state"], r["created_ts"]), (words, 14, "COMMITTED", T),
                         "the copy the server acknowledged stands for the message")
        rec = json.loads(r["details"])["recovery"]
        self.assertEqual(rec["copies"], 2)
        self.assertEqual(sorted(c["state"] for c in rec["states"]), ["COMMITTED", "SENDING"])
        self.assertTrue(all("WAL frame" in c["location"] for c in rec["states"]))
        self.assertEqual(sorted(c["created_ts"] for c in rec["states"]), [T, T + 263])

    def test_copies_with_different_words_stay_separate(self):
        rows = imported(self.tmp, [(14, text("the first wording", T, 14), "COMMITTED", T, 1),
                                   (14, text("the second wording", T, 14), "COMMITTED", T, 1),
                                   (14, TOMBSTONE, "COMMITTED", T, 6)])
        self.assertEqual(sorted(r["text"] for r in rows if r["recovery_status"] == "earlier-version"), ["the first wording", "the second wording"])


if __name__ == "__main__":
    unittest.main()
