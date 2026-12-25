"""Look for every recovered message in the raw bytes, at the page and offset the case states for it.

Usage:  python -I tools/verify_carving.py <case.snapinsight.db> <evidence folder>

The evidence's databases/arroyo.db and arroyo.db-wal are read as plain files, never opened as databases, and no SnapInsight
code is used.  The place names the page image:
  "WAL frame K (page N, ...)"              frame K of the write-ahead log
  "page N ..."                             page N as SQLite reads it now (its newest copy in the log, if there is one)
  "freelist page N", "main file page N"    page N of the database file
and "@0x..." the offset in it at which the record begins; its message block follows within a few dozen bytes.  A record whose
beginning was overwritten is looked for by its remaining parts.  Prints one line per origin and result, and exits 1 if any
record is not where the case says."""
import collections
import os
import re
import sqlite3
import sys

HEAD = 256              # a record's own header and its keys, before the message block


def read(path):
    if not os.path.exists(path):
        return b""
    with open(path, "rb") as fh:
        return fh.read()


class Pages:
    def __init__(self, folder):
        self.db, self.wal = (read(os.path.join(folder, "databases", "arroyo.db" + ext)) for ext in ("", "-wal"))
        self.size = int.from_bytes(self.db[16:18], "big")
        self.size = 65536 if self.size == 1 else self.size
        self.newest = {}
        for k in range(1, (len(self.wal) - 32) // (24 + self.size) + 1):
            head, image = self.frame(k)
            if head[8:16] == self.wal[16:24]:                                    # written in the log's current generation
                self.newest[int.from_bytes(head[:4], "big")] = image

    def frame(self, k):
        at = 32 + (k - 1) * (24 + self.size)
        return self.wal[at:at + 24], self.wal[at + 24:at + 24 + self.size]

    def image(self, place):
        m = re.match(r"WAL frame (\d+) \(page (\d+)", place)
        if m:
            for k in (int(m[1]), int(m[1]) + 1):                                 # frames are counted from 1, or from 0
                head, image = self.frame(k) if k else (b"", b"")
                if int.from_bytes(head[:4], "big") == int(m[2]):
                    return image
            return None
        m = re.search(r"(main file page|freelist page|page) (\d+)", place)
        if not m:
            return None
        n = int(m[2])
        return self.newest[n] if m[1] == "page" and n in self.newest else self.db[(n - 1) * self.size:n * self.size]


def look(pages, place, block):
    image, at = pages.image(place), re.search(r"@0x([0-9a-f]+)", place)
    if not image or not at or not block:
        return "NOT CHECKED: no such place"
    start, width = int(at[1], 16), min(32, len(block))
    if 0 <= image.find(block[:width], start) - start <= HEAD:
        return "found at the stated page and offset"
    if any(block[i:i + width] in image for i in range(0, max(1, len(block) - width + 1), 8)):
        return "part of it found in the stated page"
    return "NOT FOUND"


def main(case, evidence):
    pages, results, wrong = Pages(evidence), collections.Counter(), []
    con = sqlite3.connect(f"file:{case}?mode=ro", uri=True)
    for mid, origin, source, block in con.execute("select id, origin, source, raw from messages where recovery_status<>'live'"):
        place = source.split(":", 1)[-1]
        result = look(pages, place, block)
        if result.startswith("part") and "partial" not in origin:
            result = "NOT FOUND at the stated offset"                            # the case calls this record complete
        results[(origin, result)] += 1
        if result.startswith("NOT"):
            wrong.append((mid, place))
    con.close()
    print(f"{sum(results.values()):,} recovered messages, page size {pages.size}")
    for (origin, result), n in sorted(results.items()):
        print(f"  {origin:<18} {n:>7,}  {result}")
    for mid, place in wrong[:20]:
        print(f"  message {mid}: {place}")
    return 1 if wrong else 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
