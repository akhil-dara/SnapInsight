"""Places: coordinates grouped into places, named from the evidence, exported as KML / GeoJSON / CSV."""
import csv
import io
import json
import os
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight import places  # noqa: E402

KML = "{http://www.opengis.net/kml/2.2}"
BASE = (38.7100, -9.1400)


def pt(i, dlat=0.0, dlon=0.0, kind="memory", ts=1_765_000_000_000, place=None, source="databases/memories.db:memories_snap:1"):
    return {"id": i, "lat": BASE[0] + dlat, "lon": BASE[1] + dlon, "ts": ts, "kind": kind, "accuracy": None,
            "label": "device owner (saved snap)", "ref": "Memories snap capture location", "confidence": "high",
            "source": source, "place": place}


class Clustering(unittest.TestCase):
    def test_close_points_form_one_place_and_far_points_another(self):
        pts = [pt(1), pt(2, 0.0004), pt(3, 0.0, 0.0005), pt(4, 0.02)]       # 0-55 m apart, and one 2.2 km away
        got = places.cluster(pts, radius_m=200)
        self.assertEqual(sorted(p["n"] for p in got), [1, 3])
        big = max(got, key=lambda p: p["n"])
        self.assertEqual(sorted(big["point_ids"]), [1, 2, 3])
        self.assertLess(places.distance_m((big["lat"], big["lon"]), BASE), 60)

    def test_place_keeps_first_last_and_sources(self):
        got = places.cluster([pt(1, ts=10), pt(2, 0.0001, ts=30, kind="received snap"), pt(3, ts=20)], radius_m=200)[0]
        self.assertEqual((got["first_ts"], got["last_ts"]), (10, 30))
        self.assertEqual(got["kinds"], {"memory": 2, "received snap": 1})


class Naming(unittest.TestCase):
    def test_a_place_named_by_the_phone_names_the_points_around_it(self):
        pts = [pt(1), pt(2, 0.0003), pt(3, 0.0001, kind="place opened", place="Riverside Cafe", source="files/mbgl-offline.db:resources:9")]
        got = places.cluster(pts, radius_m=200)[0]
        self.assertEqual(got["name"], "Riverside Cafe")
        self.assertEqual(got["name_basis"], "DATA")
        self.assertIn("Snap Map", got["name_from"])

    def test_an_area_name_from_the_map_is_marked_as_an_inference(self):
        area = pt(9, 0.03, kind="map area viewed", place="Old Harbour", source="files/mbgl-offline.db:resources:2")
        got = [p for p in places.cluster([pt(1), area], radius_m=200) if 1 in p["point_ids"]][0]
        self.assertEqual(got["name"], "near Old Harbour")
        self.assertEqual(got["name_basis"], "INFER")

    def test_no_name_is_invented(self):
        got = places.cluster([pt(1)], radius_m=200)[0]
        self.assertIsNone(got["name"])


class Export(unittest.TestCase):
    def setUp(self):
        self.pts = [pt(1, place="Tom & Jerry's <Cafe>", kind="place opened"), pt(2, 0.0002), pt(3, 0.05, ts=None)]
        self.places = places.cluster(self.pts, radius_m=200)

    def test_kml_is_valid_and_has_every_point_and_place(self):
        doc = ET.fromstring(places.to_kml(self.pts, self.places, title="Case DEMO-0427"))
        marks = doc.findall(f".//{KML}Placemark")
        self.assertEqual(len(marks), len(self.pts) + len(self.places))
        self.assertTrue(any("Tom & Jerry's <Cafe>" in (m.findtext(f"{KML}name") or "") for m in marks))
        self.assertEqual(len(doc.findall(f".//{KML}TimeStamp")), 2, "points without a time get no TimeStamp")
        lon, lat, *_ = doc.find(f".//{KML}Placemark/{KML}Point/{KML}coordinates").text.split(",")
        self.assertAlmostEqual(float(lat), BASE[0], places=3)             # KML order is longitude, latitude (a centre, so not exact)

    def test_geojson_and_csv(self):
        gj = json.loads(places.to_geojson(self.pts, self.places))
        self.assertEqual(gj["type"], "FeatureCollection")
        self.assertEqual(len(gj["features"]), len(self.pts))
        self.assertEqual(gj["features"][0]["geometry"]["coordinates"][:2], [self.pts[0]["lon"], self.pts[0]["lat"]])
        rows = list(csv.DictReader(io.StringIO(places.to_csv(self.pts, self.places))))
        self.assertEqual(len(rows), len(self.pts))
        self.assertIn("place", rows[0])
        self.assertIn("source", rows[0])


