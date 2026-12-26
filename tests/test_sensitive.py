"""Keys, tokens and the vault record never reach a list, a preview or a raw-bytes view by the back door.

The recovery stage rebuilds deleted rows of every table, and some tables hold credentials: the vault's passcode hash
and master key, media keys, session tokens, end-to-end keys.  The My Eyes Only page shows the vault record on purpose,
masked, with an explicit and logged reveal.  Nothing else may show any of it."""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from snapinsight import ingest, sensitive  # noqa: E402
from snapinsight.server.app import Api  # noqa: E402
from test_vault import CREATE, HASH_0007, HASH_4821, MASTER_IV, MASTER_KEY, PUT  # noqa: E402

REFRESH = "eyJhbGciOiJIUzI1NiJ9.c2Vzc2lvbi1yZWZyZXNoLXRva2Vu.c2lnbmF0dXJlLWJ5dGVzLWhlcmU"
MEDIA_KEY = "bWVkaWEta2V5LW9mLWEtZGVsZXRlZC1zYXZlZC1zbmFwISE="
MEDIA_IV = "aXYtb2YtYS1kZWxldGVkIQ=="
SECRETS = (HASH_4821, MASTER_KEY, MASTER_IV, REFRESH, MEDIA_KEY, MEDIA_IV)


class Policy(unittest.TestCase):
    def test_the_vault_record_is_withheld_whole(self):
        got = sensitive.scrub("memories_meo_confidential", {"user_id": "dummy", "hashed_passcode": HASH_4821, "master_key": MASTER_KEY, "master_key_iv": MASTER_IV})
        self.assertFalse(any(s in json.dumps(got) for s in SECRETS))
        self.assertEqual(got["hashed_passcode"], f"<{len(HASH_4821)} characters, not shown>", "what is withheld still says how much there was")

    def test_media_keys_are_withheld_and_the_rest_of_the_row_is_kept(self):
        got = sensitive.scrub("memories_snap", {"_id": "snap-1", "media_id": "media-1", "media_key": MEDIA_KEY, "media_iv": MEDIA_IV,
                                                "encrypted_media_key": MEDIA_KEY, "width": 1080})
        self.assertEqual((got["_id"], got["media_id"], got["width"]), ("snap-1", "media-1", 1080))
        self.assertFalse(any(s in json.dumps(got) for s in SECRETS))

    def test_the_spellings_the_app_uses_for_keys_are_all_covered(self):
        for table, column in (("Snap", "mediaKey"), ("Snap", "mediaIv"), ("asset", "encryption_key"), ("asset", "encryption_iv"),
                              ("UploadAssetResult", "encryptionKey"), ("UploadState", "encyptionKey"), ("SnapToken", "refreshToken"),
                              ("SnapToken", "accessTokens"), ("Friend", "fideliusKeys"), ("fidelius_friend_device_info", "their_out_beta"),
                              ("arroyo_message_encryption_key_table", "encrypted_key"), ("InProgressGamesSiphonStorage", "promptEncryptionKey")):
            self.assertTrue(sensitive.is_secret(table, column), (table, column))

    def test_a_column_merely_called_key_is_an_identifier_and_is_kept(self):
        for table, column in (("Preferences", "key"), ("journal_entry", "key"), ("CACHE_FILE_CLAIM", "CACHE_KEY"), ("CACHE_FILE_CLAIM", "EXTERNAL_KEY"),
                              ("UploadLocation", "cacheKey"), ("DeltaForceSync", "client_key"), ("PublisherSnapPage", "swipeUpKey")):
            self.assertFalse(sensitive.is_secret(table, column), (table, column))

    def test_a_credential_in_a_column_nobody_named_is_recognised_by_its_shape(self):
        got = sensitive.scrub("SomeNewTable", {"note": HASH_0007, "blob": REFRESH, "title": "hello"})
        self.assertEqual(got["title"], "hello")
        self.assertNotIn(HASH_0007, json.dumps(got))
        self.assertNotIn(REFRESH, json.dumps(got))

    def test_empty_values_stay_empty(self):
        self.assertEqual(sensitive.scrub("Snap", {"mediaKey": None, "mediaIv": ""}), {"mediaKey": None, "mediaIv": ""})


