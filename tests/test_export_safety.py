"""Evidence text written to exports is shown as text, never run: KML descriptions (HTML in Google Earth) and CSV
cells (formulas in spreadsheets)."""
import csv
import io
import os
import re
import shutil
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from snapinsight import places  # noqa: E402

KML = "{http://www.opengis.net/kml/2.2}"
EVIL = '<img src="http://example.com/beacon.png">'
FORMULA = '=HYPERLINK("http://example.com/x","click")'


def pt(i, **kw):
    p = {"id": i, "lat": 38.71, "lon": -9.14, "ts": 1_765_000_000_000, "kind": "place opened", "accuracy": None,
         "label": "place viewed", "ref": "place profile", "confidence": "high", "source": "files/mbgl-offline.db:resources:1", "place": None}
    p.update(kw)
    return p


class KmlIsText(unittest.TestCase):
    def test_description_html_is_escaped_for_google_earth(self):
        pts = [pt(1, place=EVIL, label=EVIL)]
        doc = ET.fromstring(places.to_kml(pts, places.cluster(pts)))
        for d in doc.iter(f"{KML}description"):
            self.assertNotIn("<img", d.text or "", "Google Earth would render this as HTML")
        self.assertTrue(any("&lt;img" in (d.text or "") for d in doc.iter(f"{KML}description")))


class CsvIsText(unittest.TestCase):
    def test_places_csv_cells_cannot_start_a_formula(self):
        rows = list(csv.DictReader(io.StringIO(places.to_csv([pt(1, label=FORMULA, place="+1 caller", source="@SUM(1)")], []))))
        self.assertEqual(rows[0]["whose"], "'" + FORMULA)
        self.assertEqual(rows[0]["source"], "'@SUM(1)")
        self.assertEqual(rows[0]["latitude"], "38.71", "numbers stay numbers")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_page_csv_export_cells_cannot_start_a_formula(self):
        src = open(os.path.join(ROOT, "snapinsight", "server", "static", "ux.js"), encoding="utf-8").read()
        fn = re.search(r"function csvCell\(v\) \{.*?\n\}", src, re.S)
        self.assertIsNotNone(fn, "csvCell must live in ux.js")
        out = subprocess.run(["node", "-e", fn.group(0) + "; console.log(JSON.stringify([csvCell('=1+1'), csvCell('-2'), csvCell('a,b'), csvCell(12), csvCell(-3.5), csvCell(null)]))"],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.strip(), '["\'=1+1","\'-2","\\"a,b\\"","12","-3.5",""]')


if __name__ == "__main__":
    unittest.main()
