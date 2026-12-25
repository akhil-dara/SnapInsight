"""End-to-end test on a synthetic com.snapchat.android tree (no real data).

Builds minimal arroyo.db / main.db / shared_prefs, runs the real ingest, and
checks: messages decoded, a deleted message recovered from the WAL, names
resolved, evidence untouched, custody chain intact, report renders.
"""
import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_core import CONV, FRIEND, OWNER, chat_message, fl, fv, snap_message  # noqa: E402

from snapinsight import ingest  # noqa: E402
from snapinsight.case import Case  # noqa: E402
from snapinsight.report import write_report  # noqa: E402


def build_tree(root):
    app = os.path.join(root, "data", "data", "com.snapchat.android")
    os.makedirs(os.path.join(app, "databases"))
    os.makedirs(os.path.join(app, "shared_prefs"))
    a = sqlite3.connect(os.path.join(app, "databases", "arroyo.db"))
    a.execute("pragma journal_mode=wal")
    a.executescript("""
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
      create table snap_download_status_info(client_conversation_id text, client_message_id integer,
        server_message_id integer, download_status integer, primary key(client_conversation_id, server_message_id));
    """)
    a.execute("insert into required_values values('USERID', ?)", (str(OWNER),))
    a.execute("insert into key_values values('LAST_LOGIN_TIMESTAMP_KEY', '1700000000000')")
    meta = fl(1, fl(1, CONV.bytes)) + fl(3, fl(1, fl(1, OWNER.bytes))) + fl(3, fl(1, fl(1, FRIEND.bytes)))
    a.execute("insert into conversation values(?,?,?,?,?,?,?,?)", (str(CONV), meta, "COMMITTED", 1699999999000, 1, 0, None, 0))
    a.execute("insert into feed_entry values(?,?,?,?,?,?)", (str(CONV), None, 0, 1700000005000, 3, 12))
    rows = [(1, chat_message("hello there", OWNER, seen=[FRIEND], created=1700000001000), 1, OWNER),
            (2, chat_message("this will be deleted", FRIEND, created=1700000002000), 1, FRIEND),
            (3, snap_message(created=1700000003000)[0], 0, FRIEND)]
    for mid, blob, ct, sender in rows:
        a.execute("insert into conversation_message values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (str(CONV), mid, mid, blob, "COMMITTED", 1700000000000 + mid * 1000, 0, 0, ct, str(sender), None, None, 0))
    a.commit()
    a.execute("pragma wal_checkpoint(TRUNCATE)")
    a.execute("delete from conversation_message where client_message_id=2")
    a.commit()
    # copy the files while the WAL still holds the pre-delete page
    m = sqlite3.connect(os.path.join(app, "databases", "main.db"))
    m.executescript("""
      create table CombinedUsername(_id integer primary key, originalUsername text, mutableUsername text, encodedUsername text);
      create table Friend(_id integer primary key, userId text, username text, combinedUsernameRowId integer, displayName text,
        friendLinkType integer, addedTimestamp integer, reverseAddedTimestamp integer, streakLength integer,
        streakExpiration integer, birthday integer, bitmojiAvatarId text, phone text);
      create table BestFriend(_id integer primary key, friendRowId integer);
      create table ExtendedBestFriend(_id integer primary key, friendRowId integer);
      create table FriendScore(_id integer primary key, friendRowId integer, score integer, lastUpdateTimestamp integer);
      create table FriendWhoAddedMe(_id integer primary key, userId text, addSource text);
      create table SuggestedFriend(_id integer primary key, userId text, suggestionReason text);
      create table RecentlyActiveFriend(_id integer primary key, userId text, active integer, lastUpdatedTimestampMs integer);
    """)
    m.execute("insert into CombinedUsername values(1,'owner_user','owner_user','')")
    m.execute("insert into CombinedUsername values(2,'old_name','new_name','')")
    m.execute("insert into Friend values(1,?,?,1,'Owner',0,0,0,0,0,?,null,null)", (str(OWNER), "owner_user", (6 << 32) | 6))
    m.execute("insert into Friend values(2,?,?,2,'Friend One',0,1690000000000,1690000001000,3,0,null,null,null)", (str(FRIEND), "new_name"))
    m.commit()
    m.close()
    with open(os.path.join(app, "shared_prefs", "identity_persistent_store.xml"), "w", encoding="utf-8") as fh:
        fh.write("<?xml version='1.0' encoding='utf-8' standalone='yes' ?><map>"
                 "<string name=\"LAST_LOGGED_IN_USERNAME\">owner_user</string>"
                 "<long name=\"INSTALL_ON_DEVICE_TIMESTAMP\" value=\"1690000000000\" /></map>")
    snap = os.path.join(root, "evidence")
    shutil.copytree(app, os.path.join(snap, "com.snapchat.android"))
    a.close()
    return os.path.join(snap, "com.snapchat.android")


def tree_hash(path):
    h = hashlib.sha256()
    for dp, dn, fn in sorted(os.walk(path)):
        for f in sorted(fn):
            with open(os.path.join(dp, f), "rb") as fh:
                h.update(f.encode() + fh.read())
    return h.hexdigest()


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.evidence = build_tree(cls.tmp)
        cls.before = tree_hash(cls.evidence)
        cls.case_dir = os.path.join(cls.tmp, "case")
        cls.case_path = ingest.run(cls.evidence, cls.case_dir, {}, logger=lambda m: None)
        cls.db = sqlite3.connect(cls.case_path)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_evidence_untouched(self):
        self.assertEqual(tree_hash(self.evidence), self.before)

    def test_live_messages(self):
        rows = dict(self.db.execute("select client_message_id, kind from messages where recovery_status='live'").fetchall())
        self.assertEqual(rows, {1: "text", 3: "snap"})

    def test_deleted_message_recovered(self):
        r = self.db.execute("select text, recovery_status, origin from messages where client_message_id=2").fetchone()
        self.assertIsNotNone(r, "deleted message not recovered")
        self.assertEqual(r[0], "this will be deleted")
        self.assertEqual(r[1], "deleted")

    def test_people_and_owner(self):
        st = dict(self.db.execute("select user_id, friend_status from users").fetchall())
        self.assertEqual(st[str(FRIEND)], "Friend (mutual)")
        self.assertEqual(st[str(OWNER)], "Account owner")
        self.assertEqual(self.db.execute("select count(*) from a_username_changes").fetchone()[0], 1)
        self.assertEqual(self.db.execute("select value from meta where key='owner_user_id'").fetchone()[0], str(OWNER))

    def test_custody_and_report(self):
        c = Case(self.case_path)
        self.assertTrue(c.verify_custody())
        c.close()
        out = write_report(self.case_path, os.path.join(self.tmp, "r.html"))
        html = open(out, encoding="utf-8").read()
        self.assertIn("this will be deleted", html)
        self.assertIn("RECOVERED", html)


if __name__ == "__main__":
    unittest.main()
