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
RAW = [                                                          # invented towns in the open ocean
    ["1", "Riverside", "Riverside", "", "-17.44000", "-21.65000", "P", "PPLX", "ZZ", "", "40", "", "", "", "40000", "", "5", "UTC", "2024-01-01"],
    ["2", "Northport", "Northport", "", "-17.38400", "-21.54250", "P", "PPLA", "ZZ", "", "40", "", "", "", "3600000", "", "5", "UTC", "2024-01-01"],
    ["3", "Southbay", "Southbay", "", "-16.51000", "-19.35000", "P", "PPL", "ZZ", "", "02", "", "", "", "1000000", "", "5", "UTC", "2024-01-01"],
    ["4", "Westhaven", "Westhaven", "", "-19.07300", "-27.11750", "P", "PPLA", "ZZ", "", "16", "", "", "", "12700000", "", "5", "UTC", "2024-01-01"],
    ["5", "Oldmill", "Oldmill", "", "-18.94400", "-27.07300", "P", "PPL", "ZZ", "", "16", "", "", "", "7500", "", "5", "UTC", "2024-01-01"],
    ["6", "Fernhill", "Fernhill", "", "-17.39000", "-21.64900", "P", "PPL", "ZZ", "", "40", "", "", "", "9400", "", "5", "UTC", "2024-01-01"],
]
ADMIN1 = "ZZ.40\tNorth Region\tNorth Region\t1\nZZ.02\tSouth Region\tSouth Region\t2\nZZ.16\tWest Region\tWest Region\t3\n"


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
        self.assertIn("North Region", "".join(rows))

    def test_nearest_town_with_distance(self):
        hit = self.gz.nearest(-17.4405, -21.6495)
        self.assertEqual(hit["label"], "Riverside, North Region, ZZ")
        self.assertLess(hit["distance_m"], 120)
        self.assertEqual(self.gz.nearest(-16.512, -19.352)["label"], "Southbay, South Region, ZZ")

    def test_a_point_inside_a_big_city_is_named_after_the_city(self):
        hit = self.gz.nearest(-18.9440, -27.1770)        # 15.6 km from Westhaven's listed centre, 10.9 km from a small town
        self.assertEqual(hit["label"], "Westhaven, West Region, ZZ")
        hit = self.gz.nearest(-17.4000, -21.6000)        # 6 km inside Northport's reach; a small locality 5 km away
        self.assertEqual(hit["label"], "Northport, North Region, ZZ")
        self.assertEqual(hit["locality"]["name"], "Fernhill")

    def test_nothing_named_far_from_any_town(self):
        self.assertIsNone(self.gz.nearest(0.5, -30.0))

    def test_places_use_it_after_what_the_phone_says(self):
        pts = [{"id": 1, "lat": -17.4405, "lon": -21.6495, "ts": 1, "kind": "memory", "place": None, "source": "s"},
               {"id": 2, "lat": -17.4402, "lon": -21.6500, "ts": 2, "kind": "map area viewed", "place": "Northport", "source": "m"}]
        pl = places.cluster(pts, radius_m=200, gazetteer=self.gz)[0]
        self.assertEqual(pl["name"], "near Riverside, North Region, ZZ")
        self.assertEqual(pl["name_basis"], "INFER")
        self.assertIn("GeoNames", pl["name_from"])
        self.assertEqual(pl["area"], "Northport", "the Snap Map area name is kept next to it")
        opened = pts + [{"id": 3, "lat": -17.4404, "lon": -21.6496, "ts": 3, "kind": "place opened", "place": "Riverside Cafe", "source": "p"}]
        self.assertEqual(places.cluster(opened, radius_m=200, gazetteer=self.gz)[0]["name"], "Riverside Cafe")


if __name__ == "__main__":
    unittest.main()
