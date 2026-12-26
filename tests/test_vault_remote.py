"""Fetching Memories and vault items from the servers: stored address only, the item's own key, thumbnails unpacked."""
import json
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from snapinsight import remote  # noqa: E402
from snapinsight.server.app import Api  # noqa: E402
from test_remote import JPEG, encrypt  # noqa: E402
from test_vault import ITEM_IV, ITEM_KEY, OTHER_IV, OTHER_KEY  # noqa: E402
from test_vault_case import imported  # noqa: E402
from tests_support_vault import OBJECTS  # noqa: E402
import base64  # noqa: E402

WEBP = b"RIFF" + struct.pack("<I", 30) + b"WEBPVP8 " + bytes(22)
PNG = b"\x89PNG\r\n\x1a\n" + bytes(40)
THUMB = struct.pack("<II", 1, len(WEBP)) + WEBP                  # how the servers hold a thumbnail: count, length, picture
K = {"item": (base64.b64decode(ITEM_KEY), base64.b64decode(ITEM_IV)), "other": (base64.b64decode(OTHER_KEY), base64.b64decode(OTHER_IV))}
SERVER = {OBJECTS["plainmedia"]: encrypt(*K["other"], JPEG), OBJECTS["plainthumb"]: encrypt(*K["other"], THUMB),
          OBJECTS["plainoverlay"]: encrypt(*K["other"], PNG), OBJECTS["vaultmedia"]: encrypt(*K["item"], JPEG),
          OBJECTS["vaultthumb"]: encrypt(*K["item"], THUMB)}       # the item with only a wrapped key is gone from the servers