if __name__ == "__main__":
    unittest.main()


class PlacesApi(unittest.TestCase):
    def test_case_keeps_names_and_the_api_groups_and_exports(self):
        import tempfile
        from snapinsight.case import Case
        from snapinsight.server.app import Api
        path = os.path.join(tempfile.mkdtemp(), "case.snapinsight.db")
        c = Case(path)
        rows = [(1_765_000_000_000, BASE[0], BASE[1], None, "memory", "device owner (saved snap)", "Memories snap capture location", "high", "databases/memories.db:memories_snap:1", None),
                (1_765_000_100_000, BASE[0] + 0.0002, BASE[1], None, "place opened", "place viewed", "place profile opened on Snap Map", "n/a", "files/mbgl-offline.db:resources:9", "Riverside Cafe"),
                (1_765_000_200_000, BASE[0] + 0.05, BASE[1], 18.0, "received snap", "snap sender", "snap capture location", "high", "databases/arroyo.db:conversation_message:5", None)]
        c.db.executemany("insert into locations(ts,lat,lon,accuracy,kind,label,ref,confidence,source,place) values(?,?,?,?,?,?,?,?,?,?)", rows)
        c.commit()
        api = Api(path)
        d = api.locations({})
        self.assertEqual(len(d["items"]), 3)
        self.assertEqual(len(d["places"]), 2)
        self.assertEqual(d["places"][0]["name"], "Riverside Cafe")
        k = api.locations_export({"fmt": "kml"})
        self.assertTrue(k["filename"].endswith(".kml"))
        ET.fromstring(k["text"])
        self.assertEqual(json.loads(api.locations_export({"fmt": "geojson"})["text"])["type"], "FeatureCollection")
        self.assertIn("time_utc", api.locations_export({"fmt": "csv"})["text"].splitlines()[0])

    def test_an_older_case_gets_the_place_column(self):
        import sqlite3
        import tempfile
        from snapinsight.case import Case
        path = os.path.join(tempfile.mkdtemp(), "case.snapinsight.db")
        old = sqlite3.connect(path)
        old.execute("create table locations(id INTEGER PRIMARY KEY, ts INTEGER, lat REAL, lon REAL, accuracy REAL, kind TEXT, label TEXT, ref TEXT, confidence TEXT, source TEXT)")
        old.commit()
        old.close()
        c = Case(path)
        self.assertIn("place", {r[1] for r in c.db.execute("pragma table_info(locations)")})


