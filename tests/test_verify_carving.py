"""tools/verify_carving.py finds every recovered message in the raw bytes, at the page and offset stated for it."""
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from test_e2e import build_tree  # noqa: E402

from snapinsight import ingest  # noqa: E402


class AtTheStatedPlace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.evidence = build_tree(cls.tmp)
        cls.case = ingest.run(cls.evidence, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None)
        with sqlite3.connect(cls.case) as c:
            cls.mid, cls.source = c.execute("select id, source from messages where recovery_status='deleted'").fetchone()
        c.close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def check(self, source):
        with sqlite3.connect(self.case) as c:
            c.execute("update messages set source=? where id=?", (source, self.mid))
        c.close()
        r = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tools", "verify_carving.py"), self.case, self.evidence],
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        return r.returncode, r.stdout + r.stderr

    def test_a_recovered_message_stands_where_the_case_says(self):
        code, out = self.check(self.source)
        self.assertEqual(code, 0, out)
        self.assertIn("found at the stated page and offset", out)

    def test_a_wrong_offset_or_page_is_reported(self):
        self.assertRegex(self.source, r"0x[0-9a-f]+")
        for wrong in (re.sub(r"0x[0-9a-f]+", "0x8", self.source), re.sub(r"page \d+", "page 1", self.source)):
            with self.subTest(wrong):
                code, out = self.check(wrong)
                self.assertEqual(code, 1, out)
                self.assertIn(f"message {self.mid}", out)


if __name__ == "__main__":
    unittest.main()
