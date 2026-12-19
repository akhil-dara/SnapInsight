"""Check every recovered arroyo.db message against the bytes at the location the tool recorded for it.

Usage:  python -I tools/verify_carving.py <case.snapinsight.db> <evidence folder>

Read-only: the evidence's databases/arroyo.db and arroyo.db-wal are read as plain files, never opened as
SQLite databases, so nothing in the evidence changes.  For each recovered message the first 32 bytes of its
stored record are looked for in the page the location names:
  "WAL frame K (page N, ...)"   frame K of the WAL
  "page N ..."                  page N as SQLite reads it now (its newest WAL copy if it has one)
  "freelist page N" / "main file page N"   page N of the main database file
A record whose start is not there is searched for in 32-byte windows (overwritten start), then reported.
Prints one line per (origin, result) and exits 1 if any record is not found."""
import sqlite3, re, sys, collections, json
case, wc = sys.argv[1], sys.argv[2]
db = open(wc + "/databases/arroyo.db", "rb").read()
wal = open(wc + "/databases/arroyo.db-wal", "rb").read()
ps = int.from_bytes(db[16:18], "big"); ps = 65536 if ps == 1 else ps
def page(n): return db[(n - 1) * ps: n * ps]
def frame(n, base):  # base 1: frame numbers counted from 1
    off = 32 + (n - base) * (24 + ps)
    return wal[off + 24: off + 24 + ps], int.from_bytes(wal[off:off + 4], "big")
latest = {}
for k in range(0, (len(wal) - 32) // (24 + ps)):
    off = 32 + k * (24 + ps)
    if wal[off + 8:off + 16] == wal[16:24]:
        latest[int.from_bytes(wal[off:off + 4], "big")] = wal[off + 24: off + 24 + ps]
d = sqlite3.connect(f"file:{case}?mode=ro", uri=True)
res = collections.Counter(); bad = []
for mid, origin, src, raw in d.execute("select id, origin, source, raw from messages where recovery_status<>'live'"):
    loc = src.split(":", 1)[1] if ":" in src else src
    pg = None
    m = re.match(r"WAL frame (\d+) \(page (\d+)", loc)
    if m:
        for base in (1, 0):
            p, pno = frame(int(m.group(1)), base)
            if pno == int(m.group(2)):
                pg = p; break
    else:
        m = re.search(r"(main file page|freelist page|page) (\d+)", loc)
        if m:
            n = int(m.group(2))
            # "page N" is the page as SQLite reads it now: its newest committed WAL copy if it has one
            pg = latest.get(n) if m.group(1) == "page" and n in latest else page(n)
    if pg is None or not raw:
        res[(origin, "location unreadable" if pg is None else "no stored bytes")] += 1; continue
    win = 32 if len(raw) >= 32 else len(raw)
    if raw[:win] in pg:
        res[(origin, "start of record found at stated location")] += 1
    elif any(raw[i:i + win] in pg for i in range(0, max(1, len(raw) - win + 1), 8)):
        res[(origin, "part of record found at stated location")] += 1
    else:
        res[(origin, "NOT found")] += 1; bad.append((mid, loc))
for k, v in sorted(res.items()): print(v, *k, sep=" | ")
print("total", sum(res.values()), "page size", ps)
print("not found examples", bad[:8])
sys.exit(1 if bad else 0)
