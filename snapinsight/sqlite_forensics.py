"""Forensically safe SQLite access and deleted-record recovery.

Two jobs:

1. ``open_copy()`` – never open evidence in place.  SQLite will create or
   modify ``-shm``/``-wal`` files (and may checkpoint) even for reads, so the
   database and its sidecars are copied to a private temp directory first and
   opened there.  The source is only ever read with ``open(..., 'rb')``.

2. ``RecordCarver`` – a pure-Python reader of the SQLite file format that
   reads table records from *every* image of the database:

   * the main file as it was on disk (the pre-WAL state),
   * every frame in the ``-wal`` file (older page versions, including frames
     from earlier WAL generations whose salts no longer match); a cell with an
     overflow chain is completed from the frames of its own transaction, not
     from the newest version of those page numbers,
   * page images left in a rollback journal (``-journal``),
   * pages on the freelist (whole pages released by DELETE),
   * the unallocated space of all of those images: freeblocks, the gap in
     front of the cell-content area, freed pages whose cell pointers are gone.
     A record found there must fit the table's declared column types, fit no
     other table, and not be overlapped by newer data; what is overlapped is
     cut off and listed in ``CarvedRow.suspect_columns``,
   * the index b-trees of the tables: an index entry keeps the indexed columns
     and the rowid of a row whose table record is gone (key-only rows), or
     corroborates a recovered record (``CarvedRow.corroboration``).

   Each recovered row is compared to the live table (database + WAL applied)
   and classified as ``deleted`` (key no longer exists), ``superseded``
   (key exists but values differ – an older version of an edited row),
   ``unknown`` (the key itself was not recoverable) or ``live`` (identical,
   discarded).  Every result keeps its exact origin (file, frame number / page
   number, cell offset) for the report and a confidence label derived from the
   origin.  tools/carver_benchmark.py measures precision and recall against
   synthetic ground truth.

Parts of the index, rollback-journal and freeblock-reconstruction handling
follow techniques from SQLite GUI Analyzer
(https://github.com/akhil-dara/sqlite-gui-analyzer, MIT licence), kept only where the
ground-truth benchmark confirmed them.
"""
from __future__ import annotations

import bisect
import heapq
import os
import re
import shutil
import sqlite3
import struct
import tempfile
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
MAX_OVERFLOW_PAGES = 4_000_000           # per RecordCarver: bounds overflow-chain work on crafted pages
MAX_FREE_CANDIDATES = 32768              # per free-space region: more cannot occur in a real page


# ---------------------------------------------------------------------------
# safe open
# ---------------------------------------------------------------------------
class TempCopy:
    """Context manager: copy db (+sidecars) to a temp dir, open read-only-ish."""

    def __init__(self, path: str, workdir: Optional[str] = None):
        self.src = path
        self.workdir = workdir
        self.dir = None
        self.path = None
        self.con: Optional[sqlite3.Connection] = None

    def __enter__(self) -> sqlite3.Connection:
        self.dir = tempfile.mkdtemp(prefix="snapinsight_", dir=self.workdir)
        try:
            base = os.path.basename(self.src)
            self.path = os.path.join(self.dir, base)
            shutil.copyfile(self.src, self.path)
            for suf in SIDE_SUFFIXES:
                if os.path.isfile(self.src + suf):       # a directory of that name is not a sidecar
                    shutil.copyfile(self.src + suf, self.path + suf)
            self.con = sqlite3.connect(self.path)
            self.con.text_factory = _lenient_text
            self.con.row_factory = sqlite3.Row
            return self.con
        except BaseException:
            # __exit__ never runs when __enter__ raises: do not leave a copy of the evidence behind
            try:
                if self.con is not None:
                    self.con.close()
            except Exception:
                pass
            self.con = None
            shutil.rmtree(self.dir, ignore_errors=True)
            raise

    def __exit__(self, *exc):
        try:
            if self.con:
                self.con.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)


def _qi(name) -> str:
    """An identifier from the evidence, quoted for SQL (embedded double quotes doubled)."""
    return '"' + str(name).replace('"', '""') + '"'


def _lenient_text(b: bytes):
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b  # keep raw bytes for non-UTF-8 TEXT (e.g. protobuf stored as TEXT)


def open_copy(path: str, workdir: Optional[str] = None) -> TempCopy:
    return TempCopy(path, workdir)


