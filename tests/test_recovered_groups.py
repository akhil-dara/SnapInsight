"""Recovered rows are sorted by what they are about, so the person's own data is not buried.

The recovery stage reads every table of every database.  On a phone most of what it finds is content the app
downloaded to offer (publisher stories, Discover cards, lens lists, map tiles) and the app's own bookkeeping.  Those
rows are kept and counted, and listed after the rows about the account holder."""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight import recovered_groups as rg  # noqa: E402
from snapinsight.case import Case  # noqa: E402
from snapinsight.server.app import Api  # noqa: E402

UID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"


class Rules(unittest.TestCase):
    def test_conversations_friends_memories_calls_and_notifications_are_account_data(self):
        for db, tbl in (("databases/arroyo.db", "feed_entry"), ("databases/arroyo.db", "conversation"), ("databases/main.db", "Friend"),
                        ("databases/main.db", "StorySnap"), ("databases/memories.db", "memories_snap"),
                        ("databases/client_notifications.db", "Notifications"),
                        (f"files/composer_cache/sqlite/{UID}/turn_db", "TurnEvent"), (f"files/valdi_cache/sqlite/{UID}/CallLog.db", "CallLog"),
                        ("databases/feature", "SendToConversationTimestamps"), ("databases/feature", "ViewedPublicProfiles"),
                        ("files/mbgl-offline.db", "tiles")):        # map tiles are fetched for the areas someone looked at
            self.assertEqual(rg.group_of(db, tbl), "account", (db, tbl))

    def test_content_the_app_downloaded_to_offer_is_catalogue(self):
        for db, tbl in (("databases/simple_db_helper.db", "PublisherSnapPage"), ("databases/simple_db_helper.db", "DiscoverStorySnap"),
                        ("databases/simple_db_helper.db", "StoryCard"), ("databases/feature", "LensExplorerFeedItemContainer"),
                        ("databases/feature", "LensExplorerLensCreator"), ("databases/main.db", "BillboardStrings"),
                        ("databases/creativetools.platform.db", "Item"),
                        ("databases/feature", "AdServeItemMetadata")):
            self.assertEqual(rg.group_of(db, tbl), "catalogue", (db, tbl))

    def test_what_was_watched_or_hidden_in_discover_is_account_data(self):
        """The catalogue database also records what the account holder did with that content."""
        for tbl in ("PlaybackSnapView", "StoryInteractionSignals", "StoryPreference"):
            self.assertEqual(rg.group_of("databases/simple_db_helper.db", tbl), "account", tbl)

    def test_caches_job_queues_telemetry_and_sync_tokens_are_app_state(self):
        for db, tbl in (("databases/native_content_manager/cache_controller.db", "CACHE_FILE_CLAIM"), ("databases/media_packages", "media_package_file_lookup"),
                        ("databases/journal.db", "journal_entry"), ("databases/durable_job", "DurableJob"), ("no_backup/androidx.work.workdb", "WorkSpec"),
                        ("databases/rtus.db", "RtusEvent"), ("databases/lock_screen/core.db", "ConfigRule"), ("databases/memories", "Operation"),
                        (f"files/valdi_cache/sqlite/{UID}/CallLog.db", "CallLogSyncToken"), ("databases/main.db", "SnapToken"),
                        ("databases/main.db", "android_metadata")):
            self.assertEqual(rg.group_of(db, tbl), "app", (db, tbl))

    def test_a_table_without_a_rule_is_never_put_out_of_sight(self):
        self.assertEqual(rg.group_of("databases/some_new_store.db", "Things"), "other", "an unknown database is listed right after account data")
        self.assertEqual(rg.group_of("databases/main.db", "SomethingNewAboutFriends"), "account", "an unknown table follows its database")
        self.assertLess(rg.ORDER.index("other"), rg.ORDER.index("app"))
        self.assertEqual(rg.ORDER[0], "account")

    def test_every_group_says_what_it_holds(self):
        for g in rg.ORDER:
            self.assertTrue(rg.GROUPS[g]["title"] and rg.GROUPS[g]["note"], g)


