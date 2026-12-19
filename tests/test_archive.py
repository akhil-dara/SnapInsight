"""Archive input: a zip or tar extraction is hashed, only read, and only the app's folder is unpacked."""
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_e2e import build_tree  # noqa: E402

from snapinsight import ingest  # noqa: E402
from snapinsight.evidence import PKG, find_app_root, is_archive, prepare_input  # noqa: E402
from snapinsight.verify import verify  # noqa: E402


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


def tree_files(root):
    out = {}
    for dp, _, fn in os.walk(root):
        for f in fn:
            full = os.path.join(dp, f)
            out[os.path.relpath(full, root).replace("\\", "/")] = sha(full)
    return out


class ArchiveInput(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="si_arch_")
        build_tree(os.path.join(cls.tmp, "src"))          # creates src/data/data/<package>/...
        cls.src = os.path.join(cls.tmp, "src", "data", "data", PKG)
        cls.want = tree_files(cls.src)
        # a full-file-system style zip: the app's private folder, its external-storage twin, and unrelated apps
        cls.zip = os.path.join(cls.tmp, "extraction.zip")
        with zipfile.ZipFile(cls.zip, "w", zipfile.ZIP_DEFLATED) as z:
            for rel in cls.want:
                z.write(os.path.join(cls.src, rel), f"Dump/data/data/{PKG}/{rel}")
            z.writestr(f"Dump/sdcard/Android/data/{PKG}/cache/x.tmp", b"external")
            z.writestr("Dump/data/data/com.example.other/databases/o.db", b"not ours")
            z.writestr(f"Dump/data/data/{PKG}/../../../../escape.txt", b"must never be written")
            z.writestr(f"Dump/data/data/{PKG}/files/a:b?.txt", b"name that Windows refuses")
            z.writestr(f"Dump/data/data/{PKG}/files/aux", b"reserved name")
        cls.tgz = os.path.join(cls.tmp, "extraction.tar.gz")
        with tarfile.open(cls.tgz, "w:gz") as t:
            t.add(cls.src, arcname=f"data/data/{PKG}")
            link = tarfile.TarInfo(f"data/data/{PKG}/files/link")
            link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
            t.addfile(link)
            evil = tarfile.TarInfo(f"data/data/{PKG}/../../outside.txt")
            evil.size = 4
            t.addfile(evil, io.BytesIO(b"evil"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_detects_archives(self):
        self.assertTrue(is_archive(self.zip))
        self.assertTrue(is_archive(self.tgz))
        self.assertFalse(is_archive(os.path.join(self.src, "databases", "arroyo.db")))
        self.assertFalse(is_archive(self.src))

    def test_folder_input_is_unchanged(self):
        root, info = prepare_input(os.path.join(self.tmp, "src"), os.path.join(self.tmp, "case_f"))
        self.assertEqual(os.path.normpath(root), os.path.normpath(find_app_root(os.path.join(self.tmp, "src"))))
        self.assertIsNone(info)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "case_f", "evidence_extracted")))

    def test_zip_extracts_only_the_private_app_folder(self):
        before = sha(self.zip)
        case = os.path.join(self.tmp, "case_z")
        os.makedirs(case)
        root, info = prepare_input(self.zip, case)
        self.assertEqual(sha(self.zip), before, "the archive is only read")
        self.assertEqual(info["sha256"], before)
        self.assertEqual(info["app_folder_in_archive"], f"Dump/data/data/{PKG}")
        self.assertIn(f"Dump/sdcard/Android/data/{PKG}", info["other_app_folders"])
        got = tree_files(root)
        for rel, digest in self.want.items():
            self.assertEqual(got.get(rel), digest, rel)
        # nothing outside the app folder, and nothing outside the case
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "escape.txt")))
        self.assertFalse(any("escape" in r for r in got))
        self.assertEqual(os.listdir(os.path.join(case, "evidence_extracted")).count(PKG), 1)
        self.assertFalse(os.path.exists(os.path.join(case, "evidence_extracted", "com.example.other")))
        self.assertGreaterEqual(info["skipped"], 1)
        # names a Windows file system refuses are kept under a reversible name and recorded
        self.assertIn("files/a%3Ab%3F.txt", got)
        self.assertEqual(info["renamed"]["files/a%3Ab%3F.txt"], "files/a:b?.txt")
        self.assertIn("files/%aux", got)
        # a second call with the same archive reuses the extraction
        logs = []
        root2, info2 = prepare_input(self.zip, case, logs.append)
        self.assertEqual(root2, root)
        self.assertTrue(any("reusing" in m for m in logs))

    def test_tar_gz_skips_links_and_escapes(self):
        case = os.path.join(self.tmp, "case_t")
        os.makedirs(case)
        root, info = prepare_input(self.tgz, case)
        got = tree_files(root)
        self.assertEqual({k: v for k, v in got.items()}, self.want)
        self.assertFalse(os.path.exists(os.path.join(root, "files", "link")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "outside.txt")))
        self.assertFalse(os.path.exists(os.path.join(case, "outside.txt")))

    def test_archive_without_the_app(self):
        z = os.path.join(self.tmp, "other.zip")
        with zipfile.ZipFile(z, "w") as zz:
            zz.writestr("data/data/com.example.other/x", b"1")
        root, info = prepare_input(z, os.path.join(self.tmp, "case_n"))
        self.assertIsNone(root)
        self.assertIn("no com.snapchat.android folder", info["error"])
        with self.assertRaises(SystemExit):
            ingest.run(z, os.path.join(self.tmp, "case_n2"), {}, logger=lambda m: None)

    def test_full_ingest_from_zip_and_verify(self):
        case = os.path.join(self.tmp, "case_i")
        before = sha(self.zip)
        path = ingest.run(self.zip, case, {"no_recovery": False, "archive_hash": True}, logger=lambda m: None)
        self.assertEqual(sha(self.zip), before)
        con = sqlite3.connect(path)
        meta = dict(con.execute("select key, value from meta"))
        src = json.loads(meta["evidence_source"])
        self.assertEqual(src["sha256"], before)
        self.assertNotIn("renamed", src)
        self.assertTrue(meta["evidence_root"].replace("\\", "/").endswith("evidence_extracted/" + PKG))
        self.assertGreater(con.execute("select count(*) from messages").fetchone()[0], 0)
        self.assertEqual(con.execute("select count(*) from messages where origin!='live'").fetchone()[0], 1,
                         "the deleted message is recovered from the unpacked WAL just as from a folder")
        self.assertEqual(con.execute("select count(*) from custody where action='archive-read'").fetchone()[0], 1)
        con.close()
        with open(os.devnull, "w") as devnull:
            old, sys.stdout = sys.stdout, devnull
            try:
                self.assertTrue(verify(path))
                # a changed archive is reported
                copy = os.path.join(self.tmp, "tampered.zip")
                shutil.copy(self.zip, copy)
                c = sqlite3.connect(path)
                src["archive"] = copy
                c.execute("update meta set value=? where key='evidence_source'", (json.dumps(src),))
                c.commit()
                c.close()
                self.assertTrue(verify(path))
                with open(copy, "ab") as fh:
                    fh.write(b"x")
                self.assertFalse(verify(path))
            finally:
                sys.stdout = old


if __name__ == "__main__":
    unittest.main()
