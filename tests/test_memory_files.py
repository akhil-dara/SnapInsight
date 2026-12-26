"""A Memories file cached on the phone is tied to the record it belongs to.

The app names these files with an internal id that is not derived from any identifier in the Memories database, so the
name cannot make the link.  What the record does store can: the size of the encrypted object on the server (the file's
size rounded up to the cipher's block), whether it is a picture or a video, and the picture size.  A file that fits
exactly one stored object is linked, and marked as inferred.  A copy fetched from the servers with the same SHA-256
makes the link a fact."""
import hashlib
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

from snapinsight import ingest, remote  # noqa: E402
from snapinsight.server.app import Api  # noqa: E402
from tests_support_vault import OBJECTS, build  # noqa: E402


def jpeg(width, height, size, fill=b"\x11"):
    """A JPEG header that states its picture size, padded to ``size`` bytes."""
    head = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + \
           b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", height, width) + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    return head + fill * (size - len(head) - 2) + b"\xff\xd9"


def video(size):
    return b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x22" * (size - 24)


FILES = {
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA1.media.0": jpeg(1080, 1920, 1010),        # 1010 -> 1024 on the server: only the plain snap has it
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA2.media.0": video(2040),                   # 2040 -> 2048: only the vault video has it
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA3.media.0": jpeg(1920, 1080, 410),         # 410 -> 416, turned on its side: two stored objects fit
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA4.media.0": jpeg(640, 480, 5000),          # no stored object has this size
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA5.media.0": jpeg(640, 480, 1011, b"\x33"), # the size of the plain snap, another picture size
}


def evidence(tmp):
    ev = build(tmp)
    root = os.path.join(ev, "com.snapchat.android")
    con = sqlite3.connect(os.path.join(root, "databases", "memories.db"))
    con.execute("update memories_media set size=1024 where _id='media-plain'")
    con.commit()
    con.close()
    d = os.path.join(root, "files", "file_manager", "memories_media")
    os.makedirs(d)
    for name, data in FILES.items():
        with open(os.path.join(d, name), "wb") as fh:
            fh.write(data)
    return ev


class Linked(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memfiles_")
        cls.case_dir = os.path.join(cls.tmp, "case")
        ingest.run(evidence(cls.tmp), cls.case_dir, options={"recover": False}, logger=lambda s: None, stages=["media", "memories"])
        cls.path = os.path.join(cls.case_dir, "case.snapinsight.db")
        cls.con = sqlite3.connect(cls.path)
        cls.con.row_factory = sqlite3.Row
        cls.files = {os.path.basename(r["relpath"])[31:32]: dict(r) for r in cls.con.execute("select * from memory_files")}

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        shutil.rmtree(cls.tmp, True)

    def test_a_file_that_fits_one_stored_object_is_linked_as_inferred(self):
        f = self.files["1"]
        self.assertEqual((f["snap_id"], f["object_id"], f["basis"], f["candidates"]), ("snap-plain", OBJECTS["plainmedia"], "INFER", 1))
        self.assertIn("1,024", f["how"], "the reason names the stored size that was matched")
        self.assertEqual(self.files["2"]["snap_id"], "snap-wrapped", "a video is matched the same way")

    def test_the_link_is_on_the_file_record_too(self):
        r = self.con.execute("select linked_kind, linked_id from media_files where relpath like '%A1.media.0'").fetchone()
        self.assertEqual(tuple(r), ("memory", "snap-plain"))

    def test_a_file_that_fits_several_objects_is_not_linked_and_says_how_many(self):
        f = self.files["3"]
        self.assertEqual((f["snap_id"], f["basis"], f["candidates"]), (None, None, 2), "the original and its vault copy have the same size: no guess")
        self.assertEqual(sorted(json.loads(f["could_be"])), ["snap-original", "snap-vault"])

    def test_a_file_no_object_fits_is_listed_without_a_link(self):
        self.assertEqual((self.files["4"]["snap_id"], self.files["4"]["candidates"]), (None, 0))

    def test_the_right_size_with_another_picture_size_is_not_a_fit(self):
        f = self.files["5"]
        self.assertEqual((f["snap_id"], f["candidates"]), (None, 0))
        self.assertIn("picture size", f["how"])

    def test_the_memories_list_carries_each_records_file(self):
        api = Api(self.path)
        self.addCleanup(lambda: api.db().close())
        rows = {r["snap_id"]: r for r in api.memories({})["rows"]}
        self.assertEqual([os.path.basename(f["relpath"]) for f in rows["snap-plain"]["files"]], ["AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA1.media.0"])
        self.assertEqual(rows["snap-plain"]["files"][0]["basis"], "INFER")
        self.assertEqual(rows["snap-vault"]["files"], [])
        cached = api.memory_files({})
        self.assertEqual((cached["total"], cached["linked"], cached["several"], cached["none"]), (5, 2, 1, 2))


class Confirmed(unittest.TestCase):
    """Fetching happens after the import, so the pages work this out when they are opened."""

    def test_a_copy_fetched_from_the_servers_with_the_same_hash_makes_the_link_a_fact(self):
        tmp = tempfile.mkdtemp(prefix="memfiles_fetch_")
        self.addCleanup(shutil.rmtree, tmp, True)
        case_dir = os.path.join(tmp, "case")
        ingest.run(evidence(tmp), case_dir, options={"recover": False}, logger=lambda s: None, stages=["media", "memories"])
        path = os.path.join(case_dir, "case.snapinsight.db")
        api = Api(path)
        self.addCleanup(lambda: api.db().close())
        before = {r["snap_id"]: r for r in api.memories({})["rows"]}
        self.assertEqual(before["snap-vault"]["files"], [], "two stored objects fit the file: no link before the fetch")
        data = FILES["AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA3.media.0"]
        remote.save(remote.RemoteStore(case_dir), {"media_id": OBJECTS["vaultmedia"], "status": "recovered", "http": 200, "url": "https://cf-st.sc-cdn.net/h/x",
                                                   "plain_size": len(data), "plain_sha256": hashlib.sha256(data).hexdigest(), "type": "jpeg"})
        rows = {r["snap_id"]: r for r in api.memories({})["rows"]}
        f = rows["snap-vault"]["files"][0]
        self.assertEqual((os.path.basename(f["relpath"]), f["basis"]), ("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA3.media.0", "DATA"))
        self.assertIn("SHA-256", f["how"])
        got = api.memory_files({})
        self.assertEqual((got["linked"], got["several"], got["confirmed"]), (3, 0, 1))


if __name__ == "__main__":
    unittest.main()
