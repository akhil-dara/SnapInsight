"""Person profiles, profile pictures and the provenance resolver, on synthetic data.

Extends the synthetic tree of test_e2e with a content-cache index, a cached
Bitmoji picture, a key blob and "mutual friends" markers, then checks that:

* the picture is tied to the right user by avatar id and found on disk,
* every stored attribute becomes a fact with a column-level source,
* key material is never copied into the case or shown by the resolver,
* a source reference resolves back to the raw row / the exact carved bytes,
* using the server API leaves the evidence byte-for-byte unchanged.
"""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_core import FRIEND, OWNER  # noqa: E402
from test_e2e import build_tree, tree_hash  # noqa: E402

from snapinsight import ingest  # noqa: E402
from snapinsight.parsers import profiles  # noqa: E402
from snapinsight.server.app import Api  # noqa: E402

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00\x00\x00\x00IEND\xaeB`\x82")
AVATAR = "99000111222_7-s5"
SELFIE = "10226021"
CACHE_KEY = "0123456789abcdef0123456789abcdef"
SECRET = b"\xde\xad\xbe\xef" * 36
PIC_URL = "https://cdn.example.invalid/aps/bolt/profile-picture-1"


def extend(evidence):
    m = sqlite3.connect(os.path.join(evidence, "databases", "main.db"))
    for col, typ in (("bitmojiSelfieId", "text"), ("fideliusKeys", "blob"), ("publicProfilePictureUrl", "text"),
                     ("isOfficial", "integer"), ("score", "integer")):
        m.execute(f"alter table Friend add column {col} {typ}")
    m.execute("update Friend set bitmojiAvatarId=?, bitmojiSelfieId=?, fideliusKeys=?, publicProfilePictureUrl=?, score=4242 where userId=?",
              (AVATAR, SELFIE, SECRET, PIC_URL, str(FRIEND)))
    m.execute("insert into FriendWhoAddedMe(userId, addSource) values(?, '3+ mutual friends')", (str(FRIEND),))
    m.execute("insert into FriendScore(friendRowId, score, lastUpdateTimestamp) values(2, 4242, 1700000000000)")
    m.commit()
    m.close()
    os.makedirs(os.path.join(evidence, "databases", "native_content_manager"))
    c = sqlite3.connect(os.path.join(evidence, "databases", "native_content_manager", "cache_controller.db"))
    c.executescript("""
      create table CACHE_FILE_METADATA(USER_ID text, CACHE_KEY text, STORAGE_TYPE integer, TYPE integer, FILE_SIZE_BYTES integer,
        KNOWN_CONTENT_LENGTH_BYTES integer, LAST_READ_TIMESTAMP_MILLIS integer, DELETED_TIMESTAMP_MILLIS integer,
        CONTENT_RETRIEVAL_METADATA blob);
      create table CACHE_FILE_CLAIM(USER_ID text, CACHE_KEY text, MEDIA_CONTEXT_TYPE integer, EXTERNAL_KEY text,
        IS_AUTHORITATIVE integer, EXPIRATION_TIMESTAMP_MILLIS integer, DELETED_TIMESTAMP_MILLIS integer,
        CONTENT_CLAIM_METADATA blob, CONTENT_ATTRIBUTION blob, CREATION_TIMESTAMP_MILLIS integer);
    """)
    c.execute("insert into CACHE_FILE_METADATA values(?,?,?,?,?,?,?,?,?)", (str(OWNER), CACHE_KEY, 1, 1, len(PNG), len(PNG), 0, 0, b""))
    ext = f"bitmoji-ua-selfie.bitmoji-ua-selfie-{AVATAR}~{SELFIE}~1~webp~CIRCLE~ua2"
    c.execute("insert into CACHE_FILE_CLAIM values(?,?,?,?,?,?,?,?,?,?)", (str(OWNER), CACHE_KEY, 30, ext, 1, 0, 0, b"", b"", 1700000100000))
    # a second claim whose file is gone: the reference alone is still evidence
    c.execute("insert into CACHE_FILE_CLAIM values(?,?,?,?,?,?,?,?,?,?)",
              (str(OWNER), "f" * 32, 30, "glideUrl.glideUrl-" + PIC_URL, 1, 0, 1700000200000, b"", b"", 1700000150000))
    c.commit()
    c.close()
    d = os.path.join(evidence, "files", "native_content_manager", "com.snap.file_manager_3_SCContent_test")
    os.makedirs(d)
    with open(os.path.join(d, CACHE_KEY), "wb") as fh:
        fh.write(PNG)


class Profiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.evidence = build_tree(cls.tmp)
        extend(cls.evidence)
        cls.before = tree_hash(cls.evidence)
        cls.case_path = ingest.run(cls.evidence, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None)
        cls.db = sqlite3.connect(cls.case_path)
        cls.db.row_factory = sqlite3.Row
        cls.api = Api(cls.case_path)

    @classmethod
    def tearDownClass(cls):
        cls.api.prov.close()
        getattr(cls.api.local, "c", None) and cls.api.local.c.close()
        cls.db.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_birthday_decoding(self):
        self.assertEqual(profiles.decode_birthday((6 << 32) | 6), (6, 6, "6 June"))
        self.assertEqual(profiles.decode_birthday(0), (None, None, None))
        self.assertEqual(profiles.decode_birthday((13 << 32) | 40)[2], f"raw {(13 << 32) | 40}")
        r = self.db.execute("select birthday_month, birthday_day from users where user_id=?", (str(OWNER),)).fetchone()
        self.assertEqual(tuple(r), (6, 6))

    def test_picture_linked_by_avatar_id(self):
        rows = self.db.execute("select * from user_pictures where user_id=? order by on_disk desc", (str(FRIEND),)).fetchall()
        self.assertEqual([r["kind"] for r in rows], ["Bitmoji selfie", "Public profile picture"])
        self.assertEqual(rows[0]["on_disk"], 1)
        self.assertTrue(rows[0]["relpath"].endswith(CACHE_KEY))
        self.assertIn("equals Friend.bitmojiSelfieId", rows[0]["link_basis"])
        self.assertEqual(rows[1]["on_disk"], 0, "a claim without a file must not be reported as on disk")
        self.assertIsNone(rows[1]["relpath"])
        av = self.db.execute("select avatar_relpath from users where user_id=?", (str(FRIEND),)).fetchone()[0]
        self.assertEqual(av, rows[0]["relpath"])
        self.assertIsNone(self.db.execute("select avatar_relpath from users where user_id=?", (str(OWNER),)).fetchone()[0])

    def test_facts_have_column_level_sources(self):
        f = {r["field"]: r for r in self.db.execute("select * from user_facts where user_id=? and grp like 'Profile%'", (str(FRIEND),))}
        self.assertEqual(f["score"]["raw"], "4242")
        self.assertEqual(f["addedTimestamp"]["display"], "2023-07-22 04:26:40 UTC")
        self.assertRegex(f["addedTimestamp"]["source"], r"^databases/main\.db:Friend:rowid=2:column=addedTimestamp$")
        self.assertNotIn("isOfficial", f, "empty and zero values are left out")
        hist = {r["field"]: r["raw"] for r in self.db.execute("select field, raw from user_facts where user_id=? and grp='Username history'", (str(FRIEND),))}
        self.assertEqual(hist, {"originalUsername": "old_name", "mutableUsername": "new_name"})

    def test_key_material_never_copied(self):
        r = self.db.execute("select raw, display from user_facts where user_id=? and field='fideliusKeys'", (str(FRIEND),)).fetchone()
        self.assertEqual(r["raw"], f"<{len(SECRET)} bytes, not shown>")
        dump = "\n".join(str(tuple(x)) for x in self.db.execute("select * from user_facts"))
        self.assertNotIn(SECRET.hex()[:16], dump)
        self.assertNotIn("deadbeef", str(self.api.provenance({"src": "databases/main.db:Friend:rowid=2:column=fideliusKeys"})))

    def test_provenance_row(self):
        p = self.api.provenance({"src": "databases/main.db:Friend:rowid=2:column=score"})
        self.assertEqual((p["kind"], p["table"], p["rowid"], p["column"]), ("row", "Friend", 2, "score"))
        self.assertEqual(len(p["file"]["sha256"]), 64)
        row = {c["col"]: c for c in p["raw"]["rows"][0]}
        self.assertEqual(row["score"]["v"], 4242)
        self.assertTrue(row["fideliusKeys"]["masked"])
        self.assertIn('WHERE rowid = 2', p["sql"])

    def test_provenance_carved_bytes(self):
        src = self.db.execute("select source from messages where client_message_id=2").fetchone()[0]
        p = self.api.provenance({"src": src})
        self.assertEqual(p["kind"], "carved")
        full = os.path.join(self.evidence, *p["byte_file"].split("/"))
        with open(full, "rb") as fh:
            fh.seek(p["abs_offset"])
            self.assertIn(b"this will be deleted", fh.read(400), "the offset must point at the recovered record")
        self.assertTrue(any(r["mark"] for r in p["bytes"]["rows"]))

    def test_provenance_rejects_unknown_and_traversal(self):
        for src in ("../../etc/passwd:x:rowid=1", "databases/nope.db:T:rowid=1", "", "C:\\Windows\\win.ini"):
            p = self.api.provenance({"src": src})
            self.assertNotIn("file", p)
            self.assertNotIn("raw", p)
        p = self.api.provenance({"src": "databases/main.db:NoSuchTable:rowid=1"})
        self.assertIn("error", p["raw"])
        p = self.api.provenance({"src": 'databases/main.db:Friend"; drop table Friend;--:rowid=1'})
        self.assertNotEqual(p.get("kind"), "row")

    def test_person_api_and_signals(self):
        d = self.api.person({"id": str(FRIEND)})
        self.assertEqual(d["user"]["friend_status"], "Friend (mutual)")
        self.assertEqual(len(d["pictures"]), 2)
        self.assertTrue(any(s["mutual"] and s["raw"] == "3+ mutual friends" for s in d["signals"]))
        self.assertTrue(any(t["label"] == "Owner added this user" for t in d["timeline"]))
        self.assertEqual([c["conv_id"] for c in d["conversations"]], [c["conv_id"] for c in d["conversations"] if c["size"] == 2])
        ppl = self.api.people({"has": "mutual"})
        self.assertEqual([u["user_id"] for u in ppl["people"]], [str(FRIEND)])
        self.assertEqual(self.api.groups({})["groups"], [])
        self.assertEqual(self.api.person({"id": "00000000-0000-4000-8000-000000000000"})["facts"], [])

    def test_stages_ok_and_evidence_untouched(self):
        import json
        st = json.loads(self.db.execute("select value from meta where key='stage_results'").fetchone()[0])
        self.assertEqual([k for k, v in st.items() if not v["ok"]], [])
        self.api.person_xrefs({"id": str(FRIEND)})
        self.api.overview({})
        self.assertEqual(tree_hash(self.evidence), self.before)


if __name__ == "__main__":
    unittest.main()
