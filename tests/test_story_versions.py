"""Stories are read from every app version: a table that lacks a newer column still gives its rows.

Snapchat 13.0 (2024) has no StorySnap.displayTimestamp; later versions added it.  One missing column must not cost
the whole list."""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from snapinsight.parsers.ext import stories_map_location as sml  # noqa: E402

POSTED = 1_722_116_040_000          # 2024-07-27 21:34:00 UTC
OLD_STORY_SNAP = ("_id integer primary key, snapRowId integer, username text, clientId text, storyRowId integer, captionTextDisplay text, "
                  "viewed integer, canonicalDisplayTime real, expirationTimestamp integer, postedTimestamp integer, creationTimestamp integer, "
                  "sequence integer, userId text, friendViewCount integer")


def evidence(tmp, story_snap_columns, values):
    root = os.path.join(tmp, "com.snapchat.android")
    os.makedirs(os.path.join(root, "databases"))
    con = sqlite3.connect(os.path.join(root, "databases", "main.db"))
    con.executescript(f"""
        create table Friend(userId text, username text, displayName text);
        create table Story(_id integer primary key, storyId text, userName text, displayName text, isLocal integer, latestTimeStamp integer,
                           viewed integer, kind integer, groupStoryType integer, isPostable integer, rankingId text, lastSyncRequestId text,
                           minSequence integer, maxSequence integer, lastSyncMaxSequence integer, userId text, isFriendOfFriend integer);
        create table Snap(_id integer primary key, snapId text, mediaId text, mediaUrl text, mediaKey text, mediaIv text, snapType integer,
                          durationInMs integer, timestamp integer);
        create table StorySnap({story_snap_columns});
        insert into Friend values('user-1', 'casey.reed', 'Casey Reed');
        insert into Story(_id, storyId, displayName, kind, userId) values(1, 'story-1', 'My Story', 2, 'user-1');
        insert into Snap values(10, 'snap-1', 'media-1', null, null, null, 0, 0, {POSTED});
    """)
    con.execute(f"insert into StorySnap values({','.join('?' * len(values))})", values)
    con.commit()
    con.close()
    return root


class OlderVersion(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="stories_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = evidence(self.tmp, OLD_STORY_SNAP, (1, 10, "casey.reed", "client-1", 1, "at the lake", 0, 5.0, POSTED + 86_400_000, POSTED, POSTED - 2000, 7, "user-1", 3))

    def test_story_snaps_are_listed_without_the_newer_column(self):
        rows = sml.story_snaps(self.root)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["caption"], r["posted_timestamp"], r["display_timestamp"], r["friend_view_count"], r["story_display_name"]),
                         ("at the lake", "2024-07-27T21:34:00.000+00:00", None, 3, "My Story"))
        self.assertIsNone(r["boost_count"], "a column this version does not have reads as empty")

    def test_the_story_list_counts_its_snaps_and_takes_the_latest_time_the_version_has(self):
        rows = sml.stories(self.root)
        self.assertEqual((rows[0]["cached_story_snaps"], rows[0]["latest_cached_snap_display_time"]), (1, "2024-07-27T21:34:00.000+00:00"))

    def test_the_account_holders_own_story_snaps_are_found(self):
        self.assertEqual([r["snap_id"] for r in sml.my_story_snaps(self.root)], ["snap-1"])


class NewerVersion(unittest.TestCase):
    def test_the_newer_column_is_still_used_where_it_exists(self):
        tmp = tempfile.mkdtemp(prefix="stories_")
        self.addCleanup(shutil.rmtree, tmp, True)
        root = evidence(tmp, OLD_STORY_SNAP + ", displayTimestamp integer", (1, 10, "casey.reed", "client-1", 1, None, 0, 5.0, None, POSTED, POSTED, 7, "user-1", 0, POSTED + 5000))
        self.assertEqual(sml.story_snaps(root)[0]["display_timestamp"], "2024-07-27T21:34:05.000+00:00")
        self.assertEqual(sml.stories(root)[0]["latest_cached_snap_display_time"], "2024-07-27T21:34:05.000+00:00")


if __name__ == "__main__":
    unittest.main()


class InTheCase(unittest.TestCase):
    """A post to the account holder's own story is an event of the case, at the time the phone recorded for it."""

    def test_an_own_story_post_is_on_the_timeline_and_on_the_stories_page(self):
        import json
        from snapinsight import ingest
        from snapinsight.server.app import Api
        tmp = tempfile.mkdtemp(prefix="stories_")
        self.addCleanup(shutil.rmtree, tmp, True)
        evidence(os.path.join(tmp, "ev"), OLD_STORY_SNAP, (1, 10, "casey.reed", "client-1", 1, "at the lake", 0, 5.0, POSTED + 86_400_000, None, POSTED - 2000, 7, "user-1", 3))
        case_dir = os.path.join(tmp, "case")
        ingest.run(os.path.join(tmp, "ev"), case_dir, options={"recover": False}, logger=lambda s: None, stages=["stories"])
        con = sqlite3.connect(os.path.join(case_dir, "case.snapinsight.db"))
        events = con.execute("select ts, kind, title, detail, source from events where kind='story_posted'").fetchall()
        con.close()
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0][0], events[0][2]), (POSTED, "Posted to My Story"), "no posted time in this version: the snap's own time is used")
        self.assertIn("at the lake", events[0][3])
        self.assertIn("main.db:StorySnap:1", events[0][4])
        api = Api(os.path.join(case_dir, "case.snapinsight.db"))
        self.addCleanup(lambda: api.db().close())
        snaps = api.stories({})["snaps"]
        self.assertEqual((snaps[0]["when"], snaps[0]["caption"], snaps[0]["friend_view_count"], snaps[0]["is_mine"]), ("2024-07-27T21:34:00.000+00:00", "at the lake", 3, 1))
