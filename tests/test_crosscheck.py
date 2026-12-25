"""Every case checks the decoding again: Snapchat fills columns of its message table from the same encoded block that
SnapInsight decodes, so each live message carries Snapchat's own answer to compare with."""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_core import CONV, FRIEND, OWNER, chat_message, fl, fv, snap_message  # noqa: E402
from test_e2e import build_tree  # noqa: E402

from snapinsight import crosscheck, ingest  # noqa: E402
from snapinsight.parsers.messaging import decode_message  # noqa: E402
from snapinsight.report import write_report  # noqa: E402
from snapinsight.server.app import Api  # noqa: E402

TABLE = """create table conversation_message(client_conversation_id text not null, client_message_id integer not null,
    server_message_id integer, message_content blob not null, message_state_type text not null,
    creation_timestamp integer not null,
    read_timestamp integer not null, -- timestamp when the message is first marked read by any participants
    quoted_server_message_id integer, -- nullable if message is not a reply to another message
    bundle_id text, -- nullable. If the message is part of a message bundle
    is_saved integer not null, -- bool. set to true iff message_content.metadata().saved_by_size() > 0
    is_viewed_by_user integer not null, -- bool. set to true iff message.content.metadata().read_by() contains current user
    content_type integer not null, -- type of the content as defined in message.content.contents().content_type()
    content_read_release_policy integer not null default 0,
    sender_id text, -- message.content.sender_id()
    primary key(client_conversation_id, client_message_id))"""
COLUMNS = ("client_conversation_id client_message_id server_message_id message_content message_state_type creation_timestamp read_timestamp "
           "quoted_server_message_id bundle_id is_saved is_viewed_by_user content_type content_read_release_policy sender_id").split()


def row(mid, blob, kind, sender, created, read=0, saved=0, seen=0, reply=None):
    return dict(zip(COLUMNS, (str(CONV), mid, mid, blob, "COMMITTED", created, read, reply, None, saved, seen, kind, 0, str(sender))))


class Checks(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute(TABLE)
        self.check = crosscheck.Messages(self.con)

    def tearDown(self):
        self.con.close()

    def look(self, r):
        self.check.add(r, decode_message(r["message_content"], str(OWNER)), str(OWNER), f"row {r['client_message_id']}")
        return {c["id"]: c for c in self.check.result()["checks"]}

    def test_a_message_read_as_snapchat_reads_it_agrees_everywhere(self):
        got = self.look(row(1, chat_message("hello", FRIEND, created=1700000001000, seen=[OWNER]), 1, FRIEND, 1700000001000, seen=1))
        self.assertEqual({k: (c["agree"], c["differ"]) for k, c in got.items()},
                         {"sender": (1, 0), "type": (1, 0), "created": (1, 0), "seen": (1, 0), "saved": (1, 0)})

    def test_a_row_that_contradicts_the_block_is_named(self):
        self.look(row(1, chat_message("fine", FRIEND, created=1700000001000), 1, FRIEND, 1700000001000))
        got = self.look(row(2, chat_message("said to be saved", FRIEND, created=1700000002000), 1, OWNER, 1700000002000, saved=1))
        self.assertEqual((got["saved"]["agree"], got["saved"]["differ"], got["saved"]["rows"]), (1, 1, ["row 2"]))
        self.assertEqual((got["sender"]["agree"], got["sender"]["differ"], got["sender"]["rows"]), (1, 1, ["row 2"]))
        self.assertEqual(got["created"]["differ"], 0)

    def test_what_neither_side_holds_is_not_counted_as_agreement(self):
        got = self.look(row(1, chat_message("no reply, not read", FRIEND, created=1700000001000), 1, FRIEND, 1700000001000))
        self.assertNotIn("reply", got)
        self.assertNotIn("read", got)

    def test_a_reply_or_a_read_time_the_block_does_not_hold_is_reported(self):
        got = self.look(row(1, chat_message("x", FRIEND, created=1700000001000), 1, FRIEND, 1700000001000, read=1700000009000, reply=77))
        self.assertEqual((got["reply"]["agree"], got["reply"]["differ"]), (0, 1))
        self.assertEqual((got["read"]["agree"], got["read"]["differ"], got["read"]["only_column"]), (0, 0, 1),
                         "the column alone holds it, and the column is what the tool shows")

    def test_the_meaning_of_a_column_is_quoted_from_the_evidence(self):
        got = self.look(row(1, chat_message("x", FRIEND, created=1700000001000), 1, FRIEND, 1700000001000))
        self.assertEqual(got["saved"]["meaning"], "bool. set to true iff message_content.metadata().saved_by_size() > 0")
        self.assertEqual(got["created"]["meaning"], "")

    def test_a_snap_is_opened_when_someone_is_in_its_seen_by_list(self):
        blob = snap_message()[0]
        got = self.look(row(3, blob, 0, FRIEND, 1700000003000, read=0))
        self.assertIn("opened", got)
        self.assertEqual(got["opened"]["differ"] + got["opened"]["agree"], 1)

    def test_columns_an_older_app_version_lacks_are_left_out(self):
        con = sqlite3.connect(":memory:")
        con.execute("create table conversation_message(client_conversation_id text, client_message_id integer, message_content blob, creation_timestamp integer)")
        check = crosscheck.Messages(con)
        blob = chat_message("old", FRIEND, created=1700000001000)
        check.add({"message_content": blob, "creation_timestamp": 1700000001000}, decode_message(blob, str(OWNER)), str(OWNER), "row 1")
        self.assertEqual([c["id"] for c in check.result()["checks"]], ["created"])
        con.close()


class InACase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        evidence = build_tree(cls.tmp)
        db = sqlite3.connect(os.path.join(evidence, "databases", "arroyo.db"))
        db.execute("alter table conversation_message rename to before")
        db.execute(TABLE)
        for r in (row(1, chat_message("hello there", OWNER, created=1700000001000, seen=[FRIEND]), 1, OWNER, 1700000001000),
                  row(4, chat_message("tampered", FRIEND, created=1700000004000), 1, FRIEND, 1700000004000, saved=1)):
            db.execute(f"insert into conversation_message({','.join(COLUMNS)}) values({','.join('?' * len(COLUMNS))})", [r[c] for c in COLUMNS])
        db.execute("drop table before")
        db.commit()
        db.close()
        cls.path = ingest.run(evidence, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_the_evidence_page_and_the_report_show_the_result(self):
        api = Api(self.path)
        try:
            got = api.evidence({})["decoding"]
        finally:
            api.prov.close()
        messages = next(g for g in got if g["id"] == "messages")
        saved = next(c for c in messages["checks"] if c["id"] == "saved")
        self.assertEqual((messages["records"], saved["agree"], saved["differ"]), (2, 1, 1))
        self.assertRegex(saved["rows"][0], r"^databases/arroyo\.db:conversation_message:rowid=\d+$")
        out = write_report(self.path, os.path.join(self.tmp, "report.html"))
        html = open(out, encoding="utf-8").read()
        self.assertIn("Decoding checked against Snapchat", html)
        self.assertIn("saved_by_size() &gt; 0", html)


if __name__ == "__main__":
    unittest.main()
