"""Hardening: crafted evidence must never hang, exhaust memory or drop whole results (location / identity parsers)."""
import json
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import time
import unittest
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight.parsers.ext import identity_friends as idf  # noqa: E402
from snapinsight.parsers.ext import stories_map_location as sml  # noqa: E402

BUDGET = 2.0
RUN = b"\x80" * 100_000 + b"\x01"


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="hard_loc_")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def path(self, rel):
        p = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        return p

    def db(self, rel, *stmts):
        c = sqlite3.connect(self.path(rel))
        for s in stmts:
            c.execute(s[0], s[1]) if isinstance(s, tuple) else c.execute(s)
        c.commit()
        c.close()


class VarintCap(unittest.TestCase):
    def test_identity_varint_rejects_overlong_run(self):
        with self.assertRaises(ValueError):
            idf._varint(b"\x80" * 20 + b"\x01", 0)

    def test_identity_pb_decode_overlong_run_is_fast_and_none(self):
        t = time.time()
        self.assertIsNone(idf.pb_decode(RUN))
        self.assertLess(time.time() - t, BUDGET)

    def test_stories_varint_rejects_overlong_run(self):
        with self.assertRaises(ValueError):
            sml._varint(b"\x80" * 20 + b"\x01", 0)

    def test_stories_pb_decode_overlong_run_is_fast_and_none(self):
        t = time.time()
        self.assertIsNone(sml.pb_decode(RUN))
        self.assertLess(time.time() - t, BUDGET)

    def test_valid_varints_still_decode(self):
        self.assertEqual(sml._varint(b"\xac\x02", 0), (300, 2))
        self.assertEqual(idf._varint(b"\xac\x02", 0), (300, 2))


class WalBounds(Base):
    def make(self, ps, frames):
        """frames: list of (page_no, dbsize_after_commit); tiny main db + crafted -wal."""
        rel = "databases/t.db"
        self.db(rel, "create table t(a)", "insert into t values (1)")
        s1, s2 = 11, 22
        wal = struct.pack(">8I", 0x377F0682, 3007000, ps, 0, s1, s2, 0, 0)
        for pg, dbsz in frames:
            wal += struct.pack(">6I", pg, dbsz, s1, s2, 0, 0) + b"\x00" * ps
        with open(self.path(rel) + "-wal", "wb") as fh:
            fh.write(wal)
        return rel

    def test_huge_db_size_in_commit_frame_does_not_allocate(self):
        rel = self.make(512, [(1, 2_000_000_000)])
        t = time.time()
        states = list(sml.wal_commit_states(self.root, rel))
        self.assertLess(time.time() - t, BUDGET)
        for _n, _f, p in states:
            if os.path.exists(p):
                self.assertLess(os.path.getsize(p), 64 * 1024 * 1024)

    def test_non_power_of_two_page_size_is_rejected(self):
        rel = self.make(1000, [(1, 1)])
        self.assertEqual(list(sml.wal_commit_states(self.root, rel)), [])

    def test_out_of_range_page_size_is_rejected(self):
        rel = self.make(256, [(1, 1)])
        self.assertEqual(list(sml.wal_commit_states(self.root, rel)), [])

    def test_number_of_commits_is_capped(self):
        rel = self.make(512, [(1, 1)] * 3000)
        got = 0
        for _ in sml.wal_commit_states(self.root, rel):
            got += 1
        self.assertLessEqual(got, 1000)

    def test_normal_wal_still_yields_states(self):
        rel = self.make(512, [(1, 1), (1, 1)])
        got = list(sml.wal_commit_states(self.root, rel))
        self.assertEqual([g[0] for g in got], [1, 2])


class ZlibCap(Base):
    def mbgl(self, *resources):
        rel = "files/mbgl-offline.db"
        self.db(rel, "create table resources(id integer primary key, url text, kind int, expires int, modified int, "
                     "accessed int, cache_key text, data blob, compressed int)",
                "create table tiles(id integer primary key, url_template text, pixel_ratio int, z int, x int, y int, "
                "expires int, modified int, etag text, data blob, compressed int, accessed int, must_revalidate int)",
                *[("insert into resources(url,cache_key,accessed,data,compressed) values (?,?,?,?,?)", r) for r in resources])

    def test_zip_bomb_row_is_skipped_not_inflated(self):
        bomb = zlib.compress(b"\x00" * (200 * 1024 * 1024), 9)
        self.mbgl(("x/getPlacesProfile", "place_service:1", 1, bomb, 1))
        t = time.time()
        rows = sml.map_place_profiles(self.root)
        self.assertLess(time.time() - t, 5)
        self.assertEqual(rows, [])

    def test_small_compressed_row_still_decodes(self):
        self.mbgl(("x/getPlacesProfile", "place_service:1", 1, zlib.compress(b"\x0a\x00"), 1))
        self.assertEqual(len(sml.map_place_profiles(self.root)), 1)

    def test_viewport_bomb_is_skipped(self):
        bomb = zlib.compress(b"\x00" * (200 * 1024 * 1024), 9)
        self.mbgl(("u", "viewport_info:10,10,12", 1, bomb, 1))
        rows = sml.map_viewports(self.root)
        self.assertEqual(rows, [])


