"""The written report on Memories and My Eyes Only: what was found, where it stands, and no secret in print."""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from snapinsight import report  # noqa: E402
from snapinsight.server.app import Api  # noqa: E402
from test_vault import HASH_4821, ITEM_KEY, MASTER_IV, MASTER_KEY, OTHER_KEY  # noqa: E402
from test_vault_case import imported  # noqa: E402


class Report(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vaultreport_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def written(self, **how):
        imported(self.tmp, **how).close()
        self.case = os.path.join(self.tmp, "case", "case.snapinsight.db")
        return self.case

    def text(self):
        out = report.write_report(self.case, os.path.join(self.tmp, "report.html"), transcripts=False)
        return open(out, encoding="utf-8").read()

    def section(self, html):
        start = html.index("id='meo'")
        return html[start:html.index("<h2 id=", start + 10)]

    def test_the_report_says_what_the_vault_holds_and_where_its_record_stands(self):
        self.written()
        part = self.section(self.text())
        self.assertIn("My Eyes Only", part)
        self.assertIn("databases/memories.db", part, "where the record stands")
        self.assertIn("bcrypt", part)
        self.assertRegex(part, r"2 of 2|3 of 3|\d+ of \d+", "item keys unwrapped, of those wrapped")
        self.assertIn("not searched", part.lower())

    def test_no_secret_is_printed(self):
        self.written()
        api = Api(self.case)
        self.addCleanup(lambda: api.db().close())
        self.assertEqual(api.vault_check({"id": 1, "passcode": "4821"}), {"match": True})
        html = self.text()
        for secret in (HASH_4821, MASTER_KEY, MASTER_IV, ITEM_KEY, OTHER_KEY, ">4821<", " 4821 ", "4821."):
            self.assertNotIn(secret, html)
        part = self.section(html)
        self.assertIn("confirmed", part.lower(), "a passcode that was checked and fits is reported as such")
        self.assertIn("not printed", part.lower())

    def test_a_phone_without_a_vault_says_so(self):
        self.written(vault=False)
        self.assertIn("not set up", self.section(self.text()).lower())


if __name__ == "__main__":
    unittest.main()
