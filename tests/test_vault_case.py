"""What importing a Memories database with a vault leaves in the case."""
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

from snapinsight import ingest  # noqa: E402
from test_vault import HASH_4821, ITEM_IV, ITEM_KEY, MASTER_IV, MASTER_KEY, OTHER_IV, OTHER_KEY  # noqa: E402
from tests_support_vault import OBJECTS, address, build  # noqa: E402


def imported(tmp, **how):
    case_dir = os.path.join(tmp, "case")
    ingest.run(build(tmp, **how), case_dir, options={"recover": False}, logger=lambda s: None, stages=["memories"])
    con = sqlite3.connect(os.path.join(case_dir, "case.snapinsight.db"))
    con.row_factory = sqlite3.Row
    return con


class Imported(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="vaultcase_")
        cls.con = imported(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        shutil.rmtree(cls.tmp, True)

    def meta(self, key):
        return json.loads(self.con.execute("select value from meta where key=?", (key,)).fetchone()[0])

    def test_the_vault_record_is_kept_with_its_state_cost_and_place(self):
        rows = [dict(r) for r in self.con.execute("select * from vault_records")]
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["state"], r["hashed_passcode"], r["master_key"], r["master_key_iv"], r["cost"]), ("live", HASH_4821, MASTER_KEY, MASTER_IV, 4))
        self.assertIn("databases/memories.db", r["source"])
        self.assertRegex(r["source"], r"page \d+")
        self.assertIsNone(r["passcode"], "nothing is searched for during the import")

    def test_every_wrapped_item_key_is_unwrapped_and_compared_with_the_column_the_app_kept_in_the_clear(self):
        v = self.meta("vault")
        self.assertEqual({k: v[k] for k in ("set_up", "wrapped", "unwrapped", "agree", "differ", "no_clear_copy", "not_unwrapped")},
                         {"set_up": True, "wrapped": 2, "unwrapped": 2, "agree": 1, "differ": 0, "no_clear_copy": 1, "not_unwrapped": 0})

    def test_items_are_counted_as_the_app_counts_them(self):
        v = self.meta("vault")
        self.assertEqual((v["items"], v["originals_marked_deleted"]), (2, 1))
        checks = {r["check"]: r["value"] for r in self.con.execute("select * from a_my_eyes_only")}
        self.assertEqual(checks["Items in the vault"], 2)

    def test_addresses_and_keys_for_every_stored_object_are_kept_for_server_recovery(self):
        got = {(r["snap_id"], r["role"]): dict(r) for r in self.con.execute("select * from memory_media")}
        plain = got[("snap-plain", "media")]
        self.assertEqual((plain["url"], plain["object_id"], plain["key_b64"], plain["iv_b64"], plain["key_basis"], plain["is_private"]),
                         (address(OBJECTS["plainmedia"]), OBJECTS["plainmedia"], OTHER_KEY, OTHER_IV, "media_key column", 0))
        self.assertEqual(got[("snap-plain", "thumbnail")]["object_id"], OBJECTS["plainthumb"])
        self.assertEqual(got[("snap-plain", "overlay")]["object_id"], OBJECTS["plainoverlay"])
        vault = got[("snap-vault", "media")]
        self.assertEqual((vault["key_b64"], vault["iv_b64"], vault["is_private"], vault["size"], vault["format"]), (ITEM_KEY, ITEM_IV, 1, 416, "image_jpeg"))
        wrapped = got[("snap-wrapped", "media")]
        self.assertEqual((wrapped["key_b64"], wrapped["iv_b64"], wrapped["key_basis"]), (ITEM_KEY, ITEM_IV, "unwrapped with the vault's master key"))
        self.assertNotIn(("snap-wrapped", "thumbnail"), got)

    def test_the_memories_list_says_what_is_in_the_vault_a_favourite_and_how_long_it_shows(self):
        rows = {r["snap_id"]: dict(r) for r in self.con.execute("select * from a_memories")}
        self.assertEqual((rows["snap-vault"]["is_private"], rows["snap-vault"]["is_favorite"], rows["snap-vault"]["has_deleted"]), (1, 1, 0))
        self.assertEqual((rows["snap-original"]["has_deleted"], rows["snap-original"]["is_private"]), (1, 1))
        self.assertEqual((rows["snap-plain"]["duration"], rows["snap-plain"]["is_infinite_duration"]), (3.0, 1))

    def test_no_list_of_the_case_shows_a_key_or_the_hash(self):
        for table in ("a_memories", "a_my_eyes_only", "a_memories_entries"):
            text = json.dumps([dict(r) for r in self.con.execute(f"select * from {table}")])
            for secret in (HASH_4821, MASTER_KEY, ITEM_KEY, OTHER_KEY):
                self.assertNotIn(secret, text, table)


