"""The interface-flaw checker (tools/ux_audit.py): it covers every page, and finds no error on a synthetic case.

The second part opens windows for several minutes, so it runs only when SNAPINSIGHT_GUI_TESTS=1 is set."""
import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)


class Coverage(unittest.TestCase):
    def test_every_page_of_the_section_list_is_checked(self):
        with open(os.path.join(ROOT, "snapinsight", "server", "static", "app.js"), encoding="utf-8") as fh:
            nav = re.search(r"const NAV = \[(.*?)\n\];", fh.read(), re.S)[1]
        pages = re.findall(r'\["([a-z/]+)", "[^"]+", "[a-z]+"\]', nav)
        self.assertGreater(len(pages), 18, "the section list was read")
        with open(os.path.join(ROOT, "tools", "ux_audit.py"), encoding="utf-8") as fh:
            routes = re.findall(r'"([^"]+)"', re.search(r"DEFAULT_ROUTES = \[(.*?)\]", fh.read(), re.S)[1])
        self.assertEqual([p for p in pages if p not in routes], [])


@unittest.skipUnless(os.environ.get("SNAPINSIGHT_GUI_TESTS") == "1", "set SNAPINSIGHT_GUI_TESTS=1 to run the window-based interface checks")
class InterfaceChecks(unittest.TestCase):
    def test_no_interface_errors_on_any_page(self):
        from test_e2e import build_tree
        from snapinsight import ingest
        tmp = tempfile.mkdtemp()
        ev = build_tree(tmp)
        case = ingest.run(ev, os.path.join(tmp, "case"), {}, logger=lambda m: None)
        out = os.path.join(tmp, "ux.json")
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "ux_audit.py"), os.path.dirname(case), "--widths", "1366x768,1100x760", "--out", out],
                           capture_output=True, text=True, timeout=1800)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
