"""The vault from the command line: the same steps as the page, with the same rule that a secret is shown only when
the examiner asks for it, and every use is written to the custody log."""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from snapinsight import ingest, vaultcmd  # noqa: E402
from test_vault import HASH_0007, HASH_4821, MASTER_IV, MASTER_KEY  # noqa: E402
from tests_support_vault import build  # noqa: E402


class Command(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vaultcmd_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.case_dir = os.path.join(self.tmp, "case")
        ingest.run(build(self.tmp), self.case_dir, options={"recover": False}, logger=lambda s: None, stages=["memories"])
        self.db = os.path.join(self.case_dir, "case.snapinsight.db")
        self.said = []

    def run_it(self, **how):
        code = vaultcmd.run(self.db, out=self.said.append, **how)
        return code, "\n".join(self.said)

    def custody(self):
        con = sqlite3.connect(self.db)
        try:
            return [r[0] for r in con.execute("select action from custody order by rowid")]
        finally:
            con.close()

    def test_the_status_names_the_record_without_any_secret(self):
        code, text = self.run_it()
        self.assertEqual(code, 0)
        self.assertIn("Record 1", text)
        self.assertIn("live", text)
        self.assertIn("bcrypt, cost 4", text)
        self.assertIn("not searched", text)
        self.assertRegex(text, r"Items in the vault: 2\b")
        self.assertNotIn(HASH_4821, text)
        self.assertNotIn(MASTER_KEY, text)

    def test_a_search_finds_the_code_and_does_not_print_it_unless_asked(self):
        # a code people often choose stands early in the search order, so the whole search is a few dozen tries
        tmp = tempfile.mkdtemp(prefix="vaultcmd_common_")
        self.addCleanup(shutil.rmtree, tmp, True)
        ingest.run(build(tmp, record=(HASH_0007, MASTER_KEY + "\n", MASTER_IV + "\n")), os.path.join(tmp, "case"),
                   options={"recover": False}, logger=lambda s: None, stages=["memories"])
        self.db = os.path.join(tmp, "case", "case.snapinsight.db")
        code, text = self.run_it(search=True)
        self.assertEqual(code, 0)
        self.assertIn("a four-digit passcode", text)
        self.assertNotIn("0007", text)
        self.assertIn("vault-passcode-search", self.custody())
        self.said.clear()
        _, text = self.run_it(show=True)
        self.assertIn("passcode value: 0007", text, "shown when the examiner asks")

    def test_a_given_code_is_checked(self):
        code, text = self.run_it(check="0000")
        self.assertEqual(code, 4, "a code that does not match is an answer, with its own exit status")
        self.assertIn("does not match", text)
        self.said.clear()
        code, text = self.run_it(check="4821")
        self.assertEqual(code, 0)
        self.assertIn("matches", text)
        self.assertNotIn("4821", text)
        self.assertEqual(self.custody().count("vault-passcode-check"), 2)

    def test_a_list_of_candidates_is_tried(self):
        words = os.path.join(self.tmp, "words.txt")
        with open(words, "w", encoding="utf-8") as fh:
            fh.write("hunter2\nnot this one either\n4821\n")
        code, text = self.run_it(wordlist=words)
        self.assertEqual(code, 0)
        self.assertIn("found", text)
        self.assertIn("3 candidates", text)

    def test_the_hash_is_saved_as_stored_for_other_software_and_the_export_is_logged(self):
        out = os.path.join(self.tmp, "hash.txt")
        code, text = self.run_it(export_hash=out)
        self.assertEqual(code, 0)
        self.assertEqual(open(out, encoding="ascii").read(), HASH_4821 + "\n")
        self.assertNotIn(HASH_4821, text)
        self.assertIn("vault-hash-exported", self.custody())
        code, text = self.run_it(export_hash=out)
        self.assertEqual(code, 2, "an existing file is never overwritten")

    def test_a_case_without_a_vault_says_so(self):
        tmp = tempfile.mkdtemp(prefix="vaultcmd_none_")
        self.addCleanup(shutil.rmtree, tmp, True)
        ingest.run(build(tmp, vault=False), os.path.join(tmp, "case"), options={"recover": False}, logger=lambda s: None, stages=["memories"])
        said = []
        code = vaultcmd.run(os.path.join(tmp, "case", "case.snapinsight.db"), out=said.append, search=True)
        self.assertEqual(code, 0)
        self.assertIn("not set up", "\n".join(said))


if __name__ == "__main__":
    unittest.main()
