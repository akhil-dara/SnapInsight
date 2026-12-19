"""Ground-truth tests for the deleted-record carver (synthetic data only).

Part 1 runs a small-N version of tools/carver_benchmark.py and asserts the
invariants that must always hold (no false positives above low confidence, no
deleted/superseded confusion, nothing invented after secure_delete / VACUUM)
plus per-scenario recall floors set from measured values.

Part 2 holds one focused regression test per defect the benchmark exposed.

Run:  python -m unittest discover -s tests -v
"""
import os
import random
import re
import shutil
import sqlite3
import struct
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import carver_benchmark as cb  # noqa: E402
from snapinsight.sqlite_forensics import RecordCarver, open_copy, read_header  # noqa: E402

N = 120
SEED = 20240601
# (scenario, page size) pairs of the small run.  4096 covers every scenario; the other page sizes
# repeat the ones whose behaviour depends on page geometry.
PLAN = [(sid, 4096) for sid in cb.SCENARIOS] + \
       [(sid, 1024) for sid in ("S03", "S04", "S06b", "S08")] + \
       [(sid, 65536) for sid in ("S03", "S04")]

# Recall floors.  "any" / "high": distinct deleted keys recovered with all 13 values exact, at any
# confidence / at high confidence, divided by the rows deleted.  "evidence": deleted keys with any
# correct evidence (exact row, truncated row or key-only index entry).  Each floor is the value
# measured with N=120, seed=20240601 (lowest of SQLite 3.37.2, 3.45.3 and 3.50.4) minus 0.05.
# A scenario not listed has no floor (nothing is recoverable by design).
RECALL_FLOOR = {
    "S01@4096": {"any": 0.95, "high": 0.95, "evidence": 0.95},   # measured 1.00/1.00/1.00
    "S02@4096": {"any": 0.95, "high": 0.95, "evidence": 0.95},   # measured 1.00/1.00/1.00
    "S03@4096": {"any": 0.95, "high": 0.95, "evidence": 0.95},   # measured 1.00/1.00/1.00
    "S04@4096": {"any": 0.95, "high": 0.00, "evidence": 0.95},   # measured 1.00/0.00/1.00
    "S05@4096": {"any": 0.63, "high": 0.50, "evidence": 0.95},   # measured 0.68/0.55/1.00
    "S06a@4096": {"any": 0.95, "high": 0.95, "evidence": 0.95},   # measured 1.00/1.00/1.00
    "S06b@4096": {"any": 0.24, "high": 0.00, "evidence": 0.91},   # measured 0.29/0.00/0.96
    "S07a@4096": {"any": 0.95, "high": 0.95, "evidence": 0.95},   # measured 1.00/1.00/1.00
    "S07b@4096": {"any": 0.86, "high": 0.00, "evidence": 0.95},   # measured 0.91/0.00/1.00
    "S08@4096": {"any": 0.41, "high": 0.17, "evidence": 0.90},   # measured 0.46/0.22/0.95
    "S09b@4096": {"any": 0.95, "high": 0.95, "evidence": 0.95},   # measured 1.00/1.00/1.00
    "S10a@4096": {"any": 0.29, "high": 0.00, "evidence": 0.95},   # measured 0.34/0.00/1.00
    "S13a@4096": {"any": 0.95, "high": 0.95, "evidence": 0.95},   # measured 1.00/1.00/1.00
    "S13b@4096": {"any": 0.71, "high": 0.19, "evidence": 0.95},   # measured 0.76/0.24/1.00
    "S14@4096": {"any": 0.95, "high": 0.00, "evidence": 0.95},   # measured 1.00/0.00/1.00
    "S12@4096": {"any": 0.61, "high": 0.29, "evidence": 0.95},   # measured 0.66/0.34/1.00
    "S12b@4096": {"any": 0.95, "high": 0.92, "evidence": 0.95},   # measured 1.00/0.97/1.00
    "S12c@4096": {"any": 0.95, "high": 0.82, "evidence": 0.95},   # measured 1.00/0.88/1.00
    "S03@1024": {"any": 0.95, "high": 0.95, "evidence": 0.95},   # measured 1.00/1.00/1.00
    "S04@1024": {"any": 0.47, "high": 0.00, "evidence": 0.71},   # measured 0.52/0.00/0.76
    "S06b@1024": {"any": 0.33, "high": 0.00, "evidence": 0.87},   # measured 0.38/0.00/0.92
    "S08@1024": {"any": 0.14, "high": 0.00, "evidence": 0.22},   # measured 0.19/0.00/0.27
    "S03@65536": {"any": 0.95, "high": 0.95, "evidence": 0.95},   # measured 1.00/1.00/1.00
    "S04@65536": {"any": 0.95, "high": 0.00, "evidence": 0.95},   # measured 1.00/0.00/1.00
}