class Together(unittest.TestCase):
    H = 3_600_000
    A = "11111111-2222-4333-8444-555555555555"
    B = "66666666-7777-4888-9999-aaaaaaaaaaaa"

    def snap(self, i, who, t, dlat=0.0):
        return pt(i, dlat, kind="received snap", ts=t, source=f"databases/arroyo.db:conversation_message:{i}") | {"label": f"snap sender ({who})"}

    def test_two_people_at_one_place_within_hours_were_together(self):
        t = 1_765_000_000_000
        pts = [pt(1, ts=t), self.snap(2, self.A, t + self.H), self.snap(3, self.B, t + 50 * self.H),
               self.snap(4, self.B, t + self.H, dlat=0.05)]
        got = places.together(pts, places.cluster(pts, radius_m=200))
        self.assertEqual(len(got), 1)
        g = got[0]
        self.assertEqual(sorted(p["who"] for p in g["people"]), sorted(["owner", self.A]))
        self.assertEqual((g["start"], g["end"]), (t, t + self.H))
        self.assertEqual(sorted(g["point_ids"]), [1, 2])
        self.assertEqual(g["basis"], "INFER")

    def test_one_person_alone_or_only_map_views_is_not_together(self):
        t = 1_765_000_000_000
        alone = [self.snap(1, self.A, t), self.snap(2, self.A, t + self.H)]
        self.assertEqual(places.together(alone, places.cluster(alone)), [])
        viewed = [pt(1, ts=t), pt(2, ts=t + self.H, kind="map area viewed", place="Northport")]
        self.assertEqual(places.together(viewed, places.cluster(viewed)), [], "viewing an area on the map is not being there")


class Movements(unittest.TestCase):
    A = Together.A

    def test_a_persons_positions_in_time_order_with_place_names(self):
        t = 1_765_000_000_000
        pts = [Together.snap(None, 2, self.A, t + 7_200_000), Together.snap(None, 1, self.A, t),
               Together.snap(None, 3, self.A, t + 9_000_000, dlat=0.05), pt(4, ts=t)]
        pl = places.cluster(pts, radius_m=200)
        mv = places.movements(pts, pl, self.A)
        self.assertEqual([m["id"] for m in mv], [1, 2, 3])
        self.assertEqual(mv[0]["place_id"], mv[1]["place_id"])
        self.assertNotEqual(mv[1]["place_id"], mv[2]["place_id"])
        self.assertEqual([m["id"] for m in places.movements(pts, pl, "owner")], [4])

    def test_kml_track_for_one_person(self):
        t = 1_765_000_000_000
        pts = [Together.snap(None, 1, self.A, t), Together.snap(None, 2, self.A, t + 3_600_000, dlat=0.02)]
        pl = places.cluster(pts, radius_m=200)
        doc = ET.fromstring(places.to_kml(places.movements(pts, pl, self.A), pl, title="Movements", track=True))
        self.assertEqual(len(doc.findall(f".//{KML}LineString")), 1, "the points joined in time order")


class VenueLabels(unittest.TestCase):
    OWNER = "00000000-0000-4000-8000-0000000000aa"
    A = Together.A
    B = Together.B

    def msg(self, i, who, t, name, ref="ref-1"):
        return {"id": i, "sender_id": who, "created_ts": t, "conv_id": "c1", "recovery_status": "live",
                "source": f"databases/arroyo.db:conversation_message:{i}", "place_stickers": [{"name": name, "place_ref": ref}]}

    def test_each_labelled_snap_is_a_dated_visit_for_its_sender(self):
        t = 1_765_000_000_000
        v = places.venue_visits([self.msg(1, self.A, t, "Hill Vale"), self.msg(2, self.OWNER, t + 1, "City Exhibition Hall", "ref-2")], self.OWNER)
        self.assertEqual([(x["who"], x["name"]) for x in v], [(self.A, "Hill Vale"), ("owner", "City Exhibition Hall")])
        self.assertEqual(v[0]["basis"], "DATA")
        self.assertEqual(v[0]["presence_basis"], "INFER")

    def test_same_venue_within_hours_is_together(self):
        t = 1_765_000_000_000
        v = places.venue_visits([self.msg(1, self.A, t, "Harbour Baths"), self.msg(2, self.B, t + 3_600_000, "Harbour Baths"),
                                 self.msg(3, self.B, t + 100 * 3_600_000, "Harbour Baths")], self.OWNER)
        g = places.venue_together(v)
        self.assertEqual(len(g), 1)
        self.assertEqual(sorted(p["who"] for p in g[0]["people"]), sorted([self.A, self.B]))
        self.assertEqual(g[0]["place"], "Harbour Baths")