def is_sqlite(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


# ---------------------------------------------------------------------------
# low level format
# ---------------------------------------------------------------------------
def _varint(b: bytes, i: int) -> Tuple[int, int]:
    """SQLite big-endian varint (max 9 bytes)."""
    v = 0
    for k in range(8):
        if i >= len(b):
            raise IndexError
        c = b[i]
        i += 1
        v = (v << 7) | (c & 0x7F)
        if c < 0x80:
            return v, i
    if i >= len(b):
        raise IndexError
    v = (v << 8) | b[i]
    return v, i + 1


def _serial_len(t: int) -> int:
    if t < _SL_N:
        return _SL[t]
    return _serial_len_calc(t)


def _serial_len_calc(t: int) -> int:
    if t in (0, 8, 9, 10, 11):
        return 0
    if t <= 4:
        return t
    if t == 5:
        return 6
    if t in (6, 7):
        return 8
    return (t - 12) // 2 if t % 2 == 0 else (t - 13) // 2


_SL_N = 4096
_SL = [_serial_len_calc(t) for t in range(_SL_N)]     # stored size of each small serial type, looked up not computed


def _record_header(payload: bytes, start: int = 0, canonical: bool = False) -> Optional[Tuple[int, List[int]]]:
    """(header length, serial types) of the record at payload[start:]; None if malformed.

    The serial types must end exactly where the header length says.  ``canonical=True`` (used when
    searching unallocated space) also rejects varints that are not in shortest form, which SQLite
    never writes.
    """
    try:
        hlen, i = _varint(payload, start)
        end = start + hlen
        if hlen < 1 or end > len(payload):
            return None
        types = []
        while i < end:
            if canonical and payload[i] == 0x80:
                return None
            t, i = _varint(payload, i)
            if t in (10, 11):
                return None
            types.append(t)
        if i != end:
            return None
        return hlen, types
    except IndexError:
        return None


def _decode_values(types: Sequence[int], buf: bytes, pos: int, encoding: str = "utf-8") -> Optional[List]:
    """Decode the record body that starts at buf[pos] for the given serial types."""
    vals = []
    for t in types:
        ln = _serial_len(t)
        if pos + ln > len(buf):
            return None
        raw = buf[pos:pos + ln]
        pos += ln
        if t == 0:
            vals.append(None)
        elif 1 <= t <= 6:
            vals.append(int.from_bytes(raw, "big", signed=True))
        elif t == 7:
            vals.append(struct.unpack(">d", raw)[0])
        elif t == 8:
            vals.append(0)
        elif t == 9:
            vals.append(1)
        elif t % 2 == 0:
            vals.append(bytes(raw))
        else:
            try:
                vals.append(raw.decode(encoding))
            except UnicodeDecodeError:
                vals.append(bytes(raw))
    return vals


def _decode_prefix(types: Sequence[int], buf: bytes, pos: int, limit: int, encoding: str = "utf-8") -> List:
    """Like _decode_values, but only bytes before ``limit`` belong to the record: a text/blob value
    that crosses the limit is cut there, every value after it is None."""
    vals: List = []
    for t in types:
        ln = _serial_len(t)
        if pos + ln <= limit:
            vals.extend(_decode_values([t], buf, pos, encoding) or [None])
        elif pos < limit and t >= 12:
            raw = bytes(buf[pos:limit])
            vals.append(raw if t % 2 == 0 else raw.decode(encoding, "ignore"))
        else:
            vals.append(None)
        pos += ln
    return vals


def parse_record(payload: bytes, encoding: str = "utf-8") -> Optional[List]:
    """Decode a SQLite record; None if malformed."""
    h = _record_header(payload)
    if h is None:
        return None
    return _decode_values(h[1], payload, h[0], encoding)


@dataclass
class DbHeader:
    page_size: int
    reserved: int
    freelist_trunk: int
    freelist_count: int
    page_count: int
    encoding: str

    @property
    def usable(self) -> int:
        return self.page_size - self.reserved


def read_header(blob: bytes) -> DbHeader:
    """Parse the 100-byte database header.  A blob that is too short or declares a page size SQLite
    cannot use yields ``page_size == 0`` (no pages), never an exception."""
    if len(blob) < 100:
        return DbHeader(0, 0, 0, 0, 0, "utf-8")
    ps = struct.unpack(">H", blob[16:18])[0]
    ps = 65536 if ps == 1 else ps
    if ps < 512 or ps & (ps - 1):
        return DbHeader(0, 0, 0, 0, 0, "utf-8")
    enc = {1: "utf-8", 2: "utf-16-le", 3: "utf-16-be"}.get(struct.unpack(">I", blob[56:60])[0], "utf-8")
    return DbHeader(ps, blob[20], struct.unpack(">I", blob[32:36])[0],
                    struct.unpack(">I", blob[36:40])[0], struct.unpack(">I", blob[28:32])[0], enc)


@dataclass
class WalFrame:
    index: int          # 0-based frame number
    pgno: int
    commit_size: int    # non-zero => commit frame
    salt1: int
    salt2: int
    offset: int         # byte offset of the page data inside the -wal file
    data: bytes
    generation: str     # 'current' | 'stale'


def read_wal(path: str) -> Tuple[Optional[int], List[WalFrame]]:
    """Read all frames of a -wal file (no checksum enforcement, salts tagged)."""
    if not os.path.exists(path) or os.path.getsize(path) < 32:
        return None, []
    with open(path, "rb") as fh:
        b = fh.read()
    magic = struct.unpack(">I", b[0:4])[0]
    if magic not in (0x377F0682, 0x377F0683):
        return None, []
    page_size = struct.unpack(">I", b[8:12])[0]
    if page_size < 512 or page_size > 65536 or page_size & (page_size - 1):
        return None, []
    s1, s2 = struct.unpack(">II", b[16:24])
    frames = []
    off, idx = 32, 0
    while off + 24 + page_size <= len(b):
        pgno, commit, fs1, fs2 = struct.unpack(">IIII", b[off:off + 16])
        if pgno == 0:
            break
        gen = "current" if (fs1, fs2) == (s1, s2) else "stale"
        frames.append(WalFrame(idx, pgno, commit, fs1, fs2, off + 24, b[off + 24: off + 24 + page_size], gen))
        off += 24 + page_size
        idx += 1
    return page_size, frames


@dataclass
class JournalPage:
    index: int          # 0-based record number in the -journal file
    pgno: int
    offset: int         # byte offset of the page data inside the -journal file
    data: bytes
    group: int          # 0 = records of the journal's last transaction, >0 = remnants of older ones


def read_journal(path: str, page_size: int, max_pgno: int) -> List[JournalPage]:
    """Page images left in a rollback journal (``-journal``).

    A rollback journal holds the ORIGINAL content of every page a transaction changed.  In
    journal_mode=PERSIST the file stays after commit with only its 28-byte header zeroed, and a
    journal copied in the middle of a transaction still has its header.  Records are
    ``page number (4) | page image | checksum (4)`` and start one sector after the header; the
    checksum is ``nonce + sum of every 200th byte of the page``.  With the header zeroed the sector
    size is found by trying the legal values and the nonce is derived from the records themselves:
    consecutive records with the same nonce belong to one transaction, a change of nonce marks
    the remnants of an older, longer journal that the last one did not overwrite.
    (Only the first journal segment is read.)
    """
    try:
        if page_size < 512 or not os.path.exists(path) or os.path.getsize(path) < 512 + page_size + 8:
            return []
        with open(path, "rb") as fh:
            b = fh.read()
    except OSError:
        return []
    rec = page_size + 8

    def parse(sector: int) -> List[JournalPage]:
        out, off, k, nonce, group = [], sector, 0, None, 0
        while off + rec <= len(b):
            pgno = struct.unpack(">I", b[off:off + 4])[0]
            if not 1 <= pgno <= max_pgno:
                break
            data = b[off + 4: off + 4 + page_size]
            total, i = 0, page_size - 200
            while i > 0:
                total += data[i]
                i -= 200
            n = (struct.unpack(">I", b[off + 4 + page_size: off + rec])[0] - total) & 0xFFFFFFFF
            if nonce is None:
                nonce = n
            elif n != nonce:
                nonce, group = n, group + 1
            out.append(JournalPage(k, pgno, off + 4, data, group))
            off += rec
            k += 1
        # a nonce seen on a single record proves nothing, except for the very first record
        sizes: Dict[int, int] = {}
        for j in out:
            sizes[j.group] = sizes.get(j.group, 0) + 1
        return [j for j in out if sizes[j.group] >= 2 or j.group == 0]

    sectors = [512, 1024, 2048, 4096, 8192, 16384, 32768, 65536]
    if b[:8] == b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7":
        declared = struct.unpack(">I", b[20:24])[0]
        if declared in sectors:
            return parse(declared)
    best: List[JournalPage] = []
    for sector in sectors:
        got = parse(sector)
        if sum(1 for j in got if j.group == 0) > sum(1 for j in best if j.group == 0):
            best = got
    return best


# ---------------------------------------------------------------------------
# carving
# ---------------------------------------------------------------------------
# Origins.  The confidence label is a function of the origin (RecordCarver.confidence):
#
#   high    'wal-frame'   intact b-tree cell in a WAL frame; an overflow chain, if any, was read
#                         from the same WAL snapshot (the frames of that transaction or earlier)
#           'main-file'   intact b-tree cell in the main-file image of a table page
#           'freelist'    intact b-tree cell on a freelist page, payload entirely inside the page
#           'journal'     intact b-tree cell in a page image of the rollback journal (the page as
#                         it was before the journalled transaction changed it)
#   medium  'freeblock'   complete record carved from unallocated space (freeblock, gap before the
#                         cell-content area, or a freed page without cell pointers); structure,
#                         lengths and column types validated, not overlapped by anything newer
#           '<origin>-unverified'
#                         intact cell whose overflow chain is structurally complete but had to be
#                         read from pages that cannot be tied to the same point in time
#           'index'       intact cell of an INDEX b-tree (WAL frame, main file or freelist page):
#                         only the indexed columns and the rowid of the row are known
#           'index-freeblock'
#                         complete index entry found in the unallocated space of an index page
#   low     '<origin>-partial'
#                         the record was located but part of it is known to be unreliable: its
#                         tail is overlapped by a newer cell/record, or its overflow chain passes
#                         through pages that have since been re-used.  Only the bytes that are
#                         certainly the record's own are returned (later columns are None).
#           'index-freeblock-partial'
#                         index entry whose first bytes were overwritten by a freeblock header and
#                         whose lost column lengths were re-derived from the size of the freed cell
#
# Rows with an 'index...' origin are key-only: columns the index does not hold are None, which
# means "not recovered", not SQL NULL.  They are returned only when no table record of the same
# row was recovered; otherwise their location is appended to that row's ``corroboration`` list.
ORIGIN_SUFFIX_UNVERIFIED = "-unverified"
ORIGIN_SUFFIX_PARTIAL = "-partial"
_CONF_RANK = {"high": 0, "medium": 1, "low": 2}


@dataclass
class CarvedRow:
    table: str
    rowid: Optional[int]
    values: List
    origin: str          # see the origin table above
    location: str        # human readable e.g. 'WAL frame 812 (page 344, current generation) cell@0x1a2'
    status: str = "unknown"  # deleted | superseded | live | unknown (identity of the row not recoverable)
    confidence: str = ""     # high | medium | low (== RecordCarver.confidence(origin))
    corroboration: List[str] = field(default_factory=list)  # index entries that hold the same row
    # Column indexes whose value must not be relied on: bytes missing or cut off at an overwritten
    # boundary (the value is then None or a prefix), read through an unverifiable overflow chain,
    # text that is not valid in the database encoding, or - for key-only index rows - columns the
    # index does not hold.  Empty for an intact record.
    suspect_columns: List[int] = field(default_factory=list)


@dataclass
class TableInfo:
    name: str
    root: int
    columns: List[str]
    rowid_alias: Optional[int]  # index of INTEGER PRIMARY KEY column (stored as NULL in record)
    without_rowid: bool
    specs: List[Tuple[str, bool]] = field(default_factory=list)  # per column: (affinity I/T/B/R/N, NOT NULL)
    # Rows written before ALTER TABLE ADD COLUMN store fewer values.  A column that is NOT NULL
    # without a default (or part of the key) cannot have been added later, so every stored record
    # has at least min_cols values; the missing ones read as the column defaults.
    min_cols: int = 0
    defaults: List = field(default_factory=list)

    def widths(self) -> range:
        n = len(self.columns)
        return range(max(1, min(self.min_cols or n, n)), n + 1)


@dataclass
class IndexInfo:
    name: str
    table: str
    root: int
    cols: List[int]                  # table column index of each key column (the rowid follows them)
    specs: List[Tuple[str, bool]]    # (affinity, NOT NULL) of each key column


def _index_fits(ix: IndexInfo, types: Sequence[int]) -> bool:
    """Could a record with these serial types be an entry (key columns + rowid) of this index?"""
    if len(types) != len(ix.cols) + 1:
        return False
    for (aff, notnull), t in zip(ix.specs, types):
        if t in (10, 11):
            return False
        if t == 0:
            if notnull:
                return False
        elif aff in ("I", "R"):
            if t > 9:
                return False
        elif aff == "T":
            if t < 12:
                return False
    return 1 <= types[-1] <= 6 or types[-1] in (8, 9)


def _printable(v) -> bool:
    """Text that is valid in the database encoding and has no control characters."""
    return isinstance(v, str) and not any(ord(ch) < 32 and ch not in "\t\n\r" or ord(ch) == 127 for ch in v)


def _widen(lo: int, hi: int) -> Tuple[int, int]:
    """Range an unseen integer of a column may plausibly fall in, from the live min / max."""
    span = max(hi - lo, abs(hi), abs(lo), 16)
    return lo - span, hi + span


_INT_SIZES = {1: 1, 2: 2, 3: 3, 4: 4, 6: 5, 8: 6}      # stored length -> serial type


def _affinity(decl: Optional[str]) -> str:
    """SQLite column affinity from the declared type (I, T, B, R or N)."""
    d = (decl or "").upper()
    if "INT" in d:
        return "I"
    if "CHAR" in d or "CLOB" in d or "TEXT" in d:
        return "T"
    if "BLOB" in d or not d:
        return "B"
    if "REAL" in d or "FLOA" in d or "DOUB" in d:
        return "R"
    return "N"


def _fits(ti: TableInfo, types: Sequence[int], exact: bool = True) -> bool:
    """Could a record with these serial types be a row of this table?

    Uses the declared column affinities and NOT NULL constraints.  ``exact=False`` also accepts
    records with fewer columns (rows written before an ALTER TABLE ADD COLUMN).
    """
    n = len(ti.columns)
    if not types or len(types) > n or (exact and len(types) != n):
        return False
    for i, t in enumerate(types):
        if not _col_fits(ti, i, t):
            return False
    return True


def _col_fits(ti: TableInfo, i: int, t: int) -> bool:
    """May column i of this table hold a value of serial type t?"""
    if t in (10, 11):
        return False
    if i == ti.rowid_alias:
        return t == 0                # INTEGER PRIMARY KEY is stored as NULL; the value is the rowid
    aff, notnull = ti.specs[i] if i < len(ti.specs) else ("B", False)
    if t == 0:
        return not notnull
    if aff in ("I", "R"):
        return t <= 9
    if aff == "T":
        return t >= 12
    return True


def _first_two_masks(tabs: Sequence[TableInfo]) -> Tuple[bytes, bytes]:
    """256-entry lookup tables: may this byte be the serial type of column 0 / column 1 of any of the
    tables?  A byte >= 0x80 starts a multi-byte varint and always passes (decided by the full parse)."""
    m0, m1 = bytearray(256), bytearray(256)
    for v in range(256):
        if v >= 128:
            m0[v] = m1[v] = 1
            continue
        for ti in tabs:
            if _col_fits(ti, 0, v):
                m0[v] = 1
            if len(ti.columns) < 2 or _col_fits(ti, 1, v):
                m1[v] = 1
    return bytes(m0), bytes(m1)


_LITERAL = re.compile(r"^\s*(?:(?P<null>null)|(?P<int>[+-]?\d+)|(?P<real>[+-]?(?:\d+\.\d*|\.\d+)(?:e[+-]?\d+)?)|"
                      r"'(?P<str>(?:[^']|'')*)'|x'(?P<hex>(?:[0-9a-f]{2})*)'|(?P<true>true)|(?P<false>false))\s*$", re.I)


def _default_value(text):
    """Python value of a column DEFAULT when it is a plain literal (never evaluated as SQL)."""
    if text is None:
        return None
    m = _LITERAL.match(str(text).strip().strip("()"))
    if not m:
        return None
    if m.group("int") is not None:
        digits = m.group("int")
        if len(digits) > 40:                     # no real default is this long (and int() caps at 4300 digits)
            return None
        return int(digits)
    if m.group("real") is not None:
        return float(m.group("real"))
    if m.group("str") is not None:
        return m.group("str").replace("''", "'")
    if m.group("hex") is not None:
        return bytes.fromhex(m.group("hex"))
    if m.group("true"):
        return 1
    if m.group("false"):
        return 0
    return None


def _types_prefilter(tabs: Sequence["TableInfo"], k: int = 3) -> bytes:
    """Regex fragment matching the first ``k`` serial types any of the tables allows.  A serial type
    of two or three bytes (a text / blob of 58 bytes or more) is let through only for a column that
    may hold text or a blob; longer varints do not occur for values that fit in a page."""
    expr = b""
    for col in range(k):
        mask = [0] * 256
        for v in range(128):
            if any(col >= len(ti.columns) or _col_fits(ti, col, v) for ti in tabs):
                mask[v] = 1
        alt = _byte_class(mask)
        if any(col >= len(ti.columns) or _col_fits(ti, col, 128) for ti in tabs):
            alt += b"|[\x81-\xff][\x00-\x7f]|[\x81-\xff][\x80-\xff][\x00-\x7f]"
        expr += b"(?:" + alt + b")"
    return expr


def _byte_class(mask: Sequence[int]) -> bytes:
    """Regex character class of the byte values whose mask entry is set."""
    return b"[" + b"".join(re.escape(bytes([v])) for v in range(256) if mask[v]) + b"]"


def _signature_bits(ti: TableInfo, width: Optional[int] = None) -> float:
    """Roughly -log2 of the chance that random bytes pass the header test of this table (for a
    record that stores only the first ``width`` columns)."""
    bits = 8.0                       # the header-length byte must match exactly
    for i, (aff, _nn) in enumerate(ti.specs[:width]):
        if i == ti.rowid_alias:
            bits += 8.0
        elif aff in ("I", "R"):
            bits += 4.7
    return bits


_STRONG_BITS = 26.0    # >= 4 integer columns: a chance match is < 1e-7 per byte offset
_HEADLESS_BITS = 22.0  # same scale; required when the header-length byte itself was overwritten


@dataclass
class _Cand:
    """A record found in unallocated space."""
    start: int                 # offset of the record header (of the first surviving byte if headless)
    end: int                   # end of the bytes the cell occupies in this page
    cell: Optional[int]        # start of the cell, when known
    rowid: Optional[int]
    ti: TableInfo
    types: List[int]
    body: int                  # offset of the record body
    hlen: int
    plen: int                  # total payload length
    local: int                 # payload bytes stored in this page
    ovfl: int                  # first overflow page, 0 if none
    partial: bool = False      # tail overlapped by something newer
    cut: int = 0               # when partial: page offset up to which the bytes are the record's own
    dead: bool = False         # a record header is here but the record cannot be completed; it still
    #                            proves that whatever was stored underneath has been overwritten


class RecordCarver:
    """Recover deleted / superseded rows from a database and its WAL."""

    def __init__(self, db_path: str, max_pages: int = 400_000):
        self.db_path = db_path
        with open(db_path, "rb") as fh:
            self.main = fh.read()
        self.hdr = read_header(self.main)
        self.ps = self.hdr.page_size
        self.max_pages = max_pages
        self.wal_ps, self.frames = read_wal(db_path + "-wal")
        if self.wal_ps and self.wal_ps != self.ps:
            self.frames = []
        self.journal: List[JournalPage] = read_journal(
            db_path + "-journal", self.ps, (len(self.main) // self.ps if self.ps else 0) + 16)
        self.tables: Dict[str, TableInfo] = {}
        self.indexes: Dict[str, IndexInfo] = {}
        self._live_cache: Dict[str, tuple] = {}
        self._chain_cache: Dict[tuple, tuple] = {}
        self._chain_budget = MAX_OVERFLOW_PAGES  # overflow pages that may be read (uncached) in one run
        self._live_failed: set = set()           # tables whose live rows could not be read
        self._prior_cache: Dict[str, tuple] = {}
        self._latest: Dict[int, bytes] = {}
        self._latest_pos: Dict[int, int] = {}
        self._latest_ready = False
        self._gens: Optional[List[dict]] = None
        self._gen_of: List[int] = []
        self._plans: Dict[tuple, Optional[tuple]] = {}
        self._regions_done: set = set()
        self._entry_memo: Dict[tuple, Optional[tuple]] = {}
        npages = len(self.main) // self.ps if self.ps else 0
        self.max_pgno = max([npages] + [f.pgno for f in self.frames])
        self._max_payload = (self.max_pgno + 1) * max(self.ps, 1)

    # -- page images ---------------------------------------------------------
    def main_page(self, pgno: int) -> Optional[bytes]:
        off = (pgno - 1) * self.ps
        if pgno < 1 or self.ps <= 0 or off + self.ps > len(self.main):
            return None
        return self.main[off: off + self.ps]

    def _build_latest(self):
        if self._latest_ready:
            return
        last_commit = -1
        for f in self.frames:
            if f.generation == "current" and f.commit_size:
                last_commit = f.index
        for pos, f in enumerate(self.frames):
            if f.generation == "current" and f.index <= last_commit:
                self._latest[f.pgno] = f.data
                self._latest_pos[f.pgno] = pos
        self._latest_ready = True

    def latest_page(self, pgno: int) -> Optional[bytes]:
        """Page as SQLite would see it: last committed current-generation frame, else main file."""
        self._build_latest()
        return self._latest.get(pgno) or self.main_page(pgno)

    # -- WAL snapshots ---------------------------------------------------------
    def _generations(self) -> List[dict]:
        """Runs of consecutive frames that share a salt pair (one run per WAL generation)."""
        if self._gens is None:
            gens: List[dict] = []
            gen_of = []
            for pos, f in enumerate(self.frames):
                salt = (f.salt1, f.salt2)
                if not gens or gens[-1]["salt"] != salt:
                    gens.append({"salt": salt, "current": f.generation == "current", "first": pos, "last": pos,
                                 "pages": {}, "commits": []})
                g = gens[-1]
                g["last"] = pos
                g["pages"].setdefault(f.pgno, []).append(pos)
                if f.commit_size:
                    g["commits"].append(pos)
                gen_of.append(len(gens) - 1)
            self._gens, self._gen_of = gens, gen_of
        return self._gens

    def _frame_snapshot(self, pos: int):
        """Page getter for the database as it was when the transaction of frame ``pos`` ended.

        Returns ``get(pgno) -> (page bytes or None, consistent)``.  ``consistent`` is True only when
        the returned bytes provably are that page at that point in time:

        * the newest frame of the page in the same WAL generation at or before the commit frame of
          the transaction (False if the transaction wrote the page more than once), or
        * for the current generation, the main-file page when no later frame of this generation
          could have been checkpointed over it.

        For a stale generation the fall-backs (frames of older generations, then the main file) are
        returned with consistent=False: the frames that would prove it may have been overwritten.
        """
        gens = self._generations()
        gi = self._gen_of[pos]
        g = gens[gi]
        commits = g["commits"]
        k = bisect.bisect_left(commits, pos)
        bound = commits[k] if k < len(commits) else g["last"]
        prev = commits[k - 1] if k > 0 else g["first"] - 1
        frames = self.frames

        def get(p: int):
            lst = g["pages"].get(p)
            if lst:
                j = bisect.bisect_right(lst, bound) - 1
                if j >= 0:
                    once = j == 0 or lst[j - 1] <= prev
                    return frames[lst[j]].data, once
            if g["current"]:
                page = self.main_page(p)
                if page is None:
                    return None, False
                if lst and any(frames[x].data == page for x in lst):
                    return page, False       # a later frame of this page may have been backfilled
                return page, True
            for og in gens[gi + 1:]:
                ol = og["pages"].get(p)
                if ol:
                    return frames[ol[-1]].data, False
            return self.main_page(p), False

        return get

    # -- schema ----------------------------------------------------------------
    def load_schema(self, con: sqlite3.Connection):
        for name, root, sql in con.execute(
                "select name, rootpage, sql from sqlite_master where type='table' and sql is not null"):
            if not root:
                continue
            try:
                info = list(con.execute(f'pragma table_info({_qi(name)})'))
            except sqlite3.Error:
                continue
            if not info:
                continue
            cols = [r[1] for r in info]
            pk = [r for r in info if r[5]]
            alias = None
            wr = "WITHOUT ROWID" in (sql or "").upper()
            if len(pk) == 1 and (pk[0][2] or "").upper() == "INTEGER" and not wr:
                alias = cols.index(pk[0][1])
            specs = [(_affinity(r[2]), bool(r[3])) for r in info]
            fixed = [i for i, r in enumerate(info) if r[5] or (r[3] and r[4] is None)]
            self.tables[name] = TableInfo(name, root, cols, alias, wr, specs,
                                          min_cols=(max(fixed) + 1) if fixed else 1,
                                          defaults=[_default_value(r[4]) for r in info])
        # indexes of rowid tables whose key columns are plain table columns
        for name, tbl, root in list(con.execute(
                "select name, tbl_name, rootpage from sqlite_master where type='index'")):
            ti = self.tables.get(tbl)
            if not root or ti is None or ti.without_rowid:
                continue
            try:
                keys = [r for r in con.execute(f'pragma index_xinfo({_qi(name)})') if r[5]]
            except sqlite3.Error:
                continue
            if not keys or any(r[1] is None or r[1] < 0 or r[1] >= len(ti.columns) for r in keys):
                continue                         # expression index
            cols = [r[1] for r in keys]
            self.indexes[name] = IndexInfo(name, tbl, root, cols, [ti.specs[c] for c in cols])

    def table_pages(self, root: int, image="latest") -> List[int]:
        """All pages of a table (or index) b-tree, interior + leaves, in a page image."""
        getp = self.latest_page if image == "latest" else self.main_page
        seen, stack, out = set(), [root], []
        while stack and len(seen) < self.max_pages:
            p = stack.pop()
            if p in seen or p < 1:
                continue
            seen.add(p)
            page = getp(p)
            if not page:
                continue
            h = 100 if p == 1 else 0
            if len(page) < h + 12:
                continue
            t = page[h]
            out.append(p)
            if t in (5, 2):  # interior table / interior index: same child-pointer layout
                n = struct.unpack(">H", page[h + 3:h + 5])[0]
                n = min(n, (len(page) - h - 12) // 2)
                stack.append(struct.unpack(">I", page[h + 8:h + 12])[0])
                for k in range(n):
                    cp = struct.unpack(">H", page[h + 12 + 2 * k: h + 14 + 2 * k])[0]
                    if cp + 4 <= len(page):
                        stack.append(struct.unpack(">I", page[cp:cp + 4])[0])
        return out

    def _freelist(self, image: str = "latest") -> Tuple[List[int], List[int], List[int]]:
        """(trunk pages, leaf pages, both in order of discovery) of the freelist in a page image."""
        getp = self.latest_page if image == "latest" else self.main_page
        p1 = getp(1) or self.main[:100]
        trunks: List[int] = []
        leaves: List[int] = []
        order: List[int] = []
        if len(p1) < 100:
            return trunks, leaves, order
        trunk = read_header(p1).freelist_trunk
        seen = set()
        per = max(0, (self.hdr.usable - 8) // 4)
        while trunk and trunk not in seen and 1 < trunk <= self.max_pgno and len(seen) < self.max_pages:
            seen.add(trunk)
            page = getp(trunk)
            if not page or len(page) < 8:
                break
            nxt, cnt = struct.unpack(">II", page[0:8])
            trunks.append(trunk)
            order.append(trunk)
            for k in range(min(cnt, per)):
                leaf = struct.unpack(">I", page[8 + 4 * k: 12 + 4 * k])[0]
                if 1 < leaf <= self.max_pgno and leaf not in seen:
                    seen.add(leaf)
                    leaves.append(leaf)
                    order.append(leaf)
            trunk = nxt
        return trunks, leaves, order

    def freelist_pages(self) -> List[int]:
        return self._freelist("latest")[2]

    # -- cell parsing ------------------------------------------------------------
    def _local(self, plen: int) -> int:
        """Number of payload bytes a table-leaf cell keeps in its own page."""
        U = self.hdr.usable
        X = U - 35
        if plen <= X:
            return plen
        M = ((U - 12) * 32 // 255) - 23
        K = M + ((plen - M) % (U - 4))
        return K if K <= X else M

    def _overflow(self, first_ovfl: int, need: int, getp) -> bytes:
        """Best-effort read of an overflow chain (kept for callers of leaf_cells)."""
        out, p, seen = bytearray(), first_ovfl, set()
        U = self.hdr.usable
        while p and len(out) < need and p not in seen and len(seen) < self.max_pages:
            seen.add(p)
            page = getp(p)
            if not page or len(page) < 4:
                break
            out += page[4:U]
            p = struct.unpack(">I", page[0:4])[0]
        return bytes(out[:need])

    def _read_chain(self, first: int, need: int, get):
        """Follow an overflow chain for exactly ``need`` bytes.

        ``get(pgno) -> (bytes, consistent)``.  Returns (data, pages, all_consistent, zero_page) or
        None when the chain is structurally broken (page out of range, loop, ends early, or does
        not end where the payload ends).
        """
        U = self.hdr.usable
        per = U - 4
        if need <= 0 or per <= 0:
            return None
        npages = -(-need // per)
        if npages > self.max_pgno:
            return None
        # Many cells can point into one chain (crafted or damaged pages): read each chain once per
        # page source, and bound the total overflow work of a run.
        ck = (id(get), first, need)
        hit = self._chain_cache.get(ck)
        if hit is not None and hit[0] is get:
            return hit[1]
        if self._chain_budget < npages:
            return None
        self._chain_budget -= npages
        r = self._read_chain_uncached(first, need, get, U, per, npages)
        if len(self._chain_cache) < 512:
            self._chain_cache[ck] = (get, r)     # keeps ``get`` alive so its id cannot be reused
        return r

    def _read_chain_uncached(self, first, need, get, U, per, npages):
        out, pages, seen = [], [], set()
        consistent, zero, p = True, False, first
        for _ in range(npages):
            if p < 2 or p > self.max_pgno or p in seen:
                return None
            seen.add(p)
            page, cons = get(p)
            if not page or len(page) < U:
                return None
            consistent = consistent and cons
            if page.count(0) == len(page):
                zero = True
            out.append(page[4:U])
            pages.append(p)
            p = struct.unpack(">I", page[0:4])[0]
        if p != 0:
            return None
        return b"".join(out)[:need], pages, consistent, zero

    def _complete(self, local_bytes: bytes, ovfl: int, need: int, get, released):
        """Append the overflow part of a payload.  -> (payload or None, trust)

        trust: 'ok' (same consistent image), 'unverified' (structurally complete chain that cannot
        be tied to the record's point in time) or 'damaged' (a chain page has since been re-used).
        ``released`` = (trunk set, leaf set) of the freelist when the record itself sits in storage
        SQLite has released: then every chain page must still be a freelist leaf.
        """
        if not ovfl:
            return local_bytes, "ok"
        r = self._read_chain(ovfl, need, get)
        if r is None:
            return None, None
        data, pages, consistent, zero = r
        if released is not None:
            trust = "unverified" if all(p in released[1] for p in pages) and not zero else "damaged"
        elif consistent:
            trust = "ok"
        else:
            trust = "damaged" if zero else "unverified"
        return local_bytes + data, trust

    def _cell_at(self, page: bytes, cp: int):
        """Parse the table-leaf cell at offset cp -> (plen, rowid, payload offset, local, ovfl, end)."""
        U = self.hdr.usable
        plen, i = _varint(page, cp)
        rowid = page[i]
        if rowid < 0x80:
            i += 1
        else:
            rowid, i = _varint(page, i)
            if rowid >= 1 << 63:
                rowid -= 1 << 64
        if plen > self._max_payload:
            raise IndexError
        local = self._local(plen)
        end = i + local
        ovfl = 0
        if local < plen:
            if end + 4 > U:
                raise IndexError
            ovfl = struct.unpack(">I", page[end:end + 4])[0]
            end += 4
        elif end > U:
            raise IndexError
        return plen, rowid, i, local, ovfl, end

    def _iter_cells(self, page: bytes, pgno: int):
        """(cell offset, plen, rowid, payload offset, local, ovfl, end) for a table-leaf page."""
        h = 100 if pgno == 1 else 0
        U = self.hdr.usable
        if len(page) < U or U < h + 8 or page[h] != 13:
            return
        n = struct.unpack(">H", page[h + 3:h + 5])[0]
        n = min(n, (U - h - 8) // 2)
        ptr_end = h + 8 + 2 * n
        for k in range(n):
            cp = struct.unpack(">H", page[h + 8 + 2 * k: h + 10 + 2 * k])[0]
            if cp < ptr_end or cp >= U:
                continue
            try:
                yield (cp,) + self._cell_at(page, cp)
            except (IndexError, struct.error):
                continue

    def _index_local(self, plen: int) -> int:
        """Number of payload bytes an index cell keeps in its own page."""
        U = self.hdr.usable
        X = ((U - 12) * 64 // 255) - 23
        if plen <= X:
            return plen
        M = ((U - 12) * 32 // 255) - 23
        K = M + ((plen - M) % (U - 4))
        return K if K <= X else M

    def _iter_index_cells(self, page: bytes, pgno: int):
        """(cell offset, plen, payload offset, local, ovfl, end) for an index leaf / interior page.
        Interior index cells carry real entries too (after their 4-byte child pointer)."""
        h = 100 if pgno == 1 else 0
        U = self.hdr.usable
        if len(page) < U or U < h + 12 or page[h] not in (2, 10):
            return
        skip = 4 if page[h] == 2 else 0
        hdr = 12 if page[h] == 2 else 8
        n = struct.unpack(">H", page[h + 3:h + 5])[0]
        n = min(n, (U - h - hdr) // 2)
        ptr_end = h + hdr + 2 * n
        for k in range(n):
            cp = struct.unpack(">H", page[h + hdr + 2 * k: h + hdr + 2 + 2 * k])[0]
            if cp < ptr_end or cp >= U:
                continue
            try:
                plen, i = page[cp + skip], cp + skip + 1
                if plen >= 0x80:
                    plen, i = _varint(page, cp + skip)
            except IndexError:
                continue
            if plen > self._max_payload:
                continue
            local = self._index_local(plen)
            end, ovfl = i + local, 0
            if local < plen:
                if end + 4 > U:
                    continue
                ovfl = struct.unpack(">I", page[end:end + 4])[0]
                end += 4
            elif end > U:
                continue
            yield cp, plen, i, local, ovfl, end

    def _index_free_regions(self, page: bytes, pgno: int) -> Tuple[List[Tuple[int, int]], List[int]]:
        """Like _free_regions, for an index leaf / interior page."""
        h = 100 if pgno == 1 else 0
        U = self.hdr.usable
        if len(page) < U or U < h + 16 or page[h] not in (2, 10):
            return [], []
        hdr = 12 if page[h] == 2 else 8
        n = struct.unpack(">H", page[h + 3:h + 5])[0]
        ptr_end = h + hdr + 2 * n
        if ptr_end > U:
            return [], []
        cells = sorted((cp, end) for cp, _p, _i, _l, _o, end in self._iter_index_cells(page, pgno))
        regions, pos = [], ptr_end
        for a, b in cells:
            if a > pos:
                regions.append((pos, a))
            pos = max(pos, b)
        if pos < U:
            regions.append((pos, U))
        anchors = [a for a, _b in regions if a != ptr_end]
        fb, guard = struct.unpack(">H", page[h + 1:h + 3])[0], 0
        while fb and ptr_end <= fb <= U - 4 and guard < 4096:
            guard += 1
            anchors.append(fb)
            nxt = struct.unpack(">H", page[fb:fb + 2])[0]
            if nxt <= fb:
                break
            fb = nxt
        return regions, anchors

    def _index_priors(self, con: sqlite3.Connection, ix: IndexInfo):
        """What live rows say about the key columns of an index: observed text / blob byte lengths per
        column, widened integer range per column, widened rowid range (None = nothing live)."""
        if ix.name not in self._prior_cache:
            ti = self.tables[ix.table]
            lens = [set() for _ in ix.cols]
            rng: List[Optional[Tuple[int, int]]] = [None] * len(ix.cols)
            rrng = None
            try:
                cols = ",".join(_qi(ti.columns[c]) for c in ix.cols)
                for row in con.execute(f'select rowid, {cols} from {_qi(ix.table)}'):
                    r = row[0]
                    rrng = (r, r) if rrng is None else (min(rrng[0], r), max(rrng[1], r))
                    for k, v in enumerate(row[1:]):
                        if isinstance(v, str):
                            if len(lens[k]) < 64:
                                lens[k].add(len(v.encode(self.hdr.encoding, "ignore")))
                        elif isinstance(v, (bytes, memoryview)):
                            if len(lens[k]) < 64:
                                lens[k].add(len(v))
                        elif isinstance(v, int):
                            rng[k] = (v, v) if rng[k] is None else (min(rng[k][0], v), max(rng[k][1], v))
            except sqlite3.Error:
                pass
            self._prior_cache[ix.name] = (lens, [_widen(*x) if x else None for x in rng],
                                          _widen(*rrng) if rrng else None)
        return self._prior_cache[ix.name]

    def _index_plausible(self, ix: IndexInfo, vals: Sequence, priors) -> bool:
        """Content test for an index entry that was NOT reached through a cell pointer.  A record of
        two or three small columns fits by chance far more easily than a table row, so the values
        themselves must make sense."""
        _lens, rng, rrng = priors
        rowid = vals[-1]
        if not isinstance(rowid, int) or isinstance(rowid, bool) or rowid < 1:
            return False
        if rrng is not None and not rrng[0] <= rowid <= rrng[1]:
            return False
        content = False
        for k, v in enumerate(vals[:-1]):
            if isinstance(v, str):
                if not _printable(v):
                    return False
                content = content or bool(v)
            elif isinstance(v, bytes):
                if ix.specs[k][0] == "T":        # undecodable text
                    return False
                content = content or bool(v.strip(b"\x00"))
            elif isinstance(v, int):
                if rng[k] is not None and not rng[k][0] <= v <= rng[k][1]:
                    return False
                content = True
            elif v is not None:
                content = True
        return content

    def _index_entry_at(self, page: bytes, s: int, hi: int, ixs: Sequence[IndexInfo], pkey: tuple = ()):
        """Complete index cell (payload length + record) starting at s and ending inside the region.
        -> (index, values, end) or None.  Entries with an overflow chain are not carved."""
        try:
            if page[s] == 0x80:
                return None
            plen, i = _varint(page, s)
        except IndexError:
            return None
        if plen < 3 or i + plen > hi or plen != self._index_local(plen):
            return None
        raw = page[i:i + plen]
        mk = (pkey or tuple(ix.name for ix in ixs), raw)   # the same entry is in every image of its page
        if mk in self._entry_memo:
            r = self._entry_memo[mk]
            return None if r is None else (r[0], r[1], i + plen)
        r = None
        h = _record_header(raw, 0, canonical=True)
        if h is not None and h[0] + sum(_serial_len(t) for t in h[1]) == plen:
            match = [ix for ix in ixs if _index_fits(ix, h[1])]
            if len(match) == 1:
                vals = _decode_values(h[1], raw, h[0], self.hdr.encoding)
                if vals is not None:
                    r = (match[0], vals)
        self._entry_memo[mk] = r
        return None if r is None else (r[0], r[1], i + plen)

    def _index_rebuild(self, page: bytes, a: int, e: int, ix: IndexInfo, priors) -> List[List]:
        """Re-derive an index cell that occupied exactly page[a:e] and lost its first 4 bytes to a
        freeblock header (reduced to the
        cases that have one answer).

        The lost bytes are the payload-length varint (1 or 2 bytes), the one-byte record-header
        length and the first one or two serial types.  The surviving serial types are read at a+4;
        the total length of the lost columns follows from the size of the freed cell.  A lost text
        column must have a byte length seen in a live row unless it is the only lost column; a lost
        integer of length 0 (NULL / 0 / 1) cannot be told apart and is not accepted.
        Returns every distinct reading that passes the content test (the caller wants exactly one).
        """
        n = len(ix.cols) + 1
        size = e - a
        lens, _rng, _rrng = priors
        enc = self.hdr.encoding
        out: List[List] = []
        for lp in (1, 2):
            plen = size - lp
            if plen < 3 or (plen < 128) != (lp == 1) or plen != self._index_local(plen):
                continue
            k = 3 - lp                           # bytes of the clobbered region that held serial types
            for split in ([1] * k, [k]) if k == 2 else ([1],):
                j = len(split)
                if j > n - 1:                    # the rowid type would be lost too: not handled
                    continue
                try:
                    surv, i = [], a + 4
                    for _ in range(n - j):
                        if page[i] == 0x80:
                            raise IndexError
                        t, i = _varint(page, i)
                        surv.append(t)
                except IndexError:
                    continue
                hlen = 1 + k + (i - (a + 4))
                if hlen >= 128:
                    continue
                rest = plen - hlen - sum(_serial_len(t) for t in surv)
                if rest < 0:
                    continue
                # candidate lengths of the lost columns 0..j-1
                options = []
                for c in range(j):
                    aff = ix.specs[c][0]
                    lo_len, hi_len = (0, 57) if split[c] == 1 else (58, 8185)
                    if aff == "T":
                        cand = [x for x in ([rest] if j == 1 else sorted(lens[c])) if lo_len <= x <= hi_len]
                        options.append([(x, 2 * x + 13) for x in cand])
                    elif aff in ("I", "R") and split[c] == 1:
                        options.append([(x, t) for x, t in _INT_SIZES.items()])
                    else:
                        options.append([])
                combos = [[]]
                for opt in options:
                    combos = [c0 + [o] for c0 in combos for o in opt]
                for combo in combos:
                    if sum(x for x, _t in combo) != rest:
                        continue
                    types = [t for _x, t in combo] + surv
                    if not _index_fits(ix, types):
                        continue
                    vals = _decode_values(types, page, i, enc)
                    if vals is None or not self._index_plausible(ix, vals, priors):
                        continue
                    if any(isinstance(v, str) and not v for v in vals[:j]):
                        continue
                    if vals not in out:
                        out.append(vals)
        return out

    def _scan_index_free(self, page: bytes, pgno: int, ixs: Sequence[IndexInfo], con: sqlite3.Connection):
        """Index entries in the unallocated space of an index page image.
        -> list of (offset, index, values, rebuilt)."""
        regions, anchors = self._index_free_regions(page, pgno)
        out = []
        if not regions:
            return out
        pkey = tuple(ix.name for ix in ixs)
        rx = self._plans.get(("index",) + pkey)
        if rx is None:
            # payload length, header length and the first serial type of a complete entry
            hl = [0] * 256
            t0 = [1 if v >= 128 else 0 for v in range(256)]
            for ix in ixs:
                n = len(ix.cols) + 1
                for v in range(n + 1, min(127, 3 * n + 1) + 1):
                    hl[v] = 1
                aff, notnull = ix.specs[0]
                for v in range(128):
                    if v in (10, 11) or (v == 0 and notnull) or (aff in ("I", "R") and v > 9) or (aff == "T" and 0 < v < 12):
                        continue
                    t0[v] = 1
            one = [1 if 3 <= v < 128 else 0 for v in range(256)]
            hi_b = [1 if v > 128 else 0 for v in range(256)]
            lo_b = [1 if v < 128 else 0 for v in range(256)]
            tail = _byte_class(hl) + _byte_class(t0)
            rx = re.compile(b"(?=" + _byte_class(one) + tail + b")|(?=" + _byte_class(hi_b) + _byte_class(lo_b)
                            + tail + b")", re.S)
            self._plans[("index",) + pkey] = rx
        for lo, hi in regions:
            if hi - lo < 4 or page.count(0, lo, hi) == hi - lo:
                continue
            mk = (pgno, lo, hi, "index", pkey, hash(page[lo:hi]))
            if mk in self._regions_done:
                continue
            self._regions_done.add(mk)
            # 1) complete cells (their payload-length byte survived): anywhere in the region
            hits = []
            for m in rx.finditer(page, lo, hi):
                if len(hits) >= MAX_FREE_CANDIDATES:
                    break
                s = m.start()
                r = self._index_entry_at(page, s, hi, ixs, pkey)
                if r is not None and self._index_plausible(r[0], r[1], self._index_priors(con, r[0])):
                    hits.append((s, r[2], r[0], r[1]))
            # an entry that runs into the start of a later one has lost its tail: not reported
            whole = []
            for k, (s, e, ix, vals) in enumerate(hits):
                if k + 1 < len(hits) and hits[k + 1][0] < e:
                    continue
                whole.append((s, e))
                out.append((s, ix, vals, False))
            # 2) cells that start where a freed cell is known to start and lost their first 4 bytes
            starts = [w[0] for w in whole]
            queue = sorted(set(x for x in anchors if lo <= x < hi) | set(w[1] for w in whole))
            heapq.heapify(queue)                 # (a sorted list is a heap)
            tried = set()
            # covered byte ranges as sorted, merged, disjoint intervals: membership is a bisect
            cov_starts: List[int] = []
            cov_ends: List[int] = []

            def cover(x, y):
                i = bisect.bisect_left(cov_starts, x)
                if i and cov_ends[i - 1] >= x:
                    i -= 1
                    x = cov_starts[i]
                    y = max(y, cov_ends[i])
                j = i
                while j < len(cov_starts) and cov_starts[j] <= y:
                    y = max(y, cov_ends[j])
                    j += 1
                cov_starts[i:j] = [x]
                cov_ends[i:j] = [y]

            for w in whole:
                cover(w[0], w[1])
            budget = 4 * MAX_FREE_CANDIDATES
            while queue and budget > 0:
                budget -= 1
                a = heapq.heappop(queue)
                if a in tried or a + 6 > hi:
                    continue
                at = bisect.bisect_right(cov_starts, a) - 1
                if at >= 0 and cov_ends[at] > a:
                    continue
                tried.add(a)
                ends = []
                size = struct.unpack(">H", page[a + 2:a + 4])[0]
                if 6 <= size and a + size <= hi:
                    ends.append(a + size)        # (stale) freeblock header: size of the freed cell
                k = bisect.bisect_right(starts, a)
                if k < len(starts):
                    ends.append(starts[k])
                ends.append(hi)
                for e in dict.fromkeys(ends):
                    sols = []
                    for ix in ixs:
                        for vals in self._index_rebuild(page, a, e, ix, self._index_priors(con, ix)):
                            sols.append((ix, vals))
                    if len(sols) == 1:
                        out.append((a, sols[0][0], sols[0][1], True))
                        cover(a, e)
                        if e < hi and e not in tried:
                            heapq.heappush(queue, e)
                        break
                    if sols:
                        break                    # several readings: ambiguous, do not guess
        return out

    def leaf_cells(self, page: bytes, pgno: int, getp) -> Iterator[Tuple[int, Optional[int], bytes]]:
        """(cell_offset, rowid, payload) for a table-leaf page."""
        for cp, plen, rowid, i, local, ovfl, _end in self._iter_cells(page, pgno):
            payload = page[i:i + local]
            if ovfl:
                payload += self._overflow(ovfl, plen - local, getp)
            yield cp, rowid, payload

    # -- unallocated space ---------------------------------------------------------
    def _free_regions(self, page: bytes, pgno: int) -> Tuple[List[Tuple[int, int]], List[int]]:
        """Unallocated byte ranges of a page image and the offsets where freed cells are known to start.

        For a table-leaf page: everything after the cell pointer array that is not covered by a cell
        the pointer array still references (freeblocks, the gap in front of the cell-content area,
        fragments).  For a page without a usable leaf header (freelist trunk, former overflow page):
        the whole page.  Interior and index pages are not searched.
        """
        h = 100 if pgno == 1 else 0
        U = self.hdr.usable
        if len(page) < U or U < h + 16:
            return [], []
        flag = page[h]
        n = struct.unpack(">H", page[h + 3:h + 5])[0]
        ptr_end = h + 8 + 2 * n
        if flag in (2, 5, 10) and ptr_end + (4 if flag != 10 else 0) <= U:
            return [], []
        if flag != 13 or ptr_end > U:
            return [(h, U)], []
        cells = []
        for cp, _plen, _rowid, _i, _local, _ovfl, end in self._iter_cells(page, pgno):
            cells.append((cp, end))
        cells.sort()
        regions, pos = [], ptr_end
        for a, b in cells:
            if a > pos:
                regions.append((pos, a))
            pos = max(pos, b)
        if pos < U:
            regions.append((pos, U))
        # a region that starts where a referenced cell ends starts with a freed cell; the first region
        # after the pointer array (the gap) does not
        anchors = [a for a, _b in regions if a != ptr_end]
        fb, guard = struct.unpack(">H", page[h + 1:h + 3])[0], 0
        while fb and ptr_end <= fb <= U - 4 and guard < 4096:
            guard += 1
            anchors.append(fb)
            nxt = struct.unpack(">H", page[fb:fb + 2])[0]
            if nxt <= fb:
                break
            fb = nxt
        return regions, anchors

    def _cand_from_types(self, page: bytes, start: int, body: int, hlen: int, types: List[int],
                         ti: TableInfo, body_len: Optional[int] = None) -> Optional[_Cand]:
        U = self.hdr.usable
        plen = hlen + (body_len if body_len is not None else sum(_serial_len(t) for t in types))
        if plen > self._max_payload or plen == hlen:    # a record without any stored byte proves nothing
            return None
        local = self._local(plen)
        if local < hlen:                         # the header itself spills to overflow: not carved
            return None
        end = body - hlen + local                # body - hlen = where the record header starts
        ovfl, dead = 0, False
        if local < plen:
            if end + 4 > U:
                dead = True
            else:
                ovfl = struct.unpack(">I", page[end:end + 4])[0]
                dead = ovfl < 2 or ovfl > self.max_pgno
                end += 4
        elif end > U:
            dead = True
        return _Cand(start, min(end, U), None, None, ti, types, body, hlen, plen, local, ovfl, dead=dead)

    def _try_record(self, page: bytes, s: int, lo: int, tabs: Sequence[TableInfo],
                    wanted: Sequence[str]) -> Optional[_Cand]:
        """A complete record header at offset s that fits exactly one table, and that table is wanted.

        ``tabs`` holds every table the record could belong to on this page (wanted or not): a record
        that fits two of them is ambiguous and is not attributed.
        """
        h = _record_header(page, s, canonical=True)
        if h is None:
            return None
        hlen, types = h
        n = len(types)
        match = [ti for ti in tabs if n in ti.widths() and _fits(ti, types, exact=False)]
        if len(match) != 1 or match[0].name not in wanted:
            return None
        c = self._cand_from_types(page, s, s + hlen, hlen, types, match[0])
        if c is None:
            return None
        # cell header in front of the record: payload-length varint + rowid varint
        for k in range(1, 10):
            for j in range(1, 6):
                a = s - k - j
                if a < lo:
                    break
                try:
                    plen, i = _varint(page, a)
                    if i != a + j or plen != c.plen:
                        continue
                    rowid, i = _varint(page, i)
                    if i != s:
                        continue
                except IndexError:
                    continue
                c.cell = a
                c.rowid = rowid - (1 << 64) if rowid >= 1 << 63 else rowid
                return c
        return c

    def _try_headless(self, page: bytes, s: int, tabs: Sequence[TableInfo],
                      wanted: Sequence[str]) -> Optional[_Cand]:
        """Record whose serial types start at ``s`` because the byte before them was overwritten.

        When SQLite frees a cell it writes a 4-byte freeblock header over the cell's first bytes.  If
        those were payload length + rowid + the one-byte record-header length (2+1+1 or 1+2+1), the
        serial types of all columns still start at cell+4 and the header length can be recomputed
        from them.  (When payload length and rowid take one byte each the first serial type is lost
        as well; that layout is not reconstructed.)
        """
        full = [c for c in self._headless_all(page, s, tabs, wanted) if len(c.types) == len(c.ti.columns)]
        return full[0] if full else None

    def _headless_all(self, page: bytes, s: int, tabs: Sequence[TableInfo], wanted: Sequence[str]) -> List[_Cand]:
        """Every reading of the bytes at ``s`` as the serial types of a record whose header-length byte
        is gone: one per stored column count the table allows (rows written before ALTER TABLE ADD
        COLUMN are shorter).  Empty when the types fit more than one table."""
        out: List[_Cand] = []
        owner = None
        # the bytes at s read as serial types once, shared by every candidate table: (type, end, stored bytes so far)
        dec: List[Tuple[int, int, int]] = []
        dec_done = False
        for ti in tabs:
            types, ends, acc = [], [], []
            for col in range(len(ti.columns)):
                if col == len(dec):
                    if dec_done:
                        break
                    i = dec[-1][1] if dec else s
                    try:
                        if page[i] == 0x80:      # not a shortest-form varint: SQLite never writes one
                            dec_done = True
                            break
                        t, i = _varint(page, i)
                    except IndexError:
                        dec_done = True
                        break
                    dec.append((t, i, (dec[-1][2] if dec else 0) + _serial_len(t)))
                t, e, total = dec[col]
                if not _col_fits(ti, col, t):
                    break
                types.append(t)
                ends.append(e)
                acc.append(total)                # stored bytes of the first n columns, for every n at once
            for n in ti.widths():
                if n > len(types) or ends[n - 1] - s >= 127:
                    break
                if owner is not None and owner is not ti:
                    return []                    # fits two tables: ambiguous
                owner = ti
                c = self._cand_from_types(page, s, ends[n - 1], 1 + (ends[n - 1] - s), types[:n], ti, acc[n - 1])
                # without the header-length byte an incomplete record is too weak to count as evidence
                if c is not None and not c.dead:
                    c.cell = s - 4
                    out.append(c)
        if owner is None or owner.name not in wanted:
            return []
        return out

    def _scan_plan(self, tabs: Sequence[TableInfo], rivals: Sequence[TableInfo]):
        """Lookup tables for _scan_free, cached per (tables, rivals) combination."""
        key = (tuple(ti.name for ti in tabs), tuple(ti.name for ti in rivals), tuple(len(ti.columns) for ti in tabs))
        if key in self._plans:
            return self._plans[key]
        plan = None
        tabs = [ti for ti in tabs if ti.specs and 0 < len(ti.columns) < 120]
        if tabs:
            wanted = {ti.name for ti in tabs}
            every = tabs + [ti for ti in rivals if ti.name not in wanted and ti.specs and 0 < len(ti.columns) < 120]
            # (table, stored column count) combinations whose signature is strong on its own
            strong = {(ti.name, n) for ti in tabs for n in ti.widths() if _signature_bits(ti, n) >= _STRONG_BITS}
            # a table whose signature is strong even without the header-length byte may be searched
            # for "headless" records at every offset; weaker ones only where a freed cell is known
            # to start
            headless_any = [ti for ti in every if _signature_bits(ti) - 8.0 >= _STRONG_BITS]
            headless_anchored = [ti for ti in every if _HEADLESS_BITS <= _signature_bits(ti) < _STRONG_BITS + 8.0]
            if not any(ti.name in wanted for ti in headless_any):
                headless_any = []
            if not any(ti.name in wanted for ti in headless_anchored):
                headless_anchored = []
            by_hlen: Dict[int, List[TableInfo]] = {}
            for ti in every:
                for n in ti.widths():
                    for hl in range(n + 1, min(127, 3 * n + 1) + 1):
                        if ti not in by_hlen.setdefault(hl, []):
                            by_hlen[hl].append(ti)
            # cheap rejection before any parsing: the first two serial-type bytes must be possible
            cache: Dict[tuple, Tuple[bytes, bytes]] = {}
            masks = {}
            for hl, tl in by_hlen.items():
                k = tuple(ti.name for ti in tl)
                if k not in cache:
                    cache[k] = _first_two_masks(tl)
                masks[hl] = cache[k]
            h_any0, h_any1 = _first_two_masks(headless_any) if headless_any else (b"", b"")
            # one regular expression finds every offset worth parsing (the scan itself runs in C)
            hl_mask = [1 if v in by_hlen else 0 for v in range(256)]
            alts = [b"(?=" + _byte_class(hl_mask) + _types_prefilter(every) + b")"]
            if headless_any:
                alts.append(b"(?=" + _types_prefilter(headless_any) + b")")
            rx = re.compile(b"|".join(alts), re.S)
            plan = (wanted, strong, headless_any, headless_anchored, by_hlen, masks, h_any0, h_any1, rx, key)
        self._plans[key] = plan
        return plan

    def _scan_free(self, page: bytes, pgno: int, tabs: Sequence[TableInfo],
                   rivals: Sequence[TableInfo] = (), memo=None) -> List[_Cand]:
        """Records of the tables ``tabs`` found in the unallocated space of one page image.

        ``rivals``: other tables whose rows could be on this page (ownership unknown); a record that
        also fits one of them is not attributed.
        """
        plan = self._scan_plan(tabs, rivals)
        if plan is None:
            return []
        regions, anchors = self._free_regions(page, pgno)
        if not regions:
            return []
        anchors_sorted = sorted(set(anchors))
        wanted, strong, headless_any, headless_anchored, by_hlen, masks, h_any0, h_any1, rx, plan_key = plan
        U = self.hdr.usable
        out: List[_Cand] = []
        for lo, hi in regions:
            if hi - lo < 4 or page.count(0, lo, hi) == hi - lo:
                continue
            if memo is not None:
                # successive images of a page mostly share their free space: search equal bytes once
                mk = (pgno, lo, hi, memo, plan_key, hash(page[lo:hi]))
                if mk in self._regions_done:
                    continue
                self._regions_done.add(mk)
            found: List[_Cand] = []
            pending: List[_Cand] = []            # readings that need a boundary to confirm them
            known = set(anchors_sorted[bisect.bisect_left(anchors_sorted, lo):bisect.bisect_left(anchors_sorted, hi)])
            last = -1
            for m in rx.finditer(page, lo, hi):
                if len(found) + len(pending) >= MAX_FREE_CANDIDATES:
                    break                        # more candidates than a page can hold: damaged / crafted
                s = m.start()
                c = None
                b = page[s]
                tl = by_hlen.get(b)
                if tl and s + 2 < U:
                    m0, m1 = masks[b]
                    b1 = page[s + 1]
                    if not m0[b1] or (b1 < 128 and not m1[page[s + 2]]):
                        tl = None
                if tl:
                    c = self._try_record(page, s, lo, tl, wanted)
                    if c is not None:
                        # a weak signature (few typed columns) is only believed where a freed cell
                        # is known to start, or when the cell header in front of it matches
                        anchored = c.cell is not None or any((s - d) in known for d in (4, 5, 6))
                        if (c.ti.name, len(c.types)) not in strong and not anchored:
                            c = None
                        elif len(c.types) < len(c.ti.columns) and c.cell is None:
                            # a shorter record whose cell header is gone: the byte taken for the
                            # header length may be a remnant, so its end must be confirmed
                            pending.append(c)
                            c = None
                        else:
                            last = s
                if c is None and headless_any and s - 1 != last and s - 4 >= lo and s + 1 < U \
                        and h_any0[b] and (b >= 128 or h_any1[page[s + 1]]):
                    for c2 in self._headless_all(page, s, headless_any, wanted):
                        if len(c2.ti.widths()) == 1:
                            c = c2               # only one column count possible: nothing to confirm
                        else:
                            pending.append(c2)
                if c is not None:
                    found.append(c)
                    known.add(c.end)
            if headless_anchored:
                starts = sorted(c.cell if c.cell is not None else c.start for c in found)
                for a in sorted(known):
                    k = bisect.bisect_left(starts, a)
                    if a < lo or a + 4 >= hi or (k < len(starts) and starts[k] <= a + 12):
                        continue
                    c = self._try_headless(page, a + 4, headless_anchored, wanted)
                    if c is not None:
                        found.append(c)
            if pending:
                # A pending reading is accepted when its cell ends at a boundary: the end of the free
                # region, the start of an accepted record, or where the (stale) freeblock header that
                # overwrote its first bytes says the freed cell ended.  Resolved from the back, so a
                # confirmed record confirms the one in front of it.
                def starts_of(c):
                    return (c.cell,) if c.cell is not None else (c.start - 4, c.start - 5, c.start - 6)

                bounds = {hi}
                for c in found:
                    bounds.update(starts_of(c))
                pending = [c for c in pending if not c.dead]
                taken: List[Tuple[int, int]] = []
                # exact fits first; then fits that leave a fragment of 1-3 bytes (SQLite does that when
                # a freed slot is re-used by a slightly smaller cell)
                for slack in (0, 0, 0, 3):
                    rest = []
                    for c in sorted(pending, key=lambda c: -c.start):
                        a = c.cell if c.cell is not None else c.start - 4
                        if any(x <= a < y or x < c.end <= y for x, y in taken):
                            continue             # competes with an accepted reading of the same bytes
                        size = struct.unpack(">H", page[a + 2:a + 4])[0] if a >= lo else 0
                        if any(0 <= x - c.end <= slack for x in bounds) or (size >= 4 and a + size == c.end):
                            found.append(c)
                            taken.append((a, c.end))
                            bounds.update(starts_of(c))
                        else:
                            rest.append(c)
                    pending = rest
            found.sort(key=lambda c: c.start)
            # A record that runs into a newer record, or out of the free region, lost its tail.  For
            # each record the first later one whose cell starts before this record ends is the
            # "newer record": answered in O(log n) from a stack of running minima instead of by
            # scanning every later candidate (quadratic on a page full of candidates).
            keys = [d.cell if d.cell is not None else d.start - 4 for d in found]
            stack: List[int] = []                # indexes; keys strictly increase along it, nearest last
            stack_keys: List[int] = []
            nearest: List[Optional[int]] = [None] * len(found)
            for idx in range(len(found) - 1, -1, -1):
                c = found[idx]
                # candidates are found[idx+1:]; the stack holds the nearest-first running minima of those
                k = bisect.bisect_left(stack_keys, c.end)       # stack_keys[:k] < c.end
                if k:
                    nearest[idx] = stack[k - 1]
                while stack_keys and stack_keys[-1] >= keys[idx]:
                    stack_keys.pop()
                    stack.pop()
                stack.append(idx)
                stack_keys.append(keys[idx])
            for idx, c in enumerate(found):
                if c.end > hi:
                    c.partial, c.cut = True, hi
                j = nearest[idx]
                if j is not None:
                    d = found[j]
                    d0 = keys[j]
                    if d.cell is None:
                        d0 = d.start - 12        # its cell header may be longer: cut before any of it
                    c.partial, c.cut = True, min(c.cut or d0, d0)
            out.extend(c for c in found if not c.dead)
        return out

    def freeblock_records(self, page: bytes, pgno: int, ncols: int) -> Iterator[Tuple[int, List]]:
        """Records with ``ncols`` columns found in the unallocated space of a table-leaf page.

        Kept for callers that have no schema: without column types only records whose cell header
        survived, or that start right behind a known freed-cell start, are returned.
        """
        ti = TableInfo("?", 0, ["c%d" % i for i in range(ncols)], None, False, [("B", False)] * ncols)
        for c in self._scan_free(page, pgno, [ti]):
            if c.partial or c.ovfl:
                continue
            rec = _decode_values(c.types, page, c.body, self.hdr.encoding)
            if rec is not None:
                yield c.start, rec

    # -- the main entry point ------------------------------------------------------
    def _owners(self, image: str) -> Dict[int, str]:
        """page -> table for every rowid table of the schema, in one page image."""
        out: Dict[int, str] = {}
        for name, ti in self.tables.items():
            if ti.without_rowid:
                continue
            for p in self.table_pages(ti.root, image):
                out.setdefault(p, name)
        return out

    def carve(self, con: sqlite3.Connection, tables: Optional[Sequence[str]] = None,
              include_freeblocks: bool = True, include_indexes: bool = True,
              thorough: Optional[bool] = None, skip_foreign_images: bool = False) -> List[CarvedRow]:
        """Rows of ``tables`` (default: all) that are no longer live, or live in another version.

        ``include_freeblocks``: search unallocated space.  ``include_indexes``: also read the index
        b-trees of the tables (key-only rows / corroboration, see the origin table above).
        ``thorough``: also search the unallocated space of superseded page images (older WAL frames,
        main-file pages the WAL replaced, journal images), of freelist pages and of index pages.  That
        is where most of the extra recall measured by tools/carver_benchmark.py comes from, and most of
        the run time.  Default: on when ``tables`` names the tables of interest, off for a sweep over
        every table of a database (then free space is searched only in the current image of each
        table page, and intact cells everywhere).

        ``skip_foreign_images``: for a store of downloaded content of which only a few tables are asked for.
        Do not search the free space of an old page image (a superseded WAL frame, a journal image, a released
        page) whose intact rows all belong to tables that were left out: it is a page of one of those tables as
        it once was.  Do not search a released page that is not laid out as a table page either: it held the
        inside of a large value.  A content store keeps such pages by the ten thousand, and searching each from
        end to end for remnants of the few tables asked for is nearly all of the work.  What is given up is a
        remnant of a wanted row lying in a page that the content has used since.  The current page of a table
        left out is never searched either way; with every table asked for, the first rule changes nothing.

        The cells of a page that is part of a table (or index) as SQLite reads it now are the live rows
        and are not read at all.
        """
        if thorough is None:
            thorough = tables is not None
        if not self.tables:
            self.load_schema(con)
        wanted = [t for t in (tables or self.tables.keys()) if t in self.tables
                  and not self.tables[t].without_rowid and not t.startswith("sqlite_")]
        wanted_set = set(wanted)
        wanted_ti = [self.tables[t] for t in wanted]
        all_ti = [ti for ti in self.tables.values() if not ti.without_rowid]
        self._build_latest()
        # Page ownership is established for EVERY table (not only the wanted ones) so that a page of
        # another table is never attributed by column count.
        own_latest = self._owners("latest")
        own_main = self._owners("main")
        lt, ll, lorder = self._freelist("latest")
        mt, ml, morder = self._freelist("main")
        free_latest = (set(lt), set(ll))
        free_main = (set(mt), set(ml))
        nothing_free = (frozenset(), frozenset())
        enc = self.hdr.encoding
        all_ix = list(self.indexes.values()) if include_indexes else []
        wanted_ix = [ix for ix in all_ix if ix.table in wanted_set]
        ixown_latest: Dict[int, str] = {}
        ixown_main: Dict[int, str] = {}
        if wanted_ix:
            for ix in all_ix:
                for p in self.table_pages(ix.root, "latest"):
                    ixown_latest.setdefault(p, ix.name)
                for p in self.table_pages(ix.root, "main"):
                    ixown_main.setdefault(p, ix.name)
        entries: List[tuple] = []                # (index, values incl. rowid, origin, location)

        ix_cache: Dict[tuple, Optional[IndexInfo]] = {}

        def index_raw(pgno: int, types: List[int], certain: Optional[str]) -> Optional[IndexInfo]:
            """Index an entry on this page image belongs to, of any table (None = ambiguous)."""
            if certain is not None:
                return self.indexes[certain]
            hints = (ixown_latest.get(pgno), ixown_main.get(pgno))
            ck = (tuple(types), hints)
            if ck not in ix_cache:
                m = [ix for ix in all_ix if _index_fits(ix, types)]
                ix = next((y for y in m if y.name in hints), None)
                if ix is None and len(m) == 1:
                    ix = m[0]
                ix_cache[ck] = ix
            return ix_cache[ck]

        def index_of(pgno: int, types: List[int], certain: Optional[str]) -> Optional[IndexInfo]:
            """Index an entry on this page image belongs to (None = not ours / ambiguous)."""
            ix = index_raw(pgno, types, certain)
            return ix if ix is not None and ix.table in wanted_set else None

        image_tables: Dict[tuple, set] = {}      # page image -> tables whose rows (or index entries) are intact in it

        ix_cells_done = set()

        def do_index(page, pgno, prefix, free_fmt, certain, get, released, live=False):
            """Intact entries and free space of one index page image (``live``: the page is part of
            the index as SQLite reads it now, its entries belong to live rows)."""
            if not wanted_ix:
                return
            if certain is not None:
                ixs = [self.indexes[certain]]
            else:
                hints = [x for x in dict.fromkeys((ixown_latest.get(pgno), ixown_main.get(pgno))) if x is not None]
                ixs = [self.indexes[x] for x in hints] if hints else all_ix
            if skip_foreign_images and not any(ix.table in wanted_set for ix in ixs):
                return                           # a page of an index of a table that was left out
            whose = index_cells(page, pgno, prefix, certain, get, released) if not live else None
            if not include_freeblocks or not thorough:
                return
            if not any(ix.table in wanted_set for ix in ixs):
                return
            if skip_foreign_images and whose and not (whose & wanted_set):
                return                           # every intact entry of this image is of a table that was left out
            for off, ix, vals, rebuilt in self._scan_index_free(page, pgno, ixs, con):
                if ix.table not in wanted_set:
                    continue
                origin = "index-freeblock" + (ORIGIN_SUFFIX_PARTIAL if rebuilt else "")
                entries.append((ix, vals, origin, f"index {ix.name} " + free_fmt % off))

        def index_cells(page, pgno, prefix, certain, get, released):
            """-> the tables whose index entries are intact in this image (the wanted and the others)."""
            ik = (pgno, hash(page), "index", certain, released is None)
            if ik in images_done:
                return image_tables.get(ik, set())
            images_done.add(ik)
            whose = image_tables[ik] = set()
            ctx = (certain, ixown_latest.get(pgno), ixown_main.get(pgno))
            for cp, plen, i, local, ovfl, _end in self._iter_index_cells(page, pgno):
                local_bytes = page[i:i + local]
                if not ovfl and (ctx, local_bytes) in ix_cells_done:
                    continue                     # same entry already read from another image of the page
                payload, trust = self._complete(local_bytes, ovfl, plen - local, get, released)
                if payload is None or trust == "damaged":
                    continue
                h = _record_header(payload)
                if h is None:
                    continue
                any_ix = index_raw(pgno, h[1], certain)
                if any_ix is not None:
                    whose.add(any_ix.table)
                ix = any_ix if any_ix is not None and any_ix.table in wanted_set else None
                if ix is None:
                    continue
                vals = _decode_values(h[1], payload, h[0], enc)
                if vals is None or not isinstance(vals[-1], int):
                    continue
                origin = "index" + (ORIGIN_SUFFIX_UNVERIFIED if trust == "unverified" else "")
                entries.append((ix, vals, origin, f"index {ix.name} {prefix} cell@{cp:#x}"))
                if not ovfl:
                    ix_cells_done.add((ctx, local_bytes))
            return whose

        def is_index_page(page, pgno) -> bool:
            h = 100 if pgno == 1 else 0
            return len(page) > h and page[h] in (2, 10)

        # the tables a record of n values can be a row of: exactly n columns, or more columns of which the
        # last may have been added after the row was written (looked up once per record, so built once)
        exact_n: Dict[int, List[TableInfo]] = {}
        short_n: Dict[int, List[TableInfo]] = {}
        for ti in all_ti:
            exact_n.setdefault(len(ti.columns), []).append(ti)
            for w in ti.widths():
                if w < len(ti.columns):
                    short_n.setdefault(w, []).append(ti)

        def owner_of(pgno: int, types: List[int], certain: Optional[str]) -> Optional[str]:
            """Table a record on this page image belongs to (None = not ours / ambiguous)."""
            t = owner_raw(pgno, types, certain)
            return t if t in wanted_set else None

        def owner_raw(pgno: int, types: List[int], certain: Optional[str]) -> Optional[str]:
            """Table a record on this page image belongs to, wanted or not (None = ambiguous)."""
            if certain is not None:
                return certain
            # Ownership at the time this image was written is not known (the page may have belonged
            # to another table).  A table that owns the page in another image is preferred when the
            # record fits it exactly; otherwise the record must fit exactly ONE table of the schema.
            # A record may also be shorter than the table is today (written before ALTER TABLE ADD
            # COLUMN): then it must fit the leading columns and store at least the columns that
            # cannot have been added later.
            n = len(types)
            m = [ti.name for ti in exact_n.get(n, ()) if _fits(ti, types)]
            short = [ti.name for ti in short_n.get(n, ()) if _fits(ti, types, exact=False)]
            hints = [x for x in (own_latest.get(pgno), own_main.get(pgno)) if x is not None]
            t = next((x for x in hints if x in m), None) or next((x for x in hints if x in short), None)
            if t is None and len(m) + len(short) == 1:
                t = (m + short)[0]
            if t is None and not m and not short:
                # the hinted table with values of an unusual storage class (same column count)
                t = next((x for x in hints if len(self.tables[x].columns) == n), None)
            return t

        out: List[CarvedRow] = []
        seen: Dict[tuple, int] = {}

        def emit(t, rowid, rec, origin, loc, suspect=()):
            try:
                key = (t, rowid, tuple(rec))
                hash(key)
            except TypeError:
                key = (t, rowid, repr(rec))
            conf = self.confidence(origin)
            row = CarvedRow(t, rowid, rec, origin, loc, confidence=conf, suspect_columns=list(suspect))
            at = seen.get(key)
            if at is None:
                seen[key] = len(out)
                out.append(row)
            elif _CONF_RANK[conf] < _CONF_RANK[out[at].confidence]:
                out[at] = row                    # same record found again through a stronger route

        def cols_from(types, limit):
            """Indexes of the columns whose bytes are not entirely before ``limit`` (body offset)."""
            pos = 0
            for k, t in enumerate(types):
                pos += _serial_len(t)
                if pos > limit:
                    return list(range(k, len(types)))
            return []

        images_done = set()
        cells_done = set()

        def do_cells(page, pgno, base, prefix, certain, get, released):
            """-> the tables whose rows are intact in this image (the wanted and the others)."""
            ik = (pgno, hash(page), released is None)
            if ik in images_done:                # byte-identical image of this page already read
                return image_tables.get(ik, set())
            images_done.add(ik)
            whose = image_tables[ik] = set()
            foreign = 0
            ctx = (certain, own_latest.get(pgno), own_main.get(pgno), base)
            ovfl_seen = set()
            for cp, plen, rowid, i, local, ovfl, _end in self._iter_cells(page, pgno):
                local_bytes = page[i:i + local]
                if not ovfl and (ctx, rowid, local_bytes) in cells_done:
                    continue                     # same cell already read from another image of the page
                if ovfl:
                    ok = (rowid, plen, ovfl, local_bytes)
                    if ok in ovfl_seen:
                        continue                 # identical cell in this image: same chain, same record
                    ovfl_seen.add(ok)
                h = _record_header(local_bytes)
                if h is None and not ovfl:
                    continue
                if h is not None:
                    # whose row it is can be told from the header alone: a row of a table that was not asked for
                    # is not completed or decoded
                    t = owner_raw(pgno, h[1], certain)
                    if t and t not in wanted_set:
                        whose.add(t)
                        foreign += 1
                        if skip_foreign_images and foreign >= 3 and not (whose & wanted_set):
                            break                # a page of a table left out, as it once was: so are its other rows
                        continue
                payload, trust = self._complete(local_bytes, ovfl, plen - local, get, released)
                if payload is None:
                    continue
                if h is None:                    # the record header continues on the overflow chain
                    h = _record_header(payload)
                    if h is None:
                        continue
                origin, suspect = base, ()
                if trust == "damaged":
                    # the overflow pages have been re-used: keep only what is stored in this page
                    origin += ORIGIN_SUFFIX_PARTIAL
                    if h[0] > len(local_bytes):
                        continue
                    rec = _decode_prefix(h[1], local_bytes, h[0], len(local_bytes), enc)
                    suspect = cols_from(h[1], len(local_bytes) - h[0])
                else:
                    if trust == "unverified":
                        origin += ORIGIN_SUFFIX_UNVERIFIED
                        suspect = cols_from(h[1], len(local_bytes) - h[0])
                    rec = _decode_values(h[1], payload, h[0], enc)
                if rec is None:
                    continue
                t = owner_raw(pgno, h[1], certain)
                if t:
                    whose.add(t)
                if not t or t not in wanted_set:
                    continue
                emit(t, rowid, rec, origin, f"{prefix} cell@{cp:#x}", suspect)
                if not ovfl:
                    cells_done.add((ctx, rowid, local_bytes))
            return whose

        def do_free(page, pgno, fmt, tabs, get, released, rivals=()):
            if not include_freeblocks or not tabs:
                return
            if skip_foreign_images and rivals and page[100 if pgno == 1 else 0] != 13:
                # Nobody's table page now, and not laid out as one: it held the inside of a large value (an
                # overflow page) or was cleared.  In a store of downloaded content these are the content's own
                # pages by the thousand, with no row in them.
                return
            for c in self._scan_free(page, pgno, tabs, rivals, memo=released is nothing_free):
                n_local = c.local - c.hlen       # body bytes stored in this page
                body = page[c.body: c.body + n_local]
                trust = "ok"
                if c.ovfl and not c.partial:
                    body, trust = self._complete(body, c.ovfl, c.plen - c.local, get, released)
                    if body is None:
                        continue
                limit = len(body)                # body bytes that are certainly this record's own
                if c.partial:
                    limit = max(0, min(c.cut - c.body, n_local))
                elif trust == "damaged":
                    limit = n_local
                else:
                    # A text value with NUL bytes: the record was partly wiped (secure_delete zeroes
                    # a freed cell; an older copy underneath keeps its head).  Cut where the zeros start.
                    pos = 0
                    for t in c.types:
                        ln = _serial_len(t)
                        if t >= 13 and t % 2 and 0 in body[pos:pos + ln]:
                            limit = pos + body[pos:pos + ln].index(0)
                            while limit > 0 and body[limit - 1] == 0:
                                limit -= 1
                            break
                        pos += ln
                if limit < len(body):
                    origin = "freeblock" + ORIGIN_SUFFIX_PARTIAL
                    rec = _decode_prefix(c.types, body, 0, limit, enc)
                    suspect = cols_from(c.types, limit)
                else:
                    origin = "freeblock"
                    rec = _decode_values(c.types, body, 0, enc)
                    suspect = cols_from(c.types, n_local) if c.ovfl else []
                if rec is None:
                    continue
                # text that is not valid in the database encoding: possible in a live row, but in
                # released storage it is more often the sign of an overwritten tail
                bad = [k for k, (t, v) in enumerate(zip(c.types, rec))
                       if t >= 13 and t % 2 and isinstance(v, bytes) and k not in binary_text(c.ti.name)]
                if bad:
                    origin = "freeblock" + ORIGIN_SUFFIX_PARTIAL
                    suspect = sorted(set(suspect) | set(bad))
                emit(c.ti.name, c.rowid, rec, origin, fmt % (c.cell if c.cell is not None else c.start), suspect)

        def binary_text(table: str) -> set:
            """Columns of a table in which LIVE rows hold text that is not valid in the encoding
            (some applications store binary data with a text type): not held against a carved row."""
            if table not in bin_cols:
                cols = set()
                for vals in self._live(con, table)[3]:
                    for k, v in enumerate(vals):
                        if isinstance(v, bytes) and self.tables[table].specs[k][0] == "T":
                            cols.add(k)
                bin_cols[table] = cols
            return bin_cols[table]

        bin_cols: Dict[str, set] = {}

        def scan_tables(pgno: int, certain: Optional[str], whose=None) -> Tuple[List[TableInfo], Sequence[TableInfo]]:
            """(tables to search for in the free space of a page image, rival tables).  ``whose``: the tables
            whose rows are intact in the image."""
            if certain is not None:
                return ([self.tables[certain]] if certain in wanted_set else []), ()
            hints = [x for x in (own_latest.get(pgno), own_main.get(pgno)) if x is not None]
            if hints:
                return [self.tables[x] for x in dict.fromkeys(hints) if x in wanted_set], ()
            if skip_foreign_images and whose and not (whose & wanted_set):
                return [], ()                    # a page of a table that was left out, as it once was
            return wanted_ti, all_ti

        def latest_get(p):
            return self.latest_page(p), False

        def main_get(p):
            return self.main_page(p), True

        # 1) WAL frames (all generations).  The cells of a frame are completed from the frame's own
        #    snapshot.  The newest committed frame of a page is that page as SQLite sees it now.
        for pos, f in enumerate(self.frames):
            is_latest = self._latest_pos.get(f.pgno) == pos
            certain = own_latest.get(f.pgno) if is_latest else None
            get = self._frame_snapshot(pos)
            prefix = f"WAL frame {f.index} (page {f.pgno}, {f.generation} generation)"
            if is_index_page(f.data, f.pgno):
                if is_latest:
                    io = ixown_latest.get(f.pgno)
                    do_index(f.data, f.pgno, prefix, f"page {f.pgno} free space @%#x", io, get, None,
                             live=io is not None)
                else:
                    do_index(f.data, f.pgno, prefix, prefix + " cell@%#x", None, get, None)
                continue
            whose = None
            if certain is None:                  # (the current image of a table page holds the live rows)
                whose = do_cells(f.data, f.pgno, "wal-frame", prefix, certain, get, None)
            if is_latest:
                if certain is not None or thorough:
                    tabs, rivals = scan_tables(f.pgno, certain, whose)
                    do_free(f.data, f.pgno, f"page {f.pgno} free space @%#x", tabs, latest_get, free_latest, rivals)
            elif thorough:
                tabs, rivals = scan_tables(f.pgno, None, whose)
                do_free(f.data, f.pgno, prefix + " cell@%#x", tabs, get, nothing_free, rivals)

        # 1b) rollback-journal page images: the pages as they were before a transaction changed them
        jmaps: Dict[int, Dict[int, bytes]] = {}
        for j in self.journal:
            jmaps.setdefault(j.group, {}).setdefault(j.pgno, j.data)
        for j in self.journal:
            jm = jmaps[j.group]

            def jget(pg, _jm=jm, _last=(j.group == 0)):
                # the journal of the last transaction + untouched main-file pages = the database
                # before that transaction; for older remnants the main file may have moved on
                if pg in _jm:
                    return _jm[pg], True
                return self.main_page(pg), _last

            prefix = f"journal record {j.index} (page {j.pgno})"
            if is_index_page(j.data, j.pgno):
                do_index(j.data, j.pgno, prefix, prefix + " cell@%#x", None, jget, None)
                continue
            whose = do_cells(j.data, j.pgno, "journal", prefix, None, jget, None)
            if thorough:
                tabs, rivals = scan_tables(j.pgno, None, whose)
                do_free(j.data, j.pgno, prefix + " cell@%#x", tabs, jget, nothing_free, rivals)

        # 2) main-file image of every page that is (or, through the WAL, has become) a table page
        done_main = set()
        for p in sorted(set(own_main) | set(own_latest)):
            page = self.main_page(p)
            if not page:
                continue
            done_main.add(p)
            current = p not in self._latest_pos          # no newer copy in the WAL
            whose = None
            if p in own_main:
                certain = own_main[p]
                if not (current and own_latest.get(p) == certain):   # else: the live rows
                    do_cells(page, p, "main-file", f"main file page {p}", certain, main_get, None)
            else:
                # the WAL turned this page into a table page: its main-file bytes are an older page
                # that had been released
                certain = None
                on_free = p in free_main[0] or p in free_main[1]
                whose = do_cells(page, p, "freelist" if on_free else "main-file", f"main file page {p}", None,
                                 main_get, free_main)
            if current and certain is not None or thorough:
                fmt = f"page {p} free space @%#x" if current else f"main file page {p} free space @%#x"
                tabs, rivals = scan_tables(p, certain, whose)
                do_free(page, p, fmt, tabs, main_get, free_main, rivals)

        # 2b) main-file image of every page that is (or has become) an index page
        for p in sorted(set(ixown_main) | set(ixown_latest)):
            page = self.main_page(p)
            if not page or p in done_main or not is_index_page(page, p):
                continue
            done_main.add(p)
            fmt = f"main file page {p} free space @%#x" if p in self._latest_pos else f"page {p} free space @%#x"
            io = ixown_main.get(p)
            do_index(page, p, f"main file page {p}", fmt, io, main_get, None if p in ixown_main else free_main,
                     live=io is not None and p not in self._latest_pos and ixown_latest.get(p) == io)

        # 3) freelist pages (whole pages released by deletes); their WAL versions were handled in 1)
        for p in lorder:
            if p in self._latest_pos or p in done_main:
                continue
            page = self.main_page(p)
            if not page:
                continue
            done_main.add(p)
            if is_index_page(page, p):
                do_index(page, p, f"freelist page {p}", f"freelist page {p} free space @%#x", None,
                         latest_get, free_latest)
                continue
            whose = do_cells(page, p, "freelist", f"freelist page {p}", None, latest_get, free_latest)
            if thorough:
                tabs, rivals = scan_tables(p, None, whose)
                do_free(page, p, f"freelist page {p} free space @%#x", tabs, latest_get, free_latest, rivals)
        for p in morder:                         # free in the main-file image, changed since in the WAL
            if p in done_main:
                continue
            page = self.main_page(p)
            if not page:
                continue
            done_main.add(p)
            if is_index_page(page, p):
                do_index(page, p, f"main file page {p}", f"main file page {p} free space @%#x", None,
                         main_get, free_main)
                continue
            whose = do_cells(page, p, "freelist", f"main file page {p}", None, main_get, free_main)
            if thorough:
                tabs, rivals = scan_tables(p, None, whose)
                do_free(page, p, f"main file page {p} free space @%#x", tabs, main_get, free_main, rivals)

        self._classify(con, out)
        if entries:
            out.extend(self._index_rows(con, entries, out))
        # A damaged record is worth reporting only as the trace of a row that no longer exists; a
        # damaged copy of a row that is still live would look like an "earlier version" that never was.
        return [r for r in out if r.status != "live" and not (r.confidence == "low" and r.status != "deleted")]

    def _live(self, con: sqlite3.Connection, table: str) -> tuple:
        """Live rows of a table (database + WAL applied), indexed for classification:
        (identity is the declared key?, key column indexes, identity -> values, set of value tuples,
        set of value tuples without the rowid alias, rowid -> values)."""
        if table not in self._live_cache:
            ti = self.tables[table]
            pk_idx = []
            try:
                info = list(con.execute(f'pragma table_info({_qi(table)})'))
                pk_idx = [i for _, i in sorted((row[5], idx) for idx, row in enumerate(info) if row[5])]
            except sqlite3.Error:
                pass
            use_pk = bool(pk_idx) and not (len(pk_idx) == 1 and ti.rowid_alias is not None)
            live_by_id, live_vals, live_noalias, by_rowid = {}, set(), set(), {}
            alias = ti.rowid_alias
            try:
                cols = ",".join(_qi(c) for c in ti.columns)
                for row in con.execute(f'select rowid, {cols} from {_qi(table)}'):
                    vals = tuple(_norm(v) for v in row[1:])
                    ident = tuple(vals[i] for i in pk_idx) if use_pk else row[0]
                    live_by_id[ident] = vals
                    live_vals.add(vals)
                    by_rowid[row[0]] = vals
                    if alias is not None:
                        live_noalias.add(vals[:alias] + vals[alias + 1:])
            except sqlite3.Error:
                # What is live is unknown: no carved row of this table may be called deleted / superseded
                self._live_failed.add(table)
            self._live_cache[table] = (use_pk, pk_idx, live_by_id, live_vals, live_noalias, by_rowid)
        return self._live_cache[table]

    def _index_rows(self, con: sqlite3.Connection, entries: List[tuple], rows: List[CarvedRow]) -> List[CarvedRow]:
        """Turn index entries into key-only rows, or into corroboration of table rows.

        An entry whose rowid is live with the same key values is the live entry and is dropped.
        Identity follows the table: the declared key when the index holds all of its columns,
        otherwise the rowid.  When a table record with the same identity was carved, the entry is
        not returned on its own; its location is appended to that record's ``corroboration``.
        """
        by_ident: Dict[tuple, List[CarvedRow]] = {}
        by_rowid: Dict[tuple, List[CarvedRow]] = {}
        for r in rows:
            if r.status == "live":
                continue
            use_pk, pk_idx = self._live(con, r.table)[:2]
            ident = tuple(r.values[i] for i in pk_idx) if use_pk else r.rowid
            if ident is not None:
                by_ident.setdefault((r.table, ident), []).append(r)
            if r.rowid is not None:
                by_rowid.setdefault((r.table, r.rowid), []).append(r)
        out: List[CarvedRow] = []
        kept: Dict[tuple, CarvedRow] = {}
        live_of: Dict[str, tuple] = {}
        for ix, vals, origin, loc in entries:
            ti = self.tables[ix.table]
            if ix.table not in live_of:
                live_of[ix.table] = self._live(con, ix.table)
            use_pk, pk_idx, live_by_id, _lv, _ln, by_rowid = live_of[ix.table]
            unclassifiable = ix.table in self._live_failed
            rowid, keyvals = vals[-1], [_norm(v) for v in vals[:-1]]
            live = by_rowid.get(rowid)
            if live is not None and all(live[c] == v for c, v in zip(ix.cols, keyvals)):
                continue                         # the entry of a live row
            values: List = [None] * len(ti.columns)
            for c, v in zip(ix.cols, keyvals):
                values[c] = v
            if ti.rowid_alias is not None:
                values[ti.rowid_alias] = rowid
            if use_pk and set(pk_idx) <= set(ix.cols):
                ident = tuple(values[i] for i in pk_idx)
                if any(x is None for x in ident):
                    status = "unknown"
                else:
                    status = "superseded" if ident in live_by_id else "deleted"
            elif use_pk:
                ident, status = None, ("superseded" if live is not None else "deleted")
            else:
                ident, status = rowid, ("superseded" if live is not None else "deleted")
            if unclassifiable:
                status = "unknown"               # live rows of this table could not be read
            same = by_ident.get((ix.table, ident)) if ident is not None else None
            if not same and ident is None:       # secondary index of a keyed table: match by rowid
                same = by_rowid.get((ix.table, rowid))
            if same:
                for r in same:
                    if len(r.corroboration) < 8 and loc not in r.corroboration:
                        r.corroboration.append(loc)
                continue
            key = (ix.table, ix.name, rowid, tuple(keyvals))
            conf = self.confidence(origin)
            if key in kept:
                if _CONF_RANK[conf] < _CONF_RANK[kept[key].confidence]:
                    kept[key].corroboration.append(kept[key].location)
                    kept[key].origin, kept[key].location, kept[key].confidence = origin, loc, conf
                else:
                    kept[key].corroboration.append(loc)
                continue
            row = CarvedRow(ix.table, rowid, values, origin, loc, status, conf)
            row.suspect_columns = [c for c in range(len(ti.columns)) if c not in ix.cols and c != ti.rowid_alias]
            kept[key] = row
            out.append(row)
        return out

    def _classify(self, con: sqlite3.Connection, rows: List[CarvedRow]):
        """Compare carved rows with the live table.

        Identity is the declared PRIMARY KEY when the table has a composite or
        non-integer key (Snapchat often rewrites rows, which changes rowids),
        otherwise the rowid.  deleted = identity absent from the live table;
        superseded = identity present with different values (older version);
        unknown = the identity itself was not recovered (rowid overwritten by a
        freeblock header, or NULL key columns), so the row may be either.
        """
        for r in rows:
            ti = self.tables[r.table]
            use_pk, pk_idx, live_by_id, live_vals, live_noalias, _by_rowid = self._live(con, r.table)
            if r.table in self._live_failed:
                r.status = "unknown"             # the live table could not be read: cannot classify
                continue
            alias = ti.rowid_alias
            vals = list(r.values)
            if alias is not None and alias < len(vals) and vals[alias] is None:
                vals[alias] = r.rowid
            # values a shorter record does not store read as the column defaults, as SQLite does
            vals = tuple(_norm(v) for v in vals) + tuple(ti.defaults[len(vals):len(ti.columns)]) \
                + (None,) * (len(ti.columns) - max(len(vals), len(ti.defaults)))
            r.values = list(vals)
            if vals in live_vals:
                r.status = "live"
                continue
            if not use_pk and r.rowid is None:
                # The rowid was overwritten.  A copy of a live row is still recognised by its other
                # columns; anything else is a deleted row OR an earlier version - not decidable.
                if alias is not None and alias < len(vals) and (vals[:alias] + vals[alias + 1:]) in live_noalias:
                    r.status = "live"
                else:
                    r.status = "unknown"
                continue
            ident = tuple(vals[i] for i in pk_idx) if use_pk else r.rowid
            if use_pk and any(x is None for x in ident):
                r.status = "unknown"
            elif ident in live_by_id:
                r.status = "superseded"
            else:
                r.status = "deleted"

    @staticmethod
    def confidence(origin: str) -> str:
        """high: intact b-tree cell read from one consistent image; medium: complete record from
        released storage, or an overflow chain that cannot be tied to the same point in time;
        low: part of the record is known to be unreliable (see the origin table above)."""
        o = origin or ""
        if o.endswith(ORIGIN_SUFFIX_PARTIAL):
            return "low"
        if o == "freeblock" or o.startswith("index") or o.endswith(ORIGIN_SUFFIX_UNVERIFIED):
            return "medium"
        return "high"


def _norm(v):
    if isinstance(v, memoryview):
        return bytes(v)
    if isinstance(v, str):
        return v
    return v
