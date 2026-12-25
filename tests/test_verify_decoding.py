"""tools/verify_decoding.py reads the evidence with SQLite and Google's protobuf library only, and must notice every way in
which a case can show something else than the evidence holds."""
import ast
import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from test_core import CONV, FRIEND, OWNER  # noqa: E402
from test_e2e import build_tree, tree_hash  # noqa: E402

from snapinsight import ingest  # noqa: E402

TOOL = os.path.join(ROOT, "tools", "verify_decoding.py")


def protobuf_installed():
    try:
        return importlib.util.find_spec("google.protobuf") is not None
    except ModuleNotFoundError:
        return False


class WithoutOurCode(unittest.TestCase):
    def test_it_imports_nothing_of_snapinsight(self):
        tree = ast.parse(open(TOOL, encoding="utf-8").read())
        names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | \
                {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertEqual([n for n in names if n and "snapinsight" in n], [])
        self.assertIn("google.protobuf", names)


@unittest.skipUnless(protobuf_installed(), "needs Google's protobuf library (pip install protobuf)")
class AgainstTheEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.evidence = build_tree(cls.tmp)
        cls.good = ingest.run(cls.evidence, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def check(self, change=None, *args):
        case = os.path.join(self.tmp, "changed.db")
        with sqlite3.connect(self.good) as source, sqlite3.connect(case) as copy:
            source.backup(copy)
            if change:
                copy.execute(change, args)
        source.close()
        copy.close()
        r = subprocess.run([sys.executable, TOOL, case, self.evidence], capture_output=True, text=True, encoding="utf-8", timeout=60)
        return r.returncode, r.stdout + r.stderr

    def test_a_case_that_shows_what_the_evidence_holds_passes(self):
        before = tree_hash(self.evidence)
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"2 live messages")
        self.assertRegex(out, r"text\s+1 compared\s+0 differ")
        self.assertRegex(out, r"captions\s+1 compared\s+0 differ")
        self.assertRegex(out, r"media keys\s+1 compared\s+0 differ")
        self.assertEqual(tree_hash(self.evidence), before, "the evidence itself is never opened as a database")

    def test_every_shown_value_that_is_not_in_the_evidence_is_named(self):
        for what, column, value in (("text", "text", "something else"), ("sender", "sender_id", str(OWNER)), ("sent", "created_ts", 1),
                                    ("seen by", "seen_by", '["%s"]' % OWNER), ("saved by", "saved_by", '["%s"]' % FRIEND)):
            with self.subTest(what):
                mid = 3 if what == "sender" else 1
                code, out = self.check(f"update messages set {column}=? where client_message_id=? and recovery_status='live'", value, mid)
                self.assertEqual(code, 1, out)
                self.assertRegex(out, rf"{what}\s+\d+ compared\s+1 differ")
                self.assertIn(f"{CONV} message {mid}", out)

    def test_a_caption_the_case_does_not_show_is_noticed(self):
        code, out = self.check("update messages set text=null, details='{}' where client_message_id=3 and recovery_status='live'")
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"captions\s+1 compared\s+1 differ")

    def test_a_changed_media_id_or_key_is_noticed(self):
        for what, column, value in (("media IDs", "media_id", "AAAAAAAAAAAAAAAAAAAAA"), ("media keys", "key_b64", "AAAA")):
            with self.subTest(what):
                code, out = self.check(f"update message_media set {column}=?", value)
                self.assertEqual(code, 1, out)
                self.assertRegex(out, rf"{what}\s+1 compared\s+1 differ")
                self.assertNotIn(value, out, "media IDs and keys are never printed")

    def test_a_message_missing_from_the_case_or_invented_by_it_is_noticed(self):
        code, out = self.check("delete from messages where client_message_id=1 and recovery_status='live'")
        self.assertEqual(code, 1, out)
        self.assertIn("1 in the evidence but not in the case", out)
        code, out = self.check("update messages set recovery_status='live' where client_message_id=2")
        self.assertEqual(code, 1, out)
        self.assertIn("1 in the case but not in the evidence", out)


if __name__ == "__main__":
    unittest.main()
