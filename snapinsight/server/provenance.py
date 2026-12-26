"""Resolve a ``source`` reference back to the evidence it came from.

Every row SnapInsight produces carries a source string such as::

    databases/main.db:Friend:rowid=412:column=birthday
    databases/arroyo.db:WAL frame 1203 (page 88, stale generation) cell@0x1f4
    databases/arroyo.db:freelist page 231 cell@0x3c0
    databases/arroyo.db:page 97 free space @0xa10
    files/native_content_manager/.../<cache key>

``resolve`` turns that into something an examiner can check by hand: the
evidence file with its intake hashes, the raw row re-read from a private copy
of the database (or the raw bytes at the exact file offset for carved
records), and the query / byte range needed to reproduce it with other tools.

Evidence is only ever opened for reading.  Databases are queried through a
temporary copy; raw bytes are read with ``open(..., 'rb')``.
"""
from __future__ import annotations

import atexit
import json
import os
import pathlib
import re
import shutil
import sqlite3
import struct
import tempfile
import threading
from typing import Dict, List, Optional, Tuple

from .. import sensitive

BIG_DB = 200 * 1024 * 1024
MAX_SRC = 2048
MAX_PARTS = 16
QUERY_BUDGET = 2000       # progress-handler ticks (1000 VM steps each) one raw-row query may use
RX_ROWID = re.compile(r"^(?P<table>[A-Za-z_][\w.]*?):rowid=(?P<rowid>-?\d+)(?::column=(?P<col>\w+))?$")
RX_BARE = re.compile(r"^(?P<table>[A-Za-z_]\w*):(?P<ids>-?\d+(?:,-?\d+)*)$")
RX_WAL = re.compile(r"^WAL frame (?P<frame>\d+) \(page (?P<page>\d+), (?P<gen>\w+) generation\) cell@(?P<off>0x[0-9a-f]+)$")
RX_PAGE = re.compile(r"^(?P<kind>main file page|freelist page|page) (?P<page>\d+) (?:cell|free space )\s?@(?P<off>0x[0-9a-f]+)$")
SIDE = ("-wal", "-shm", "-journal")


def hexdump(data: bytes, base: int, mark: Optional[int] = None) -> List[Dict]:
    """Rows of 16 bytes: absolute offset, hex, printable text."""
    out = []
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        out.append({"off": base + i, "hex": chunk.hex(" "),
                    "txt": "".join(chr(b) if 32 <= b < 127 else "." for b in chunk),
                    "mark": mark is not None and base + i <= mark < base + i + 16})
    return out


RX_FRAME_NO = re.compile(r"WAL frame (\d+)")
RX_PAGE_NO = re.compile(r"(?:^|[\s(])page (\d+)")


def _page_keys(loc: str) -> set:
    """The pages a location names, however it is worded: {("frame", n)} for a frame of the write-ahead log and
    {("page", n)} for the database page it holds or names.  A page counts whichever copy of it is meant, so the
    same bytes cannot be asked for as a cell, as free space of the page or as a page of the free list."""
    keys = set()
    m = RX_FRAME_NO.search(loc or "")
    if m:
        keys.add(("frame", int(m.group(1))))
    m = RX_PAGE_NO.search(loc or "")
    if m:
        keys.add(("page", int(m.group(1))))
    return keys


def _ok_page_size(ps: int) -> bool:
    return 512 <= ps <= 65536 and ps & (ps - 1) == 0


