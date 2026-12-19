"""A large extraction archive is read in full once per case, alongside the analysis, and can be left unhashed."""
import hashlib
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

from snapinsight import evidence, ingest  # noqa: E402
from snapinsight.evidence import PKG, prepare_input  # noqa: E402


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class CountingHash:
    """Counts full reads of an archive by wrapping evidence.sha256_file."""
    def __enter__(self):
        self.calls, self.orig = 0, evidence.sha256_file

        def wrapped(*a, **k):
            self.calls += 1
            return self.orig(*a, **k)
        evidence.sha256_file = wrapped
        return self

    def __exit__(self, *exc):
        evidence.sha256_file = self.orig


class LargeArchive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="si_big_")
        build_tree(os.path.join(cls.tmp, "src"))
        src = os.path.join(cls.tmp, "src", "data", "data", PKG)
        cls.files = []
        for dp, _, fn in os.walk(src):
            for f in fn:
                full = os.path.join(dp, f)
                cls.files.append((full, os.path.relpath(full, src).replace("\\", "/")))
        cls.zip = os.path.join(cls.tmp, "extraction.zip")
        with zipfile.ZipFile(cls.zip, "w", zipfile.ZIP_DEFLATED) as z:
            for full, rel in cls.files:
                z.write(full, f"Dump/data/data/{PKG}/{rel}")
        cls.tgz = os.path.join(cls.tmp, "extraction.tar.gz")
        with tarfile.open(cls.tgz, "w:gz") as t:
            t.add(src, arcname=f"data/data/{PKG}")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def case(self, name):
        d = os.path.join(self.tmp, name)
        os.makedirs(d, exist_ok=True)
        return d

    def test_an_unchanged_archive_is_not_read_in_full_again(self):
        case = self.case("c_reuse")
        with CountingHash() as c:
            _, info = prepare_input(self.zip, case)
            self.assertEqual(c.calls, 1)
            self.assertEqual(info["sha256"], sha(self.zip))
            logs = []
            _, again = prepare_input(self.zip, case, logs.append)
            self.assertEqual(c.calls, 1, "the second run reuses the recorded hash")
            self.assertEqual(again["sha256"], sha(self.zip))
            self.assertTrue(again.get("hash_reused"))
            self.assertTrue(any("Verify" in m for m in logs), "the log says how to re-hash it in full")

    def test_a_changed_archive_is_hashed_again(self):
        case = self.case("c_changed")
        copy = os.path.join(self.tmp, "changed.zip")
        shutil.copy(self.zip, copy)
        with CountingHash() as c:
            prepare_input(copy, case)
            with zipfile.ZipFile(copy, "a") as z:
                z.writestr("Dump/notes.txt", b"added later")
            _, info = prepare_input(copy, case)
            self.assertEqual(c.calls, 2)
            self.assertEqual(info["sha256"], sha(copy))
            self.assertFalse(info.get("hash_reused"))

    def test_ingest_hashes_the_archive_alongside_and_records_it(self):
        logs = []
        path = ingest.run(self.zip, self.case("c_ingest"), {"archive_hash": True}, logger=logs.append)
        con = sqlite3.connect(path)
        rows = [json.loads(r[0]) for r in con.execute("select detail from custody where action='archive-hashed'")]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sha256"], sha(self.zip))
        self.assertIn("seconds", rows[0])
        src = json.loads(dict(con.execute("select key, value from meta"))["evidence_source"])
        self.assertEqual(src["sha256"], sha(self.zip))
        self.assertNotIn("_job", src)
        self.assertTrue(any(m.startswith("[archive hash]") for m in logs), "progress is shown while it runs")
        con.close()

    def test_the_archive_is_hashed_only_when_the_examiner_asks(self):
        with CountingHash() as c:
            path = ingest.run(self.zip, self.case("c_off"), {}, logger=lambda m: None)
            self.assertEqual(c.calls, 0, "the archive is not read in full")
        con = sqlite3.connect(path)
        skipped = [json.loads(r[0]) for r in con.execute("select detail from custody where action='archive-hash-skipped'")]
        self.assertEqual(len(skipped), 1)
        self.assertIn("examiner", skipped[0]["reason"])
        src = json.loads(dict(con.execute("select key, value from meta"))["evidence_source"])
        self.assertIsNone(src["sha256"])
        self.assertGreater(con.execute("select count(*) from evidence_files").fetchone()[0], 0,
                           "the extracted files are still hashed one by one")
        con.close()

    def test_progress_reaches_the_full_size(self):
        seen = []
        digest = evidence.sha256_file(self.zip, progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(digest, sha(self.zip))
        size = os.path.getsize(self.zip)
        self.assertEqual(seen[-1], (size, size))

    def test_a_compressed_tar_is_listed_once_before_extraction(self):
        calls, orig = [0], evidence._members

        def counting(path):
            calls[0] += 1
            return orig(path)
        evidence._members = counting
        try:
            root, _ = prepare_input(self.tgz, self.case("c_tgz"))
        finally:
            evidence._members = orig
        self.assertTrue(os.path.isdir(root))
        self.assertLessEqual(calls[0], 2, "one pass to list the members, one to extract")


class HashChoice(unittest.TestCase):
    def test_the_command_line_hashes_the_archive_only_with_the_switch(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("si_entry3", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "snapinsight.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertFalse(mod.ingest_options(mod.build_parser().parse_args(["ingest", "x.zip", "--case", "c"]))["archive_hash"])
        self.assertTrue(mod.ingest_options(mod.build_parser().parse_args(["ingest", "x.zip", "--case", "c", "--hash-archive"]))["archive_hash"])

    def test_the_new_case_window_leaves_the_archive_hash_unticked(self):
        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("PySide6 is not installed")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])  # noqa: F841
        from snapinsight.desktop.app import NewCaseDialog
        dlg = NewCaseDialog(None)
        self.assertFalse(dlg.archhash.isChecked())
        dlg.close()


if __name__ == "__main__":
    unittest.main()