class Variants(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vaultcase_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_clear_key_that_is_not_what_the_wrapped_one_holds_is_reported_as_a_difference(self):
        con = imported(self.tmp, clear_key_of_copy=OTHER_KEY)
        v = json.loads(con.execute("select value from meta where key='vault'").fetchone()[0])
        con.close()
        self.assertEqual((v["agree"], v["differ"]), (0, 1))
        self.assertEqual(len(v["differing"]), 1)
        self.assertIn("memories_snap", v["differing"][0])

    def test_a_phone_without_a_vault_says_so(self):
        con = imported(self.tmp, vault=False)
        v = json.loads(con.execute("select value from meta where key='vault'").fetchone()[0])
        rows = con.execute("select count(*) from vault_records").fetchone()[0]
        media = con.execute("select count(*) from memory_media where role='media'").fetchone()[0]
        con.close()
        self.assertEqual((v["set_up"], rows), (False, 0))
        self.assertEqual(media, 3, "items whose key exists only in wrapped form cannot be offered for recovery without a master key")

    def test_wrapped_keys_without_any_master_key_are_counted_as_not_unwrapped(self):
        con = imported(self.tmp, record=None)
        v = json.loads(con.execute("select value from meta where key='vault'").fetchone()[0])
        con.close()
        self.assertEqual((v["set_up"], v["wrapped"], v["unwrapped"], v["not_unwrapped"]), (False, 2, 0, 2))


class OnlyWhatWasAcquired(unittest.TestCase):
    """The vault search reads the files the intake hashed, like every other stage: a link someone put into the
    preferences folder points outside what was acquired and is not followed."""

    PREF = ("<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<map>\n"
            "    <string name=\"meo_hashed_passcode\">%s</string>\n</map>\n")

    def test_a_preferences_file_the_intake_did_not_record_is_not_read(self):
        from test_vault import HASH_0007
        tmp = tempfile.mkdtemp(prefix="vaultlink_")
        self.addCleanup(shutil.rmtree, tmp, True)
        ev = build(tmp, vault=False)
        prefs = os.path.join(ev, "com.snapchat.android", "shared_prefs")
        os.makedirs(prefs)
        with open(os.path.join(prefs, "real.xml"), "w", encoding="utf-8") as fh:
            fh.write(self.PREF % HASH_4821)
        outside = os.path.join(tmp, "outside.xml")
        with open(outside, "w", encoding="utf-8") as fh:
            fh.write(self.PREF % HASH_0007)
        try:
            os.symlink(outside, os.path.join(prefs, "linked.xml"))
        except (OSError, NotImplementedError):
            self.skipTest("cannot create symlinks here")
        ingest.run(ev, os.path.join(tmp, "case"), options={"recover": False}, logger=lambda s: None, stages=["memories"])
        con = sqlite3.connect(os.path.join(tmp, "case", "case.snapinsight.db"))
        self.addCleanup(con.close)
        hashes = [r[0] for r in con.execute("select hashed_passcode from vault_records")]
        self.assertEqual(hashes, [HASH_4821], "the acquired file is read; the link is not followed")

    def test_the_search_reads_only_the_files_it_is_given(self):
        from snapinsight import vault
        from test_vault import HASH_0007
        tmp = tempfile.mkdtemp(prefix="vaultfiles_")
        self.addCleanup(shutil.rmtree, tmp, True)
        prefs = os.path.join(tmp, "shared_prefs")
        os.makedirs(prefs)
        for name, h in (("acquired.xml", HASH_4821), ("not_in_the_manifest.xml", HASH_0007)):
            with open(os.path.join(prefs, name), "w", encoding="utf-8") as fh:
                fh.write(self.PREF % h)
        got = vault.find_records(os.path.join(tmp, "no.db"), prefs_files=[os.path.join(prefs, "acquired.xml")])
        self.assertEqual([r["hashed_passcode"] for r in got], [HASH_4821])


if __name__ == "__main__":
    unittest.main()