class GazetteerNames(unittest.TestCase):
    def test_a_town_named_in_a_label_gives_an_approximate_position(self):
        from tests_support_gazetteer import small_gazetteer
        gz = small_gazetteer()
        hit = gz.find_in_text("Harbour Hotel Northport, Riverside")
        self.assertEqual(hit["name"], "Northport")
        self.assertIsNone(gz.find_in_text("Hill Vale"))


class MorePositionSources(unittest.TestCase):
    def test_camera_capture_positions_from_media_packages(self):
        import json as _json, sqlite3, tempfile
        from snapinsight.parsers.ext import stories_map_location as sml
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "databases"))
        c = sqlite3.connect(os.path.join(root, "databases", "media_packages"))
        c.execute("create table media_package(_id integer primary key, session_id text, data blob, state text, created_timestamp integer, release_callsite text)")
        pkg = {"media": {"capture_timestamp": 1765000000000, "capture_location": {"lat": 38.7120001, "lon": -9.1300002, "altitude": 540.0,
                                                                             "horizontal_accuracy": 12.0, "timestamp": 1764999990000}}}
        c.execute("insert into media_package values(1,'s',?,'DONE',1765000000500,'x')", (_json.dumps(pkg).encode(),))
        c.execute("insert into media_package values(2,'s2',?,'DONE',1765000000600,'x')", (_json.dumps({"media": {}}).encode(),))
        c.commit(); c.close()
        got = sml.media_package_locations(root)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["state"], "current")
        self.assertAlmostEqual(got[0]["lat"], 38.7120001)
        self.assertEqual(got[0]["accuracy_m"], 12.0)
        self.assertIn("media_packages:media_package:1", got[0]["_source"])
        self.assertTrue(got[0]["timestamp"].startswith("2025-12-06"))

    def test_one_snap_sent_to_many_chats_is_one_visit(self):
        t = 1_765_000_000_000
        rows = [{"id": i, "sender_id": "me", "created_ts": t + i, "conv_id": f"c{i}", "recovery_status": "live", "source": "s",
                 "place_stickers": [{"name": "Harbour Baths", "place_ref": "r1"}]} for i in range(20)]
        v = places.venue_visits(rows, "me")
        self.assertEqual(len(v), 1)
        self.assertEqual(v[0]["sent_to"], 20)
        self.assertEqual(len(v[0]["message_ids"]), 20)

    def test_capture_positions_in_rows_the_log_removed_are_earlier_versions(self):
        import json as _json, shutil, sqlite3, tempfile
        from snapinsight.parsers.ext import stories_map_location as sml
        work, root = tempfile.mkdtemp(), tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "databases"))
        src = os.path.join(work, "media_packages")
        c = sqlite3.connect(src)
        c.execute("create table media_package(_id integer primary key, session_id text, data blob, state text, created_timestamp integer, release_callsite text)")
        pkg = {"media": {"capture_location": {"lat": 38.72, "lon": -9.15, "horizontal_accuracy": 64.0, "timestamp": 1764999990000.0}}}
        c.execute("insert into media_package values(1,'s',?,'DONE',1765000000500,'x')", (_json.dumps(pkg).encode(),))
        c.commit()
        c.execute("pragma journal_mode=wal")
        c.execute("pragma wal_autocheckpoint=0")
        c.execute("delete from media_package where _id=1")          # the app removes the package after the upload
        c.commit()
        for ext in ("", "-wal"):                                     # copy while open: the deletion stays in the log
            shutil.copy(src + ext, os.path.join(root, "databases", "media_packages" + ext))
        c.close()
        got = sml.media_package_locations(root)
        self.assertEqual(len(got), 1)
        self.assertIn("earlier version", got[0]["state"])
        self.assertAlmostEqual(got[0]["lat"], 38.72)