class Resolver:
    def __init__(self, api):
        self.api = api
        self.lock = threading.Lock()
        self._locks: Dict[str, threading.Lock] = {}
        self.copies: Dict[str, Tuple[Optional[str], sqlite3.Connection, str]] = {}
        atexit.register(self.close)

    def close(self):
        for d, con, _ in list(self.copies.values()):
            try:
                con.close()
            except sqlite3.Error:
                pass
            if d:
                shutil.rmtree(d, ignore_errors=True)
        self.copies.clear()

    # ------------------------------------------------------------ parsing
    def split(self, src: str) -> Tuple[Optional[str], str]:
        """-> (evidence relpath, locator).  Longest relpath prefix wins."""
        parts = src.split(":")
        if len(src) > MAX_SRC or len(parts) > MAX_PARTS:      # evidence-controlled text: bound the lookups
            return None, src
        db = self.api.db()
        for n in range(len(parts), 0, -1):
            rel = ":".join(parts[:n])
            if db.execute("select 1 from evidence_files where relpath=?", (rel,)).fetchone():
                return rel, ":".join(parts[n:])
        return None, src

    # ------------------------------------------------------------ db access
    def _con_lock(self, rel: str) -> threading.Lock:
        with self.lock:
            return self._locks.setdefault(rel, threading.Lock())

    def _con(self, rel: str) -> Tuple[sqlite3.Connection, str]:
        """Connection to a private copy of an evidence database (cached)."""
        with self.lock:
            if rel in self.copies:
                return self.copies[rel][1], self.copies[rel][2]
            full = self.api._safe(rel)
            if not full:
                raise FileNotFoundError(rel)
            if os.path.getsize(full) > BIG_DB:
                uri = pathlib.Path(os.path.abspath(full)).as_uri() + "?mode=ro&immutable=1"
                con = sqlite3.connect(uri, uri=True, check_same_thread=False)
                how = "opened in place, read-only and immutable (file too large to copy); pending WAL changes are not applied"
                d = None
            else:
                d = tempfile.mkdtemp(prefix="snapinsight_prov_")
                dst = os.path.join(d, os.path.basename(full))
                shutil.copyfile(full, dst)
                for suf in SIDE:
                    if os.path.exists(full + suf):
                        shutil.copyfile(full + suf, dst + suf)
                con = sqlite3.connect(dst, check_same_thread=False)
                how = "read from a private temporary copy of the database and its WAL"
            con.row_factory = sqlite3.Row
            con.text_factory = lambda b: b.decode("utf-8", "replace")
            self.copies[rel] = (d, con, how)
            return con, how

    @staticmethod
    def _cell(table: str, col: str, v):
        if v is None:
            return {"v": None}
        secret = sensitive.is_secret(table, col) or sensitive.looks_secret(v)
        if isinstance(v, (bytes, bytearray, memoryview)):
            b = bytes(v)
            if secret:
                return {"v": f"<{len(b)} bytes, not shown>", "masked": True}
            return {"v": b[:96].hex(" ") + (" …" if len(b) > 96 else ""), "blob": len(b)}
        if secret and v not in ("", 0):
            return {"v": "<not shown>", "masked": True}
        return {"v": v}

    def _row(self, rel: str, table: str, where: str, args) -> Dict:
        con, how = self._con(rel)
        tname = table
        with self._con_lock(rel):          # one query at a time per database; never the global lock
            ok = con.execute("select name from sqlite_master where type='table' and name=?", (tname,)).fetchone()
            if not ok:
                return {"error": f"No table named {tname} in {rel}."}
            budget = [QUERY_BUDGET]

            def tick():
                budget[0] -= 1
                return 1 if budget[0] < 0 else 0      # non-zero aborts the running statement
            con.set_progress_handler(tick, 1000)
            try:
                rows = con.execute(f'select rowid as "(rowid)", * from "{tname.replace(chr(34), chr(34) * 2)}" where {where} limit 5', args).fetchall()
            except sqlite3.OperationalError as e:
                return {"error": f"The query was stopped: {e}"}
            finally:
                con.set_progress_handler(None, 0)
        return {"how": how, "rows": [[{"col": k, **self._cell(tname, k, r[k])} for k in r.keys()] for r in rows]}

    # ------------------------------------------------------------ raw bytes
    def _bytes(self, full: str, off: int, mark: int, span: int = 320, rel: str = "", loc: str = "") -> Dict:
        size = os.path.getsize(full)
        start = max(0, (mark - 32) & ~0xF)
        with open(full, "rb") as fh:
            fh.seek(start)
            data = fh.read(min(span, max(0, size - start)))
        why = self._withheld(rel, loc, data)
        if why:         # where the bytes are is a finding; what they are is not shown
            return {"file_size": size, "start": start, "mark": mark, "length": len(data), "withheld": why, "rows": []}
        return {"file_size": size, "start": start, "mark": mark, "rows": hexdump(data, start, mark)}

    def _withheld(self, rel: str, loc: str, data: bytes) -> Optional[str]:
        """Why the raw bytes at ``loc`` of ``rel`` are not shown, or None when they may be.

        A window of raw bytes shows whatever lies there, whoever asked.  It is not shown when the place is one where
        a credential was found (the My Eyes Only record, a recovered row of a table that holds keys or tokens: the
        same page counts, a window is wider than a cell), or when the bytes themselves contain one."""
        here = _page_keys(loc)
        try:
            vault = self.api.q("select hashed_passcode, master_key, master_key_iv, source, locations from vault_records")
        except sqlite3.Error:
            vault = []
        known = []
        for v in vault:
            known += [x.encode() for x in (v["hashed_passcode"], v["master_key"], v["master_key_iv"]) if x]
            places = [v["source"] or ""]
            try:
                places += json.loads(v["locations"] or "[]")
            except ValueError:
                pass
            for place in places:
                # a vault place names its file after the folder ("databases/memories.db-wal: WAL frame 4 ..."):
                # the database is the same whether the copy is in the file or in its write-ahead log
                name, _, ploc = (place or "").partition(": ")
                if here and name.replace("-wal", "").replace("-journal", "") == rel and _page_keys(ploc) & here:
                    return "This page of the database holds the My Eyes Only record (passcode hash and master key). Open the My Eyes Only page to work with it."
        if here:
            near = []
            for kind, n in here:        # recovered rows that name the same frame or the same page, in any wording
                pats = [f"WAL frame {n} (%"] if kind == "frame" else [f"%page {n} %", f"%page {n},%"]
                for pat in pats:
                    try:
                        near += self.api.q("select tbl, location, data from recovered where db=? and location like ? limit 400", (rel, pat))
                    except sqlite3.Error:
                        pass
            for r in near:
                if not (_page_keys(r["location"]) & here):
                    continue
                try:
                    cols = list(json.loads(r["data"] or "{}"))
                except ValueError:
                    cols = []
                if sensitive.holds_secret(r["tbl"], cols):
                    return f"A recovered row of {r['tbl']} lies on this page, and that table holds credentials or key material."
        if sensitive.bytes_hold_secret(data, known):
            return "These bytes contain a credential."
        return None

    def _page_size(self, full: str) -> int:
        with open(full, "rb") as fh:
            head = fh.read(100)
        ps = struct.unpack(">H", head[16:18])[0] if len(head) >= 18 else 4096
        ps = 65536 if ps == 1 else ps
        if not _ok_page_size(ps):
            raise ValueError(f"{os.path.basename(full)} does not declare a valid SQLite page size ({ps}).")
        return ps

    def _latest_wal_copy(self, full: str, pgno: int, ps: int) -> Optional[Tuple[int, int]]:
        """(frame index, byte offset of page data) of the page as SQLite would read it, or None."""
        wal = full + "-wal"
        if not _ok_page_size(ps) or not os.path.exists(wal) or os.path.getsize(wal) < 32:
            return None
        with open(wal, "rb") as fh:
            hdr = fh.read(32)
            if struct.unpack(">I", hdr[8:12])[0] != ps:
                return None
            s1, s2 = struct.unpack(">II", hdr[16:24])
            committed: Optional[Tuple[int, int]] = None      # newest committed copy of the page asked for
            pending: Optional[Tuple[int, int]] = None        # its newest copy since the last commit frame
            off, idx = 32, 0
            size = os.path.getsize(wal)
            while off + 24 + ps <= size:
                fh.seek(off)
                pg, commit, f1, f2 = struct.unpack(">IIII", fh.read(16))
                if pg == 0:
                    break
                if (f1, f2) == (s1, s2):
                    if pg == pgno:
                        pending = (idx, off + 24)
                    if commit:
                        committed = pending or committed
                        pending = None
                off += 24 + ps
                idx += 1
        return committed

    # ------------------------------------------------------------ resolve
    def resolve(self, src: str) -> Dict:
        try:
            return self._resolve(src)
        except ValueError as e:                 # e.g. a damaged header: say so, do not fail the request
            return {"source": (src or "").strip(), "steps": [], "note": str(e)}

    def _resolve(self, src: str) -> Dict:
        src = (src or "").strip()
        out: Dict = {"source": src, "steps": []}
        rel, loc = self.split(src)
        if not rel:
            out["note"] = ("This reference does not name a single evidence file (it may summarise several sources). "
                           "Open the artifact table it belongs to for per-row references.")
            return out
        f = self.api.q("select relpath, size, sha256, md5, magic, category from evidence_files where relpath=?", (rel,))[0]
        out["file"] = f
        out["locator"] = loc
        full = self.api._safe(rel)
        out["available"] = bool(full)
        out["steps"].append(f"Evidence file {rel} ({f['size']:,} bytes), hashed at intake before any parsing.")
        if not full:
            out["note"] = "The evidence folder is not reachable from this machine, so the raw record cannot be re-read. The reference and intake hashes remain valid."
            return out
        if not loc:
            out["kind"] = "file"
            out["steps"].append("The item is the file itself; re-verify its hash to confirm it is unchanged.")
            return out
        m = RX_ROWID.match(loc)
        if m:
            out.update(kind="row", table=m["table"], rowid=int(m["rowid"]), column=m["col"])
            out["sql"] = f'SELECT * FROM "{m["table"]}" WHERE rowid = {m["rowid"]};'
            try:
                out["raw"] = self._row(rel, m["table"], "rowid=?", (int(m["rowid"]),))
            except (sqlite3.Error, OSError) as e:
                out["raw"] = {"error": str(e)}
            out["steps"].append(f"Table {m['table']}, rowid {m['rowid']}" + (f", column {m['col']}" if m["col"] else "") + ".")
            out["steps"].append("Re-read just now from the evidence; compare with the value shown in the tool.")
            return out
        m = RX_WAL.match(loc)
        if m:
            ps = self._page_size(full)
            frame, cell = int(m["frame"]), int(m["off"], 16)
            wal = full + "-wal"
            page_off = 32 + frame * (24 + ps) + 24
            out.update(kind="carved", origin="WAL frame", page=int(m["page"]), frame=frame, generation=m["gen"],
                       page_size=ps, cell_offset=cell, byte_file=rel + "-wal", abs_offset=page_off + cell)
            wrel = rel + "-wal"
            wf = self.api.q("select relpath, size, sha256, md5, magic, category from evidence_files where relpath=?", (wrel,))
            if wf:
                out["byte_file_info"] = wf[0]
            if os.path.exists(wal):
                out["bytes"] = self._bytes(wal, page_off, page_off + cell, rel=rel, loc=loc)
            out["steps"] += [
                f"Write-ahead log {wrel}: frame {frame} (0-based) holds a copy of database page {m['page']}.",
                f"Frame data starts at byte 32 + {frame} × (24 + {ps}) + 24 = {page_off:,}; the record's cell begins {cell} bytes into that page.",
                ("This frame belongs to an earlier WAL generation (its salt differs from the WAL header), so SQLite itself no longer reads it."
                 if m["gen"] == "stale" else "This frame belongs to the current WAL generation."),
            ]
            return out
        m = RX_PAGE.match(loc)
        if m:
            ps = self._page_size(full)
            pg, cell = int(m["page"]), int(m["off"], 16)
            kind = m["kind"]
            origin = {"main file page": "main database file", "freelist page": "freelist page", "page": "free space inside a live page"}[kind]
            out.update(kind="carved", origin=origin, page=pg, page_size=ps, cell_offset=cell)
            walhit = None if kind == "main file page" else self._latest_wal_copy(full, pg, ps)
            if walhit:
                fidx, poff = walhit
                out.update(byte_file=rel + "-wal", abs_offset=poff + cell, frame=fidx)
                out["bytes"] = self._bytes(full + "-wal", poff, poff + cell, rel=rel, loc=loc)
                out["steps"] += [
                    f"Page {pg} was read as SQLite would see it: its newest committed copy is WAL frame {fidx} of {rel}-wal.",
                    f"Page data starts at byte {poff:,} of the WAL; the record begins {cell} bytes into the page.",
                ]
            else:
                poff = (pg - 1) * ps
                out.update(byte_file=rel, abs_offset=poff + cell)
                out["bytes"] = self._bytes(full, poff, poff + cell, rel=rel, loc=loc)
                out["steps"] += [f"Page {pg} of {rel}: byte ({pg} − 1) × {ps} = {poff:,}; the record begins {cell} bytes into the page."]
            out["steps"].append({"main database file": "The cell is intact in the database file but is not part of the table as SQLite now reads it (a newer copy of the page in the WAL no longer contains it).",
                                 "freelist page": "The page is on SQLite's freelist: released by a delete and not yet reused.",
                                 "free space inside a live page": "The bytes sit in free space of a page still in use; the first bytes of the original cell may be overwritten."}[origin])
            return out
        m = RX_BARE.match(loc)
        if m:
            ids = [int(x) for x in m["ids"].split(",")]
            out.update(kind="row", table=m["table"], rowid=ids[0], guessed=True)
            out["sql"] = f'SELECT * FROM "{m["table"]}" WHERE rowid IN ({", ".join(map(str, ids[:20]))});'
            try:
                out["raw"] = self._row(rel, m["table"], f"rowid in ({','.join('?' * len(ids[:5]))})", ids[:5])
            except (sqlite3.Error, OSError) as e:
                out["raw"] = {"error": str(e)}
            out["steps"].append(f"Table {m['table']}; the number(s) {m['ids'][:60]} are read as rowid. If no row appears, they are the table's own key instead.")
            return out
        out["kind"] = "note"
        out["steps"].append("Position inside the file: " + loc)
        return out