class LocationsIsolation(Base):
    def setUp(self):
        super().setUp()
        sml._COPIES.clear()

    def seed_memory(self):
        self.db("databases/memories.db",
                "create table memories_snap(_id text, media_id text, create_time int, snap_capture_time int, "
                "time_zone_id text, latitude real, longitude real)",
                ("insert into memories_snap values ('a','m',1,1700000000000,'UTC',17.44,78.34)", ) if False else
                "insert into memories_snap values ('a','m',1,1700000000000,'UTC',17.44,78.34)")

    def mbgl_viewport(self, key):
        self.db("files/mbgl-offline.db",
                "create table resources(id integer primary key, url text, kind int, expires int, modified int, "
                "accessed int, cache_key text, data blob, compressed int)",
                "create table tiles(id integer primary key, url_template text, pixel_ratio int, z int, x int, y int, "
                "expires int, modified int, etag text, data blob, compressed int, accessed int, must_revalidate int)",
                ("insert into resources(url,cache_key,accessed,data,compressed) values (?,?,?,?,0)", ("u", key, 1, b"")))

    def test_huge_zoom_viewport_row_does_not_abort_locations(self):
        self.seed_memory()
        self.mbgl_viewport("viewport_info:1,1,1e9")
        got = sml.locations(self.root)
        self.assertTrue(any(abs(r["lat"] - 17.44) < 1e-6 for r in got))

    def test_nonfinite_zoom_viewport_row_is_skipped(self):
        self.mbgl_viewport("viewport_info:1,1,inf")
        self.assertEqual(sml.map_viewports(self.root), [])
        sml._COPIES.clear()
        self.assertEqual(sml.locations(self.root), [])

    def test_tile_math_rejects_bad_zoom(self):
        for z in (1e9, float("inf"), float("nan"), -1, 31):
            with self.assertRaises(ValueError):
                sml.tilexy_to_latlon(1, 1, z)
            with self.assertRaises(ValueError):
                sml.tile_bbox(z, 1, 1)
        self.assertAlmostEqual(sml.tilexy_to_latlon(0, 0, 0)[1], -180.0)

    def test_map_tiles_skips_bad_row(self):
        self.db("files/mbgl-offline.db",
                "create table resources(id integer primary key, url text, kind int, expires int, modified int, "
                "accessed int, cache_key text, data blob, compressed int)",
                "create table tiles(id integer primary key, url_template text, pixel_ratio int, z int, x int, y int, "
                "expires int, modified int, etag text, data blob, compressed int, accessed int, must_revalidate int)",
                "insert into tiles(url_template,z,x,y) values ('a/{z}',99999,1,1)",
                "insert into tiles(url_template,z,x,y) values ('b/{z}',3,1,1)")
        self.assertEqual(len(sml.map_tiles(self.root)), 1)

    def test_failing_source_does_not_discard_others_and_is_recorded(self):
        self.seed_memory()
        orig = sml.mixer_location

        def boom(root):
            raise RecursionError("deep")
        sml.mixer_location = boom
        self.addCleanup(setattr, sml, "mixer_location", orig)
        got = sml.locations(self.root)
        self.assertTrue(any(abs(r["lat"] - 17.44) < 1e-6 for r in got))
        self.assertTrue(any("mixer_location" in e for e in sml.LOCATION_ERRORS))

    def test_deeply_nested_media_package_json_does_not_abort(self):
        self.db("databases/media_packages", "create table media_package(data text, created_timestamp int)",
                ("insert into media_package values (?,1)", ("[" * 200000 + "]" * 200000,)),
                ("insert into media_package values (?,1)",
                 (json.dumps({"media": {"capture_location": {"lat": 1.5, "lon": 2.5, "timestamp": 5}}}),)))
        got = sml.media_package_locations(self.root)
        self.assertTrue(any(abs(r["lat"] - 1.5) < 1e-9 for r in got))


class IdentityRowRobustness(Base):
    def test_bad_base64_in_fidelius_row_is_skipped(self):
        rel = "databases/abc_fidelius.db"
        self.db(rel, "create table fidelius_friend_device_info(user_id text, their_out_beta text, mystique blob, version int)",
                "insert into fidelius_friend_device_info values ('u1','!!notbase64!!',x'00',1)",
                "insert into fidelius_friend_device_info values ('u2','AAAA',x'00',1)")
        rows = idf.extract_fidelius(self.root)
        self.assertTrue(any(r.get("user_id_encrypted") == "u2" for r in rows))

    def test_text_fidelius_keys_is_skipped(self):
        self.db("databases/main.db", "create table Friend(userId text, username text, fideliusKeys)",
                "insert into Friend values ('a','a','plain text')")
        idf.extract_fidelius(self.root)  # must not raise

    def test_non_dict_json_device_files_do_not_abort(self):
        self.path("files/x")
        with open(self.path("files/PersistedInstallation.a.json"), "w") as fh:
            fh.write("[1,2]")
        os.makedirs(os.path.join(self.root, "files", "Snapchat"), exist_ok=True)
        with open(self.path("files/Snapchat/device_token_3"), "w") as fh:
            fh.write('"a string"')
        idf.extract_device_files(self.root)  # must not raise


if __name__ == "__main__":
    unittest.main()