class InTheApp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="recgroups_")
        path = os.path.join(cls.tmp, "case.snapinsight.db")
        case = Case(path)
        row = "insert into recovered(db,tbl,status,origin,location,confidence,rowid_,preview,data) values(?,?,?,?,?,?,?,?,?)"
        n = 0
        for db, tbl, count in (("databases/simple_db_helper.db", "PublisherSnapPage", 60), ("databases/simple_db_helper.db", "DiscoverStorySnap", 30),
                               ("databases/native_content_manager/cache_controller.db", "CACHE_FILE_CLAIM", 12), ("databases/main.db", "Friend", 3),
                               ("databases/arroyo.db", "feed_entry", 4), ("databases/new_store.db", "Things", 2)):
            for _ in range(count):
                n += 1
                case.db.execute(row, (db, tbl, "deleted", "freelist", f"page {n} cell@0x10", "high", n, f"row {n}", "{}"))
        case.commit()
        case.close()
        cls.api = Api(path)

    @classmethod
    def tearDownClass(cls):
        cls.api.db().close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_the_page_gets_the_groups_in_reading_order_with_their_counts(self):
        g = self.api.recovered({})["groups"]
        self.assertEqual([(x["id"], x["rows"], x["tables"]) for x in g], [("account", 7, 2), ("other", 2, 1), ("app", 12, 1), ("catalogue", 90, 2)])

    def test_tables_are_listed_account_data_first_not_biggest_first(self):
        s = self.api.recovered({})["summary"]
        self.assertEqual([r["group"] for r in s], ["account", "account", "other", "app", "catalogue", "catalogue"])
        self.assertEqual(s[0]["tbl"], "feed_entry", "inside a group, the table with most rows first")

    def test_the_headline_count_is_the_account_data(self):
        o = self.api.overview({})
        self.assertEqual(o["counts"]["recovered"], 111, "every row is still counted")
        self.assertEqual(o["counts"]["recovered_account"], 7)

    def test_the_traces_page_separates_the_three(self):
        t = self.api.traces({})["other_groups"]
        self.assertEqual({x["id"]: x["rows"] for x in t}, {"account": 7, "other": 2, "app": 12, "catalogue": 90})


def discover_evidence(tmp):
    """An app folder whose Discover database lost rows of downloaded content and rows of what was watched."""
    import sqlite3
    root = os.path.join(tmp, "ev", "com.snapchat.android", "databases")
    work = os.path.join(tmp, "work")
    os.makedirs(root)
    os.makedirs(work)
    con = sqlite3.connect(os.path.join(work, "simple_db_helper.db"))
    con.execute("pragma journal_mode=wal")
    con.execute("pragma wal_autocheckpoint=0")
    con.execute("pragma secure_delete=off")
    con.execute("create table PublisherSnapPage(_id integer primary key, pageId text, publisherName text, url text)")
    con.execute("create table PlaybackSnapView(_id integer primary key, snapId text, viewStartTimestampMillis integer, viewDurationMillis integer)")
    for n in range(1, 61):
        con.execute("insert into PublisherSnapPage values(?,?,?,?)", (n, f"page-{n}", "Daily Planet", f"https://content.example.invalid/page/{n}"))
        con.execute("insert into PlaybackSnapView values(?,?,?,?)", (n, f"snap-{n}", 1_722_115_000_000 + n * 1000, 4000 + n))
    con.commit()
    con.execute("pragma wal_checkpoint(truncate)")
    con.execute("delete from PublisherSnapPage where _id between 10 and 30")
    con.execute("delete from PlaybackSnapView where _id between 10 and 14")
    con.commit()
    for suffix in ("", "-wal"):
        shutil.copyfile(os.path.join(work, "simple_db_helper.db" + suffix), os.path.join(root, "simple_db_helper.db" + suffix))
    con.close()
    return os.path.join(tmp, "ev")


class WhatIsSearched(unittest.TestCase):
    """Downloaded content turns over constantly and is most of the work; it is searched when the examiner asks for it."""

    def imported(self, **options):
        import json
        import sqlite3
        from snapinsight import ingest
        tmp = tempfile.mkdtemp(prefix="recsearch_")
        self.addCleanup(shutil.rmtree, tmp, True)
        log = []
        ingest.run(discover_evidence(tmp), os.path.join(tmp, "case"), options=options, logger=log.append, stages=["recovery"])
        con = sqlite3.connect(os.path.join(tmp, "case", "case.snapinsight.db"))
        tables = dict(con.execute("select tbl, count(*) from recovered group by 1"))
        left = con.execute("select value from meta where key='recovery_left_out'").fetchone()
        con.close()
        return tables, json.loads(left[0]) if left else None, "\n".join(log), os.path.join(tmp, "case", "case.snapinsight.db")

    def test_by_default_what_was_watched_is_recovered_and_downloaded_content_is_left_for_later(self):
        tables, left, log, path = self.imported()
        self.assertGreaterEqual(tables.get("PlaybackSnapView", 0), 5, tables)
        self.assertNotIn("PublisherSnapPage", tables)
        self.assertEqual(left["tables"], [["databases/simple_db_helper.db", "PublisherSnapPage"]])
        self.assertIn("1 content-catalogue table", log, "the import says what it did not search")
        api = Api(path)
        self.addCleanup(lambda: api.db().close())
        self.assertEqual(api.recovered({})["left_out"]["tables"], [["databases/simple_db_helper.db", "PublisherSnapPage"]])

    def test_a_deep_import_searches_downloaded_content_too(self):
        tables, left, log, _ = self.imported(deep=True)
        self.assertGreaterEqual(tables.get("PublisherSnapPage", 0), 15, tables)
        self.assertGreaterEqual(tables.get("PlaybackSnapView", 0), 5, tables)
        self.assertFalse(left and left["tables"])


if __name__ == "__main__":
    unittest.main()