def _key(r):
    return "%s@%d" % (r["id"], r["page_size"])


class BenchmarkInvariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = {}
        for sid, ps in PLAN:
            r = cb.run_scenario(sid, N, ps, SEED)
            cls.results[_key(r)] = r

    def each(self):
        return sorted(self.results.items())

    def test_every_scenario_deleted_something(self):
        for k, r in self.each():
            self.assertGreater(r["truth"]["deleted"], 5, k)

    def test_high_confidence_rows_are_exact_and_really_deleted(self):
        """Zero false positives, zero damaged rows, zero misclassified rows at high confidence."""
        for k, r in self.each():
            hi = r["carver"]["by_confidence"]["high"]
            self.assertEqual((hi["false_positive_rows"], hi["partial_rows"], hi["misclassified_rows"]), (0, 0, 0),
                             "%s: %s %s" % (k, r["carver"]["verdict_rows"], r["carver"]["examples"]))

    def test_medium_confidence_rows_are_exact_and_really_deleted(self):
        for k, r in self.each():
            me = r["carver"]["by_confidence"]["medium"]
            self.assertEqual((me["false_positive_rows"], me["partial_rows"], me["misclassified_rows"]), (0, 0, 0),
                             "%s: %s %s" % (k, r["carver"]["verdict_rows"], r["carver"]["examples"]))

    def test_no_superseded_deleted_confusion_at_any_confidence(self):
        for k, r in self.each():
            self.assertEqual(r["carver"]["misclassified_rows"], 0, "%s: %s" % (k, r["carver"]["verdict_rows"]))

    def test_rows_of_other_tables_are_never_attributed(self):
        """bench_decoy has the column count of snap_download_status_info; nothing was deleted from the
        carved tables other than conversation_message."""
        for k, r in self.each():
            other = sum(n for v, n in r["carver"]["verdict_rows"].items() if v.endswith("false_positive_other_table"))
            self.assertEqual(other, 0, "%s: %s" % (k, r["carver"]["verdict_rows"]))

    def test_messages_view_has_no_false_deleted_or_false_earlier_versions(self):
        """What parsers/messaging.py would show: no message that was never deleted, no invented earlier
        version, and a message with missing values only ever at low confidence."""
        for k, r in self.each():
            m = r["messages"]
            self.assertEqual((m["deleted_false_positive"], m["earlier_version_false"]), (0, 0), "%s: %s" % (k, m))
            for conf in ("high", "medium"):
                self.assertEqual(m["by_confidence"][conf]["deleted_partial"], 0, "%s %s: %s" % (k, conf, m))

    def test_low_confidence_rows_are_truncated_never_invented(self):
        """A low-confidence row is a really deleted row with trailing values missing - nothing else."""
        for k, r in self.each():
            lo = r["carver"]["by_confidence"]["low"]
            self.assertEqual((lo["false_positive_rows"], lo["misclassified_rows"]), (0, 0),
                             "%s: %s %s" % (k, r["carver"]["verdict_rows"], r["carver"]["examples"]))

    def test_index_entries_are_never_false(self):
        """Key-only rows from the primary-key index: right key, right rowid, row really deleted."""
        for k, r in self.each():
            ix = r["carver"]["by_source"].get("index")
            if ix:
                self.assertEqual(ix["false_positive_rows"], 0, "%s: %s" % (k, r["carver"]["verdict_rows"]))

    def test_index_entries_survive_when_the_table_record_is_overwritten(self):
        r = self.results["S08@4096"]
        self.assertGreater(r["carver"]["deleted_keys_index_only"], 5)
        self.assertGreater(r["carver"]["evidence_recall"], r["carver"]["recall"] + 0.25)
        r = self.results["S01@4096"]          # everything recovered from the table: index only corroborates
        self.assertEqual(r["carver"]["deleted_keys_index_only"], 0)
        self.assertEqual(r["carver"]["exact_keys_corroborated_by_index"], r["truth"]["deleted"])

    def test_secure_delete_and_vacuum_yield_no_garbage(self):
        """After VACUUM nothing is left and nothing may be reported.  After secure_delete the deleted
        cells are zeroed; the only thing that can legitimately come back is a stale duplicate that a
        page split left behind (counted by the residue), never anything else."""
        r = self.results["S10b@4096"]
        self.assertEqual(r["physical"]["deleted_markers_anywhere"], 0)
        self.assertEqual(r["carver"]["rows_returned"], 0, r["carver"]["verdict_rows"])
        r = self.results["S09a@4096"]
        cv = r["carver"]
        self.assertEqual((cv["false_positive_rows"], cv["misclassified_rows"]), (0, 0), cv["verdict_rows"])
        self.assertLessEqual(cv["exact_rows"] + cv["partial_rows"], r["physical"]["deleted_markers_anywhere"],
                             cv["verdict_rows"])

    def test_updates_are_reported_as_superseded_not_deleted(self):
        r = self.results["S07a@4096"]
        self.assertEqual(r["carver"]["superseded_versions_found"], r["truth"]["superseded_versions"])
        self.assertEqual(r["carver"]["misclassified_rows"], 0)
        self.assertEqual(r["messages"]["deleted_exact"], r["truth"]["deleted"])

    def test_stale_wal_rows_with_overflow_recovered_at_high_confidence(self):
        """S03: the only copy is in previous-salt WAL frames, overflow pages included."""
        for k in ("S03@4096", "S03@1024", "S03@65536"):
            r = self.results[k]
            self.assertGreater(r["truth"]["deleted_overflow_rows"], 0, k)
            self.assertEqual(r["carver"]["by_confidence"]["high"]["deleted_keys_exact"], r["truth"]["deleted"],
                             "%s: %s" % (k, r["carver"]["verdict_rows"]))

    def test_recall_floors(self):
        self.assertTrue(RECALL_FLOOR, "recall floors not set")
        for k, floors in sorted(RECALL_FLOOR.items()):
            r = self.results[k]
            got = {"any": r["carver"]["recall"], "high": r["carver"]["by_confidence"]["high"]["recall"],
                   "evidence": r["carver"]["evidence_recall"]}
            for name, floor in floors.items():
                self.assertGreaterEqual(got[name], floor, "%s recall(%s)=%s" % (k, name, got[name]))

    def test_persistent_rollback_journal_gives_back_the_last_transaction(self):
        """journal_mode=PERSIST: the pre-delete page images are still in the -journal file."""
        r = self.results["S12b@4096"]
        in_journal = r["physical"]["deleted_markers_in_journal"]
        self.assertGreater(in_journal, r["truth"]["deleted"] // 2)
        # every deleted row whose page image is in the journal comes back exact, at high confidence
        self.assertEqual(r["carver"]["by_source"]["journal"]["deleted_keys_exact"], in_journal)
        self.assertGreaterEqual(r["carver"]["by_confidence"]["high"]["deleted_keys_exact"], in_journal)
        # without the -journal file (DELETE mode) the same deletions are recovered far less completely
        self.assertGreater(r["carver"]["by_confidence"]["high"]["recall"],
                           self.results["S12@4096"]["carver"]["by_confidence"]["high"]["recall"])

    def test_rows_written_before_alter_table_add_column(self):
        """Records that store fewer values than the table has columns today (S13a: intact cells in
        stale WAL frames on pages another table has taken over; S13b: free space)."""
        r = self.results["S13a@4096"]
        self.assertEqual(r["carver"]["by_confidence"]["high"]["deleted_keys_exact"], r["truth"]["deleted"],
                         r["carver"]["verdict_rows"])
        self.assertEqual(r["carver"]["false_positive_rows"], 0, r["carver"]["verdict_rows"])
        r = self.results["S13b@4096"]
        self.assertEqual(r["carver"]["false_positive_rows"], 0, r["carver"]["verdict_rows"])
        self.assertGreater(r["carver"]["by_source"]["freeblock"]["deleted_keys_exact"], 0)

    def test_free_space_of_superseded_page_images_is_searched(self):
        """S14: some deleted rows exist only in the free space of stale WAL frames."""
        r = self.results["S14@4096"]
        self.assertGreater(r["physical"]["deleted_markers_only_in_wal"], 0)
        self.assertGreater(r["carver"]["deleted_keys_exact"], r["physical"]["deleted_markers_in_main"])

    def test_every_unreliable_column_is_listed_in_suspect_columns(self):
        """A truncated (low confidence) row lists, in suspect_columns, every column whose value is
        missing or cut."""
        seen = 0
        for k, r in self.each():
            seen += r["carver"]["by_confidence"]["low"]["partial_rows"]
            self.assertEqual(r["carver"]["partial_rows_with_unflagged_column"], 0, k)
        self.assertGreater(seen, 0)

    def test_recovered_never_exceeds_what_exists(self):
        """Sanity of the scoring itself: exact recoveries need the bytes to be present."""
        for k, r in self.each():
            self.assertLessEqual(r["carver"]["deleted_keys_exact"], r["physical"]["deleted_markers_anywhere"], k)


# ---------------------------------------------------------------------------------------------
class _TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="carvertest_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def carve(self, path, tables=cb.MESSAGING_TABLES):
        with open_copy(path) as con:
            carver = RecordCarver(path)
            return carver, carver.carve(con, tables=tables)


class FreeSpaceCarving(_TmpCase):
    def _db(self, n=260, kinds=("short", "medium", "media")):
        d = cb.Db(os.path.join(self.tmp, "w"), 4096, 7)
        pks = d.insert(n, kinds=list(kinds))
        d.checkpoint("TRUNCATE")
        return d, pks

    def _exact_deleted(self, d, rows):
        got = set()
        for c in rows:
            v = tuple(c.values)
            pk = (v[0], v[1])
            if c.table == cb.TABLE and c.status == "deleted" and pk in d.t.deleted and v in d.t.versions[pk]:
                got.add(pk)
        return got

    def _cells_of_a_full_leaf(self, d):
        """[(cell offset, key)] in address order for one leaf page of conversation_message that holds
        at least 8 rows, read from a copy of the database as it is now."""
        path = d.snapshot(os.path.join(self.tmp, "before"))
        by_rowid = {r: pk for pk, r in d.t.rowid.items()}
        with open_copy(path) as con:
            carver = RecordCarver(path)
            carver.load_schema(con)
        for p in carver.table_pages(carver.tables[cb.TABLE].root):
            cells = sorted((c[0], by_rowid[c[2]]) for c in carver._iter_cells(carver.latest_page(p), p))
            if len(cells) >= 8:
                return cells
        self.fail("no leaf page with 8 rows")

    def test_adjacent_deleted_rows_in_one_freeblock_are_all_recovered(self):
        """Neighbouring deleted cells coalesce into ONE freeblock; every record in it must be carved."""
        d, pks = self._db(kinds=("short", "media"))
        cells = self._cells_of_a_full_leaf(d)
        victims = [pk for _cp, pk in cells[3:6]]    # three physically adjacent cells, not at the edge
        d.delete(victims)
        d.checkpoint("TRUNCATE")
        path = d.snapshot(os.path.join(self.tmp, "ev"))
        d.close()
        _, rows = self.carve(path)
        self.assertEqual(self._exact_deleted(d, rows), set(victims))

    def test_last_inserted_row_of_a_page_left_in_the_unallocated_gap(self):
        """Deleting the cell at the start of the cell-content area creates no freeblock: the cell stays,
        untouched, in the gap between the pointer array and the content area."""
        d, pks = self._db(kinds=("short", "media"))
        cells = self._cells_of_a_full_leaf(d)
        victims = [cells[0][1]]                      # lowest cell offset = start of the content area
        d.delete(victims)
        d.checkpoint("TRUNCATE")
        path = d.snapshot(os.path.join(self.tmp, "ev"))
        d.close()
        _, rows = self.carve(path)
        self.assertEqual(self._exact_deleted(d, rows), set(victims))

    def test_freed_leaf_pages_without_cell_pointers_are_carved(self):
        """A contiguous delete empties leaf pages cell by cell: the freed page has nCell=0 but its
        records are still there."""
        d, pks = self._db(n=300)
        victims = pks[60:200]
        d.delete(victims)
        d.checkpoint("TRUNCATE")
        path = d.snapshot(os.path.join(self.tmp, "ev"))
        d.close()
        _, rows = self.carve(path)
        got = self._exact_deleted(d, rows)
        self.assertGreaterEqual(len(got), int(len(victims) * 0.9), "%d of %d" % (len(got), len(victims)))

    def test_overwritten_tail_is_not_reported_above_low_confidence(self):
        """A record whose tail was overwritten by a later cell must not be shown as a complete row."""
        d, pks = self._db()
        rng = random.Random(3)
        d.delete(cb.scattered(rng, pks, 0.3))
        survivors = [pk for pk in pks if pk in d.t.live]
        d.edit_content(rng.sample(survivors, 60))    # re-allocates inside the freed space
        d.checkpoint("TRUNCATE")
        path = d.snapshot(os.path.join(self.tmp, "ev"))
        d.close()
        carver, rows = self.carve(path)
        for c in rows:
            v = tuple(c.values)
            pk = (v[0], v[1])
            if c.origin.startswith("index"):                 # key-only row: the key must be a deleted one
                self.assertIn(pk, d.t.deleted, c.location)
            elif RecordCarver.confidence(c.origin) != "low":
                self.assertIn(v, d.t.versions.get(pk, []), "%s %s %s" % (c.origin, c.status, c.location))
            else:                                            # truncated: what is there must be true
                self.assertEqual(c.status, "deleted")
                truth_row = d.t.versions[pk][0]
                for k, (got, want) in enumerate(zip(v, truth_row)):
                    if got != want:
                        self.assertIn(k, c.suspect_columns, c.location)
                    if got is not None:
                        self.assertTrue(got == want or (isinstance(got, (str, bytes)) and want.startswith(got)),
                                        "%s: %r is not (a prefix of) the real value" % (c.location, got))


class OverflowHandling(_TmpCase):
    def test_wal_frame_cells_use_overflow_pages_of_their_own_snapshot(self):
        """Rows inserted and deleted inside the WAL: their overflow pages are later re-used (freelist
        trunk / new rows).  The frame's cell must be completed from the frames of ITS transaction, not
        from the newest version of those page numbers."""
        d = cb.Db(os.path.join(self.tmp, "w"), 1024, 11)
        d.insert(40, kinds=["short"])
        d.checkpoint("TRUNCATE")
        new = d.insert(30, kinds=["long", "short"], batch=0)
        longs = [pk for pk in new if d.t.kind[pk] == "long"]
        d.delete(longs)
        d.insert(30, kinds=["long", "medium"], batch=0)      # re-uses the freed overflow pages
        path = d.snapshot(os.path.join(self.tmp, "ev"))
        d.close()
        carver, rows = self.carve(path)
        exact = set()
        for c in rows:
            v = tuple(c.values)
            pk = (v[0], v[1])
            if RecordCarver.confidence(c.origin) == "high":
                self.assertIn(v, d.t.versions.get(pk, []), "damaged row at high confidence: %s" % c.location)
            if pk in d.t.deleted and v in d.t.versions[pk] and RecordCarver.confidence(c.origin) == "high":
                exact.add(pk)
        self.assertEqual(exact, set(longs))


class CorruptInput(_TmpCase):
    def _evidence(self, sid="S05", n=80):
        path, truth, _ = cb.SCENARIOS[sid][1](os.path.join(self.tmp, "w_" + sid), os.path.join(self.tmp, "ev_" + sid),
                                                n, 4096, 5)
        return path

    def _carve_with_timeout(self, path, seconds=20):
        box = {}

        def work():
            try:
                box["rows"] = self.carve(path, tables=None)[1]
            except sqlite3.DatabaseError as e:       # SQLite itself refusing the file is acceptable
                box["rows"] = e
            except BaseException as e:               # noqa: BLE001 - reported below
                box["error"] = e

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(seconds)
        self.assertFalse(t.is_alive(), "carve() did not terminate within %d s" % seconds)
        if "error" in box:
            raise box["error"]
        return box["rows"]

    def test_freelist_trunk_cycle_terminates(self):
        path = self._evidence("S05")
        with open(path, "rb") as fh:
            b = bytearray(fh.read())
        hdr = read_header(bytes(b))
        self.assertGreater(hdr.freelist_trunk, 0)
        off = (hdr.freelist_trunk - 1) * hdr.page_size
        b[off:off + 4] = struct.pack(">I", hdr.freelist_trunk)   # trunk points to itself
        with open(path, "wb") as fh:
            fh.write(b)
        self._carve_with_timeout(path)

    def test_overflow_chain_cycle_and_absurd_payload_length_terminate(self):
        path = self._evidence("S06a")
        with open(path, "rb") as fh:
            b = bytearray(fh.read())
        hdr = read_header(bytes(b))
        ps = hdr.page_size
        patched = 0
        for pg in range(2, len(b) // ps + 1):
            off = (pg - 1) * ps
            # make every page that looks like an overflow page (non-zero next pointer inside the file)
            # point to itself
            nxt = struct.unpack(">I", b[off:off + 4])[0]
            if 1 < nxt <= len(b) // ps and b[off] == 0:
                b[off:off + 4] = struct.pack(">I", pg)
                patched += 1
        self.assertGreater(patched, 0)
        with open(path, "wb") as fh:
            fh.write(b)
        self._carve_with_timeout(path)

    def test_random_damage_never_raises(self):
        rng = random.Random(99)
        for sid in ("S01", "S05", "S08"):
            path = self._evidence(sid, n=60)
            originals = {}
            for suf in ("", "-wal"):
                if os.path.exists(path + suf):
                    with open(path + suf, "rb") as fh:
                        originals[suf] = fh.read()
            for trial in range(6):
                for suf, data in originals.items():
                    b = bytearray(data)
                    lo = 100 if suf == "" else 32      # keep the file headers so SQLite opens the copy
                    for _ in range(rng.randint(1, 40)):
                        if len(b) > lo:
                            i = rng.randrange(lo, len(b))
                            b[i:i + rng.randint(1, 8)] = rng.randbytes(rng.randint(1, 8))
                    if trial % 4 == 3 and len(b) > 5000:
                        b = b[:rng.randrange(4096 if suf == "" else 32, len(b))]   # truncated copy
                    with open(path + suf, "wb") as fh:
                        fh.write(b)
                self._carve_with_timeout(path)


class RowidAliasTable(_TmpCase):
    """Tables keyed by INTEGER PRIMARY KEY (most of main.db): the key is the rowid, which lives in the
    cell header and is the first thing a freeblock header overwrites."""

    def test_earlier_version_in_free_space_is_not_reported_as_deleted(self):
        db = os.path.join(self.tmp, "main.db")
        con = sqlite3.connect(db, isolation_level=None)
        con.execute("pragma journal_mode=wal")
        con.execute("pragma secure_delete=off")
        con.execute("create table Person(_id integer primary key, name text not null, score integer not null, "
                    "added integer not null, kind integer not null, note text)")
        con.execute("begin")
        for i in range(1, 401):
            con.execute("insert into Person values(?,?,?,?,?,?)",
                        (i, "name-%04d" % i, i * 7, 1_700_000_000_000 + i, i % 4, "note " + "n" * (120 + i % 30)))
        con.execute("commit")
        con.execute("pragma wal_checkpoint(TRUNCATE)")
        edited = list(range(150, 330, 9))
        deleted = list(range(153, 330, 9))
        con.execute("begin")
        for i in edited:                                  # longer note: old cell freed, row still live
            con.execute("update Person set note=? where _id=?", ("edited " + "e" * 300, i))
        for i in deleted:
            con.execute("delete from Person where _id=?", (i,))
        con.execute("commit")
        con.execute("pragma wal_checkpoint(TRUNCATE)")
        ev = os.path.join(self.tmp, "ev")
        os.makedirs(ev)
        shutil.copyfile(db, os.path.join(ev, "main.db"))
        con.close()
        _, rows = self.carve(os.path.join(ev, "main.db"), tables=None)
        deleted_names = {"name-%04d" % i for i in deleted}
        edited_names = {"name-%04d" % i for i in edited}
        reported_deleted = {c.values[1] for c in rows if c.status == "deleted"}
        self.assertFalse(reported_deleted & edited_names,
                         "earlier versions of live rows reported as deleted: %s" % sorted(reported_deleted & edited_names)[:5])
        self.assertTrue(reported_deleted <= deleted_names, sorted(reported_deleted - deleted_names)[:5])
        # with the rowid overwritten the carver cannot tell a deleted row from an earlier version:
        # those rows must come back as 'unknown', and together they must cover the deleted rows
        seen = {c.values[1] for c in rows if c.status in ("deleted", "unknown")}
        self.assertGreaterEqual(len(seen & deleted_names), len(deleted) * 3 // 4)
        for c in rows:
            if c.status == "unknown":
                self.assertIsNone(c.rowid)


class PublicContract(_TmpCase):
    """Formats other modules parse (snapinsight/server/provenance.py) and the documented vocabulary."""
    RX_WAL = re.compile(r"^WAL frame (?P<frame>\d+) \(page (?P<page>\d+), (?P<gen>\w+) generation\) cell@(?P<off>0x[0-9a-f]+)$")
    RX_PAGE = re.compile(r"^(?P<kind>main file page|freelist page|page) (?P<page>\d+) (?:cell|free space )\s?@(?P<off>0x[0-9a-f]+)$")
    ORIGINS = {"wal-frame", "main-file", "freelist", "freeblock", "index", "index-freeblock"}

    def test_locations_origins_and_statuses(self):
        seen_origins = set()
        for sid in ("S02", "S03", "S05", "S08"):
            path, truth, _ = cb.SCENARIOS[sid][1](os.path.join(self.tmp, "w" + sid), os.path.join(self.tmp, "e" + sid),
                                                    90, 4096, 3)
            wal = b""
            if os.path.exists(path + "-wal"):
                with open(path + "-wal", "rb") as fh:
                    wal = fh.read()
            carver, rows = self.carve(path)
            for c in rows:
                loc = c.location
                m = re.match(r"^index (\S+) (.*)$", loc)
                if c.origin.startswith("index"):
                    self.assertIsNotNone(m, loc)
                    self.assertIn(m.group(1), carver.indexes)
                    loc = m.group(2)
                else:
                    self.assertIsNone(m, loc)
                w = self.RX_WAL.match(loc)
                self.assertTrue(w or self.RX_PAGE.match(loc), c.location)
                if w:                                   # 0-based frame index, page number of that frame
                    off = 32 + int(w["frame"]) * (24 + 4096)
                    self.assertEqual(struct.unpack(">I", wal[off:off + 4])[0], int(w["page"]), loc)
                base = c.origin
                for suffix in ("-partial", "-unverified"):
                    if base.endswith(suffix):
                        base = base[:-len(suffix)]
                self.assertIn(base, self.ORIGINS, c.origin)
                seen_origins.add(base)
                self.assertIn(c.status, ("deleted", "superseded", "unknown"))
                self.assertEqual(c.confidence, RecordCarver.confidence(c.origin))
                self.assertIn(c.confidence, ("high", "medium", "low"))
        self.assertTrue({"wal-frame", "freeblock"} <= seen_origins, seen_origins)
        self.assertTrue(seen_origins & {"index", "index-freeblock"}, seen_origins)

    def test_confidence_of_the_original_origins_is_unchanged(self):
        self.assertEqual([RecordCarver.confidence(o) for o in ("wal-frame", "main-file", "freelist", "freeblock")],
                         ["high", "high", "high", "medium"])


if __name__ == "__main__":
    unittest.main()