class Fetch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vaultremote_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        imported(self.tmp).close()
        self.case_dir = os.path.join(self.tmp, "case")
        self.asked = []

    def get(self, url):
        self.asked.append(url)
        body = SERVER.get(url.split("?")[0].rsplit("/", 1)[-1])
        return (200, body, {"last-modified": "Tue, 01 Jul 2025 10:00:00 GMT"}) if body else (404, b"", {})

    def records(self):
        con = sqlite3.connect(os.path.join(self.case_dir, "remote.db"))
        con.row_factory = sqlite3.Row
        out = {r["media_id"]: dict(r) for r in con.execute("select * from remote_media")}
        con.close()
        return out

    def test_the_vault_group_is_the_objects_of_items_in_the_vault_now(self):
        con = sqlite3.connect(os.path.join(self.case_dir, "case.snapinsight.db"))
        got = remote.candidates(con, scope="vault", limit=100)
        every = remote.candidates(con, scope="memories", limit=100)
        con.close()
        self.assertEqual(sorted(i["media_id"] for i in got), sorted([OBJECTS["vaultmedia"], OBJECTS["vaultthumb"], OBJECTS["onlywrapped"]]))
        self.assertEqual(len(every), 7, "every stored object of every saved snap, the original of a moved one included")
        self.assertTrue(all(i["only_stored_address"] for i in every))

    def test_vault_items_are_fetched_from_their_stored_address_and_decrypted_with_their_own_key(self):
        stats = remote.run(self.case_dir, scope="vault", get=self.get, delay=0, workers=1)
        recs = self.records()
        media = recs[OBJECTS["vaultmedia"]]
        self.assertEqual((media["status"], media["type"], media["address_source"]), ("recovered", "jpeg", "stored with the Memory"))
        with open(os.path.join(self.case_dir, "remote_media", media["path"]), "rb") as fh:
            self.assertEqual(fh.read(), JPEG)
        self.assertEqual((stats["recovered"], stats["not on server"], stats["outcome"]), (2, 1, "finished"))
        self.assertEqual(recs[OBJECTS["onlywrapped"]]["status"], "not on server")
        self.assertEqual(len(json.loads(recs[OBJECTS["onlywrapped"]]["tried"])), 1, "no other address is made up for a Memory")
        self.assertEqual(len(self.asked), 3)
        self.assertNotIn(OBJECTS["plainmedia"], "".join(self.asked))

    def test_a_thumbnail_is_unpacked_to_the_picture_inside_it(self):
        remote.run(self.case_dir, scope="vault", get=self.get, delay=0, workers=1)
        thumb = self.records()[OBJECTS["vaultthumb"]]
        self.assertEqual((thumb["status"], thumb["type"]), ("recovered", "webp"))
        with open(os.path.join(self.case_dir, "remote_media", thumb["path"]), "rb") as fh:
            self.assertEqual(fh.read(), WEBP)
        self.assertEqual(thumb["plain_size"], len(THUMB), "the sizes and hashes recorded are those of the object as the servers hold it")
        self.assertIn("thumbnail", thumb["members"])

    def test_the_run_is_in_the_custody_log_with_its_group(self):
        remote.run(self.case_dir, scope="memories", get=self.get, delay=0, workers=2)
        con = sqlite3.connect(os.path.join(self.case_dir, "case.snapinsight.db"))
        action, detail = con.execute("select action, detail from custody order by seq desc limit 1").fetchone()
        con.close()
        d = json.loads(detail)
        self.assertEqual((action, d["scope"], d["items"], d["recovered"]), ("remote-media-fetch", "memories", 7, 5))

    def test_the_vault_page_shows_what_was_fetched(self):
        remote.run(self.case_dir, scope="vault", get=self.get, delay=0, workers=1)
        api = Api(os.path.join(self.case_dir, "case.snapinsight.db"))
        item = next(i for i in api.vault({})["items"] if i["snap_id"] == "snap-vault")
        api.db().close()
        by_role = {o["role"]: o for o in item["objects"]}
        self.assertEqual((by_role["media"]["status"], by_role["media"]["type"], by_role["thumbnail"]["type"]), ("recovered", "jpeg", "webp"))
        self.assertTrue(by_role["thumbnail"]["path"])

    def test_the_memories_page_shows_each_records_stored_objects_and_what_was_fetched(self):
        api = Api(os.path.join(self.case_dir, "case.snapinsight.db"))
        self.addCleanup(lambda: api.db().close())
        before = api.memories({})
        self.assertEqual((before["server"]["objects"], before["server"]["fetched"]), (7, 0))
        plain = next(r for r in before["rows"] if r["snap_id"] == "snap-plain")
        self.assertEqual(sorted((o["role"], o["status"]) for o in plain["objects"]),
                         [("media", "not asked"), ("overlay", "not asked"), ("thumbnail", "not asked")])
        remote.run(self.case_dir, scope="memories", limit=100, get=self.get, delay=0)
        after = api.memories({})
        self.assertEqual(after["server"]["fetched"], 5, "the five objects the servers still hold")
        plain = next(r for r in after["rows"] if r["snap_id"] == "snap-plain")
        media = next(o for o in plain["objects"] if o["role"] == "media")
        self.assertEqual((media["status"], media["type"]), ("recovered", "jpeg"))
        self.assertTrue(media["path"])
        page = json.dumps(after)
        for secret in (ITEM_KEY, ITEM_IV, OTHER_KEY, OTHER_IV, "key_b64", "iv_b64", "sc-cdn.net"):
            self.assertNotIn(secret, page, "no key and no address reaches the page")

    def test_objects_of_saved_snaps_stay_out_of_the_message_media_totals(self):
        """The Media recovery page is about message media.  A Memory or a vault item fetched from the servers is shown
        on its own page, and is neither counted nor listed there."""
        remote.run(self.case_dir, scope="memories", limit=100, get=self.get, delay=0)
        api = Api(os.path.join(self.case_dir, "case.snapinsight.db"))
        self.addCleanup(lambda: api.db().close())
        status = api.remote_status({})
        self.assertEqual((status["summary"]["total"], status["attempted"]), (0, 0))
        self.assertEqual(status["summary"]["by_status"], [])
        self.assertEqual(api.remote_media({})["total"], 0, "a vault picture is not listed among message media")
        self.assertEqual(status["saved"], {"objects": 7, "fetched": 5, "gone": 2})

    def test_the_app_starts_such_a_run_only_for_a_group_it_knows(self):
        api = Api(os.path.join(self.case_dir, "case.snapinsight.db"))
        self.addCleanup(lambda: api.db().close())
        seen = {}
        real = remote.run
        remote.run = lambda case_dir, **kw: seen.update(kw) or {"outcome": "finished", "message": "", "left": 0}
        try:
            api.remote_fetch({"scope": "vault", "acknowledged": True})
            api._job_thread.join(10)
            self.assertEqual(seen["scope"], "vault")
            api.remote_fetch({"scope": "anything else", "acknowledged": True})
            api._job_thread.join(10)
            self.assertEqual(seen["scope"], "missing")
        finally:
            remote.run = real


class Thumbnails(unittest.TestCase):
    def test_only_a_well_formed_pack_of_pictures_is_unpacked(self):
        self.assertEqual(remote.thumbnail_parts(THUMB), [(8, WEBP)])
        two = struct.pack("<II", 2, len(WEBP)) + WEBP + struct.pack("<I", len(PNG)) + PNG
        self.assertEqual([p for _, p in remote.thumbnail_parts(two)], [WEBP, PNG])
        for bad in (b"", b"\x01\0\0\0", struct.pack("<II", 1, 999) + WEBP, struct.pack("<II", 1, 8) + b"not a pic", struct.pack("<II", 400, len(WEBP)) + WEBP,
                    THUMB + b"trailing bytes that belong to nothing"):
            self.assertIsNone(remote.thumbnail_parts(bad), bad[:12])


if __name__ == "__main__":
    unittest.main()
