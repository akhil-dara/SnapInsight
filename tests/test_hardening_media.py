"""Hardening tests for media_cache / device_telemetry against crafted evidence (no real data)."""
import csv
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight.parsers.ext import media_cache as mc  # noqa: E402
from snapinsight.parsers.ext import device_telemetry as dt  # noqa: E402

BUDGET = 2.0


def timed(fn, *a, **k):
    t = time.time()
    r = fn(*a, **k)
    return r, time.time() - t


class VarintCap(unittest.TestCase):
    def _check(self, mod):
        evil = b'\x08' + b'\xff' * 200000 + b'\x01'
        r, dt_ = timed(mod.pb_decode, evil)
        self.assertLess(dt_, BUDGET)
        self.assertIsNone(r)
        with self.assertRaises(ValueError):
            mod._varint(b'\xff' * 11 + b'\x01', 0)
        self.assertEqual(mod._varint(b'\xac\x02', 0), (300, 2))
        self.assertEqual(mod._varint(b'\xff' * 9 + b'\x01', 0)[1], 10)

    def test_media_cache_varint(self):
        self._check(mc)

    def test_device_telemetry_varint(self):
        self._check(dt)


class ExoIndex(unittest.TestCase):
    def test_huge_count_rejected_fast(self):
        b = struct.pack('>iii', 2, 0, 2 ** 31 - 1)
        r, t = timed(lambda: self._safe(b))
        self.assertLess(t, BUDGET)

    def _safe(self, b):
        try:
            return mc.parse_exo_index(b)
        except Exception:
            return None

    def test_negative_value_size_does_not_loop(self):
        # one item, n = 2^31-1 metadata entries whose vs = -N moves offset backwards
        item = struct.pack('>i', 1) + struct.pack('>H', 1) + b'k' + struct.pack('>i', 2 ** 31 - 1)
        entry = struct.pack('>H', 1) + b'a' + struct.pack(">i", -7)
        b = struct.pack('>iii', 2, 0, 1) + item + entry * 4
        r, t = timed(self._safe, b)
        self.assertLess(t, BUDGET)

    def test_extract_streaming_cache_survives_garbage(self):
        root = tempfile.mkdtemp()
        try:
            d = os.path.join(root, 'files', 'streaming')
            os.makedirs(d)
            with open(os.path.join(d, 'cached_content_index.exi'), 'wb') as f:
                f.write(struct.pack('>iii', 2, 0, 2 ** 31 - 1) + b'\x00' * 64)
            out, t = timed(mc.extract_streaming_cache, root)
            self.assertLess(t, BUDGET)
            self.assertEqual(out, [])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_valid_index_still_parses(self):
        b = struct.pack('>iii', 2, 0, 1) + struct.pack('>i', 7) + struct.pack('>H', 3) + b'key' + \
            struct.pack('>i', 1) + struct.pack('>H', 7) + b'exo_len' + struct.pack('>i', 8) + struct.pack('>q', 1234)
        ver, flags, items = mc.parse_exo_index(b)
        self.assertEqual(items[0][1:], (7, 'key', {'exo_len': 1234}))


class JournalCount(unittest.TestCase):
    def test_value_count_clamped(self):
        root = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(root, 'databases'))
            c = sqlite3.connect(os.path.join(root, 'databases', 'journal.db'))
            c.execute('create table journal(_id integer primary key, path text, size int, locked_size int)')
            c.execute('create table journal_entry(_id integer primary key, journal_id int, key text, sequence_number int,'
                      'value_count int, status int, last_update_time int, last_read_time int, lock_count int,'
                      'total_size int, value_sizes blob, expiration int, last_consumed_time int, metadata blob)')
            c.execute("insert into journal values(1,'/data/com.snapchat.android/files/fm/x',0,0)")
            c.execute("insert into journal_entry values(1,1,'abc.0',1,?,0,0,0,0,0,?,0,0,NULL)",
                      (2 ** 40, struct.pack('>qq', 5, 6)))
            c.execute("insert into journal_entry values(2,1,'neg.0',1,-5,0,0,0,0,0,NULL,0,0,NULL)")
            c.execute("insert into journal_entry values(3,1,'str.0',1,'zzz',0,0,0,0,0,NULL,0,0,NULL)")
            c.commit()
            c.close()
            out, t = timed(mc.extract_journal, root)
            self.assertLess(t, BUDGET)
            by = {e['key']: e for e in out}
            self.assertLessEqual(len(by['abc.0']['files']), 64)
            self.assertEqual(by['neg.0']['files'], [])
            self.assertEqual(by['str.0']['files'], [])
        finally:
            shutil.rmtree(root, ignore_errors=True)


class CsvInjection(unittest.TestCase):
    def test_formula_cells_neutralised(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, 'm.csv')
            row = {k: None for k in mc.MEDIA_COLUMNS}
            col = [k for k in mc.MEDIA_COLUMNS if k not in ('context_types', 'external_keys', 'content_attributions')]
            row[col[0]] = '=cmd|calc'
            row[col[1]] = '@SUM(1)'
            row[col[2]] = 'normal'
            row[col[3]] = 42
            mc.write_media_csv([row], p)
            with open(p, newline='', encoding='utf-8') as f:
                rec = next(csv.DictReader(f))
            self.assertEqual(rec[col[0]], "'=cmd|calc")
            self.assertEqual(rec[col[1]], "'@SUM(1)")
            self.assertEqual(rec[col[2]], 'normal')
            self.assertEqual(rec[col[3]], '42')
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TelemetryCaps(unittest.TestCase):
    def test_field_count_capped(self):
        b = b'\x08\x01' * (dt.MAX_PB_FIELDS + 50000)
        r, t = timed(dt.pb_decode, b)
        self.assertLess(t, 10)
        self.assertTrue(r is None or len(r) <= dt.MAX_PB_FIELDS)

    def test_small_message_still_decodes(self):
        self.assertEqual(dt.pb_decode(b'\x08\x96\x01'), [(1, 'v', 150)])

    def test_big_file_truncated(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, 'big')
            with open(p, 'wb') as f:
                f.truncate(dt.MAX_FILE_BYTES + 10)
            data = dt._read_file(p)
            self.assertLessEqual(len(data), dt.MAX_FILE_BYTES)
            small = os.path.join(d, 'small')
            with open(small, 'wb') as f:
                f.write(b'abc')
            self.assertEqual(dt._read_file(small), b'abc')
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
