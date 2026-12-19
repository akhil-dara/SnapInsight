"""Offline place names from the bundled GeoNames list: the nearest town or neighbourhood to a place."""
import gzip
import importlib.util
import io
import os
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from snapinsight import gazetteer, places  # noqa: E402

# geonameid, name, asciiname, alternatenames, lat, lon, class, code, cc, cc2, admin1, admin2, admin3, admin4, pop, elev, dem, tz, date
RAW = [
    ["1", "Gachibowli", "Gachibowli", "", "17.44010", "78.34890", "P", "PPLX", "IN", "", "40", "", "", "", "40000", "", "540", "Asia/Kolkata", "2024-01-01"],
    ["2", "Hyderabad", "Hyderabad", "", "17.38405", "78.45636", "P", "PPLA", "IN", "", "40", "", "", "", "3597816", "", "536", "Asia/Kolkata", "2024-01-01"],
    ["3", "Vijayawada", "Vijayawada", "", "16.50745", "80.64660", "P", "PPL", "IN", "", "02", "", "", "", "1048240", "", "20", "Asia/Kolkata", "2024-01-01"],
    ["4", "Mumbai", "Mumbai", "", "19.07283", "72.88261", "P", "PPLA", "IN", "", "16", "", "", "", "12691836", "", "8", "Asia/Kolkata", "2024-01-01"],
    ["5", "Kegaon", "Kegaon", "", "18.94400", "72.92680", "P", "PPL", "IN", "", "16", "", "", "", "7485", "", "8", "Asia/Kolkata", "2024-01-01"],
    ["6", "Narsingi", "Narsingi", "", "17.39000", "78.35000", "P", "PPL", "IN", "", "40", "", "", "", "9449", "", "540", "Asia/Kolkata", "2024-01-01"],
]
ADMIN1 = "IN.40\tTelangana\tTelangana\t1254788\nIN.02\tAndhra Pradesh\tAndhra Pradesh\t1278629\nIN.16\tMaharashtra\tMaharashtra\t1264418\n"


def build(tmp):
    zp = os.path.join(tmp, "cities1000.zip")
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("cities1000.txt", "\n".join("\t".join(r) for r in RAW) + "\n")
    ap = os.path.join(tmp, "admin1CodesASCII.txt")
    open(ap, "w", encoding="utf-8").write(ADMIN1)
    spec = importlib.util.spec_from_file_location("build_gazetteer", os.path.join(ROOT, "tools", "build_gazetteer.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = os.path.join(tmp, "places.tsv.gz")
    mod.build(zp, ap, out)
    return out


class Gazetteer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = build(tempfile.mkdtemp())
        cls.gz = gazetteer.Gazetteer(cls.path)

    def test_builder_keeps_name_place_state_and_country(self):
        rows = gzip.open(self.path, "rt", encoding="utf-8").read().splitlines()
        self.assertEqual(len(rows), 6)
        self.assertIn("Telangana", rows[0] + rows[1])

    def test_nearest_town_with_distance(self):
        hit = self.gz.nearest(17.4405, 78.3495)
        self.assertEqual(hit["label"], "Gachibowli, Telangana, IN")
        self.assertLess(hit["distance_m"], 120)
        self.assertEqual(self.gz.nearest(16.51, 80.65)["label"], "Vijayawada, Andhra Pradesh, IN")

    def test_a_point_inside_a_big_city_is_named_after_the_city(self):
        hit = self.gz.nearest(18.9440, 72.8231)            # 15.6 km from Mumbai's listed centre, 10.9 km from a small town
        self.assertEqual(hit["label"], "Mumbai, Maharashtra, IN")
        hit = self.gz.nearest(17.4000, 78.4000)            # 6 km inside Hyderabad's reach; a small locality 5 km away
        self.assertEqual(hit["label"], "Hyderabad, Telangana, IN")
        self.assertEqual(hit["locality"]["name"], "Narsingi")

    def test_nothing_named_far_from_any_town(self):
        self.assertIsNone(self.gz.nearest(0.5, -30.0))

    def test_places_use_it_after_what_the_phone_says(self):
        pts = [{"id": 1, "lat": 17.4405, "lon": 78.3495, "ts": 1, "kind": "memory", "place": None, "source": "s"},
               {"id": 2, "lat": 17.4402, "lon": 78.3490, "ts": 2, "kind": "map area viewed", "place": "Hyderabad", "source": "m"}]
        pl = places.cluster(pts, radius_m=200, gazetteer=self.gz)[0]
        self.assertEqual(pl["name"], "near Gachibowli, Telangana, IN")
        self.assertEqual(pl["name_basis"], "INFER")
        self.assertIn("GeoNames", pl["name_from"])
        self.assertEqual(pl["area"], "Hyderabad", "the Snap Map area name is kept next to it")
        opened = pts + [{"id": 3, "lat": 17.4404, "lon": 78.3494, "ts": 3, "kind": "place opened", "place": "Cafe Niloufer", "source": "p"}]
        self.assertEqual(places.cluster(opened, radius_m=200, gazetteer=self.gz)[0]["name"], "Cafe Niloufer")


if __name__ == "__main__":
    unittest.main()