def evidence(tmp):
    """An app folder whose databases hold deleted rows with credentials in them."""
    root = os.path.join(tmp, "ev", "com.snapchat.android", "databases")
    work = os.path.join(tmp, "work")
    os.makedirs(root)
    os.makedirs(work)
    # memories.db: the vault record replaced by a new passcode (the old copy stays in the file), and a deleted saved snap
    m = sqlite3.connect(os.path.join(work, "memories.db"))
    m.execute("pragma journal_mode=wal")
    m.execute("pragma wal_autocheckpoint=0")
    m.execute("pragma secure_delete=off")
    m.execute(CREATE)
    m.execute("create table memories_entry(_id text primary key, is_private integer)")
    m.execute("create table memories_snap(_id text primary key, media_id text, media_key text, media_iv text, width integer)")
    m.execute(PUT, (HASH_4821, MASTER_KEY + "\n", MASTER_IV + "\n"))
    for n in range(40):
        m.execute("insert into memories_snap values(?,?,?,?,?)", (f"snap-{n}", f"media-{n}", MEDIA_KEY, MEDIA_IV, 1080))
    m.commit()
    m.execute("pragma wal_checkpoint(truncate)")
    m.execute(PUT, (HASH_0007, MASTER_KEY + "\n", MASTER_IV + "\n"))
    m.execute("delete from memories_snap where _id in ('snap-3', 'snap-4', 'snap-5')")
    m.commit()
    # main.db: a session token that was replaced
    t = sqlite3.connect(os.path.join(work, "main.db"))
    t.execute("pragma journal_mode=wal")
    t.execute("pragma wal_autocheckpoint=0")
    t.execute("pragma secure_delete=off")
    t.execute("create table SnapToken(_id integer primary key, userId text, accessTokens text, refreshToken text)")
    t.execute("create table Friend(_id integer primary key, userId text, username text)")
    t.execute("insert into SnapToken values(1, 'user-1', 'access-' || ?, ?)", (REFRESH, REFRESH))
    for n in range(30):
        t.execute("insert into Friend values(?,?,?)", (n + 1, f"user-{n}", f"name{n}"))
    t.commit()
    t.execute("pragma wal_checkpoint(truncate)")
    t.execute("delete from SnapToken")
    t.execute("delete from Friend where _id in (7, 8)")
    t.commit()
    for con, name in ((m, "memories.db"), (t, "main.db")):
        for suffix in ("", "-wal"):
            shutil.copyfile(os.path.join(work, name + suffix), os.path.join(root, name + suffix))
        con.close()
    return os.path.join(tmp, "ev")


class InTheCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sensitive_")
        cls.case_dir = os.path.join(cls.tmp, "case")
        ingest.run(evidence(cls.tmp), cls.case_dir, logger=lambda s: None, stages=["memories", "recovery"])
        cls.path = os.path.join(cls.case_dir, "case.snapinsight.db")
        cls.con = sqlite3.connect(cls.path)
        cls.con.row_factory = sqlite3.Row
        cls.api = Api(cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        cls.api.db().close()
        shutil.rmtree(cls.tmp, True)

    def test_the_fixture_does_recover_rows_of_the_tables_that_hold_credentials(self):
        tables = {r[0] for r in self.con.execute("select distinct tbl from recovered")}
        self.assertTrue({"memories_meo_confidential", "SnapToken", "memories_snap"} <= tables, tables)

    def test_no_credential_is_copied_into_the_recovered_rows_of_the_case(self):
        dump = "\n".join(f"{r['preview']}\n{r['data']}" for r in self.con.execute("select preview, data from recovered"))
        for s in SECRETS:
            self.assertNotIn(s, dump)
        self.assertIn("not shown", dump)

    def test_what_is_not_a_credential_is_still_recovered_in_full(self):
        friends = [json.loads(r[0]) for r in self.con.execute("select data from recovered where tbl='Friend'")]
        self.assertTrue(any(f.get("username") == "name6" for f in friends), friends)
        snaps = [json.loads(r[0]) for r in self.con.execute("select data from recovered where tbl='memories_snap'")]
        self.assertTrue(any(s.get("media_id") == "media-3" for s in snaps), "the row is there, with its identifiers")

    def test_the_vault_page_still_has_the_record_for_its_own_logged_reveal(self):
        states = {r["state"]: r["hashed_passcode"] for r in self.con.execute("select state, hashed_passcode from vault_records")}
        self.assertEqual(states.get("replaced"), HASH_4821)

    def test_the_raw_bytes_of_a_recovered_credential_are_not_shown(self):
        for r in self.con.execute("select db, location from recovered where tbl in ('memories_meo_confidential', 'SnapToken')"):
            got = self.api.provenance({"src": f"{r['db']}:{r['location']}"})
            text = json.dumps(got)
            for s in SECRETS:
                self.assertNotIn(s, text)
                self.assertNotIn(s.encode().hex(" ")[:47], text)
            self.assertIn("withheld", got.get("bytes", {}), got.get("bytes"))
            self.assertTrue(got["abs_offset"], "where the bytes are is still said, so they can be read with other tools")

    def test_the_raw_bytes_where_the_vault_record_lies_are_not_shown_either(self):
        for r in self.con.execute("select source, locations from vault_records"):
            for src in [r["source"]] + json.loads(r["locations"] or "[]"):
                text = json.dumps(self.api.provenance({"src": src}))
                for s in SECRETS:
                    self.assertNotIn(s, text, src)

    def test_the_same_page_asked_for_in_other_words_is_withheld_too(self):
        """A place can be named as a cell, as free space of the page, as a page of the free list: it is the same bytes."""
        import re
        for table in ("memories_meo_confidential", "SnapToken"):
            r = self.con.execute("select db, location from recovered where tbl=? limit 1", (table,)).fetchone()
            page = int(re.search(r"page (\d+)", r["location"]).group(1))
            offset = int(re.search(r"@(0x[0-9a-f]+)", r["location"]).group(1), 16) - 16
            for wording in (f"page {page} free space @{offset:#x}", f"freelist page {page} cell@{offset:#x}", f"main file page {page} free space @{offset:#x}"):
                got = self.api.provenance({"src": f"{r['db']}:{wording}"})
                text = json.dumps(got)
                for s in SECRETS:
                    self.assertNotIn(s, text, (table, wording))
                    self.assertNotIn(s.encode().hex(" ")[:47], text, (table, wording))
                self.assertIn("withheld", got.get("bytes", {}), (table, wording))

    def test_the_raw_bytes_of_an_ordinary_recovered_row_are_still_shown(self):
        r = self.con.execute("select db, location from recovered where tbl='Friend' limit 1").fetchone()
        got = self.api.provenance({"src": f"{r['db']}:{r['location']}"})
        self.assertTrue(got["bytes"]["rows"], "an examiner can still check an ordinary row by hand")


class AnEarlierCase(unittest.TestCase):
    """A case imported by an earlier version holds these rows unmasked: the pages mask them when they are read."""

    def test_rows_stored_unmasked_are_masked_when_listed_and_when_opened(self):
        from snapinsight.case import Case
        tmp = tempfile.mkdtemp(prefix="sensitive_old_")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "case.snapinsight.db")
        case = Case(path)
        vals = {"user_id": "dummy", "hashed_passcode": HASH_4821, "master_key": MASTER_KEY, "master_key_iv": MASTER_IV}
        case.db.execute("insert into recovered(db,tbl,status,origin,location,confidence,rowid_,preview,data) values(?,?,?,?,?,?,?,?,?)",
                        ("databases/memories.db", "memories_meo_confidential", "superseded", "wal-frame", "WAL frame 4 (page 3, stale generation) cell@0x370",
                         "high", 1, "; ".join(f"{k}={v}" for k, v in vals.items()), json.dumps(vals)))
        case.commit()
        case.close()
        api = Api(path)
        self.addCleanup(lambda: api.db().close())
        listed = api.recovered({"db": "databases/memories.db", "table": "memories_meo_confidential"})
        opened = api.recovered_row({"id": listed["rows"][0]["id"]})
        for s in SECRETS[:3]:
            self.assertNotIn(s, json.dumps(listed))
            self.assertNotIn(s, json.dumps(opened))
        self.assertIn("not shown", listed["rows"][0]["preview"])
        self.assertEqual(api.recovered({"db": "databases/memories.db", "table": "memories_meo_confidential", "q": HASH_4821[:20]})["rows"], [],
                         "a search cannot be used to test for a secret value")


if __name__ == "__main__":
    unittest.main()
