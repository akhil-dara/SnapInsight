"""When the recovery stage leaves a table out, it also leaves alone the old page images that hold only that table.

A database of downloaded content keeps thousands of superseded page images of its content tables.  Searching the
free space of each of them for remnants of the few tables that were asked for is most of the work, and those images
are where the content tables' own rows are, not anybody else's.  An image whose intact rows all belong to tables that
were not asked for is skipped; everything about the tables that were asked for is found as before."""
import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight.sqlite_forensics import RecordCarver, open_copy  # noqa: E402


def database(tmp, settled=False):
    """A content cache as a phone holds it: content that came and went, its old page images still in the write-ahead
    log, its pages released since; and a small table of what the user did, with rows deleted from it.
    ``settled``: the log was written back since, so all that is left of the content is in released pages of the
    database file, each emptied row by row before it was released."""
    work, out = os.path.join(tmp, "work" + "-settled" * settled), os.path.join(tmp, "ev" + "-settled" * settled)
    os.makedirs(work)
    os.makedirs(out)
    path = os.path.join(work, "content.db")
    con = sqlite3.connect(path)
    con.execute("pragma page_size=4096")
    con.execute("pragma journal_mode=wal")
    con.execute("pragma wal_autocheckpoint=0")
    con.execute("pragma secure_delete=off")
    con.execute("create table Content(_id integer primary key, pageId text, publisher text, url text, rank integer, body blob)")
    con.execute("create table Viewed(_id integer primary key, snapId text, startMs integer, durationMs integer)")
    for n in range(1, 201):
        con.execute("insert into Viewed values(?,?,?,?)", (n, f"snap-{n:04d}", 1_722_115_000_000 + n * 1000, 4000 + n))
    con.commit()
    con.execute("pragma wal_checkpoint(truncate)")
    for n in range(1, 3001):                            # content arrives: its pages are written to the log
        # every twentieth piece of content is large: its body runs over several overflow pages
        body = hashlib.sha256(str(n).encode()).digest() * 400 if n % 20 == 0 else None
        con.execute("insert into Content values(?,?,?,?,?,?)", (n, f"page-{n:05d}", "Daily Planet", f"https://content.example.invalid/p/{n}/" + "x" * 60, n % 97, body))
    con.commit()
    con.execute("delete from Content where _id > 0")    # and goes, row by row: each page is emptied, then released
    con.commit()
    # the database file now has those pages as free pages; the log starts over (settled: from an empty file),
    con.execute("pragma wal_checkpoint(truncate)" if settled else "pragma wal_checkpoint(restart)")
    con.execute("delete from Viewed where _id between 40 and 59")      # and only its first frames are written again
    con.commit()
    for suffix in ("", "-wal"):
        shutil.copyfile(path + suffix, os.path.join(out, "content.db" + suffix))
    con.close()
    return os.path.join(out, "content.db")


TRIES = [0]                         # records read out of free space in the last carve(): the work of the search
NOT_TABLE_PAGES = [0]               # nobody's pages searched in the last carve() that are not laid out as table pages


def carve(path, **how):
    scans = []
    original, original_try = RecordCarver._scan_free, RecordCarver._try_record

    def counting(self, page, pgno, tabs, *a, **k):
        scans.append(pgno)
        nobodys = bool(a[0] if a else k.get("rivals"))          # no table is known to own the page: any table's rows could be there
        if nobodys and page[100 if pgno == 1 else 0] != 13:
            NOT_TABLE_PAGES[0] += 1
        return original(self, page, pgno, tabs, *a, **k)

    def trying(self, *a, **k):
        TRIES[0] += 1
        return original_try(self, *a, **k)
    TRIES[0] = NOT_TABLE_PAGES[0] = 0
    RecordCarver._scan_free, RecordCarver._try_record = counting, trying
    try:
        with open_copy(path) as con:
            rows = RecordCarver(path).carve(con, tables=["Viewed"], thorough=True, **how)
    finally:
        RecordCarver._scan_free, RecordCarver._try_record = original, original_try
    return rows, len(scans)


class Scope(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="carvescope_")
        cls.path = database(cls.tmp)
        cls.all_rows, cls.all_scans = carve(cls.path)
        cls.rows, cls.scans = carve(cls.path, skip_foreign_images=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def test_the_deleted_rows_of_the_table_asked_for_are_all_found_either_way(self):
        found = lambda rows: sorted({r.rowid for r in rows if r.table == "Viewed" and r.status == "deleted"})
        self.assertEqual(found(self.all_rows), list(range(40, 60)), "the fixture: twenty rows were deleted and are recoverable")
        self.assertEqual(found(self.rows), list(range(40, 60)))

    def test_nothing_of_the_table_left_out_is_reported(self):
        self.assertEqual({r.table for r in self.rows}, {"Viewed"})

    def test_old_images_of_the_table_left_out_are_not_searched(self):
        self.assertGreater(self.all_scans, 20, "the fixture: without the rule, many old content images are searched")
        self.assertLess(self.scans, self.all_scans / 4, (self.scans, self.all_scans))

    def test_a_released_page_full_of_the_table_left_out_is_given_up_after_a_few_of_its_rows(self):
        """A page emptied row by row and then released has no intact row left to say whose it was: its rows lie in
        its free space.  Reading every one of them only to set it aside is the bulk of the work on a content cache."""
        path = database(self.tmp, settled=True)
        every, _ = carve(path)
        tries_every = TRIES[0]
        some, _ = carve(path, skip_foreign_images=True)
        tries_some = TRIES[0]
        self.assertGreater(tries_every, 1000, "the fixture: over a thousand released content rows are read without the rule")
        self.assertLess(tries_some, tries_every / 8, (tries_some, tries_every))
        found = lambda rows: sorted({r.rowid for r in rows if r.table == "Viewed" and r.status == "deleted"})
        self.assertEqual(found(some), found(every))
        self.assertEqual(found(some), list(range(40, 60)))

    def test_released_pages_that_held_the_inside_of_large_content_are_not_searched(self):
        """A large value runs over pages of its own.  Once released they are thousands of pages of content bytes
        with no row in them; searching each from end to end was most of the time spent on a content cache."""
        path = database(self.tmp + "-big", settled=True)
        self.addCleanup(shutil.rmtree, self.tmp + "-big", True)
        every, _ = carve(path)
        searched_every = NOT_TABLE_PAGES[0]
        some, _ = carve(path, skip_foreign_images=True)
        self.assertGreater(searched_every, 100, "the fixture: without the rule hundreds of such pages are searched")
        self.assertEqual(NOT_TABLE_PAGES[0], 0)
        found = lambda rows: sorted({r.rowid for r in rows if r.table == "Viewed" and r.status == "deleted"})
        self.assertEqual(found(some), found(every))

    def test_the_rows_of_the_table_asked_for_come_out_the_same_with_the_rule(self):
        key = lambda rows: sorted(repr((r.table, r.rowid, r.origin, r.location, r.values)) for r in rows if r.table == "Viewed")
        self.assertEqual(key(self.rows), key(self.all_rows), "the same rows, from the same places")


if __name__ == "__main__":
    unittest.main()
