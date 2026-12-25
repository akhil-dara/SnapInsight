"""Deleted / superseded record carving for every SQLite database in the evidence.

arroyo.db is carved by the messaging stage (with message-aware validation);
this stage covers every other database.  Databases over 100 MB are skipped
unless ``--deep`` is given (they are mostly content caches).
"""
from __future__ import annotations

import os
from collections import Counter
from typing import Dict

from ..case import jdump
from ..proto import readable
from ..sqlite_forensics import RecordCarver, open_copy

SKIP = {"databases/arroyo.db"}
LARGE = 100 * 1024 * 1024


def parse(ctx) -> Dict:
    if not ctx.options.get("recover", True):
        return {"skipped": "recovery disabled"}
    case = ctx.case
    stats = Counter()
    case.db.execute("delete from recovered where db<>'databases/arroyo.db'")   # arroyo.db belongs to the messaging stage
    dbs = [r for r, f in ctx.files.items() if f["magic"] == "sqlite" and r not in SKIP
           and not r.startswith("app_webview/Profile")]
    for rel in sorted(dbs):
        full = ctx.path(rel)
        size = ctx.files[rel]["size"]
        if size > LARGE and not ctx.options.get("deep"):
            ctx.log(f"recovery: skipped {rel} ({size // 1048576} MB; use --deep)")
            stats["skipped_large"] += 1
            continue
        try:
            with open_copy(full) as con:
                carver = RecordCarver(full)
                # thorough: also older page images, freelist and index pages (key-only rows).  Affordable
                # since the free-space search was made ~10x faster.
                rows = carver.carve(con, thorough=True)
        except Exception as e:
            ctx.log(f"recovery: {rel} failed: {e}")
            stats["failed"] += 1
            continue
        for c in rows:
            vals = dict(zip(carver.tables[c.table].columns, c.values))
            prev = "; ".join(f"{k}={_short(v)}" for k, v in vals.items() if v not in (None, "", 0, b""))[:400]
            case.db.execute("""insert into recovered(db,tbl,status,origin,location,confidence,rowid_,preview,data)
                               values(?,?,?,?,?,?,?,?,?)""",
                            (rel, c.table, c.status, c.origin, c.location, RecordCarver.confidence(c.origin),
                             c.rowid, prev, jdump(vals)))
            stats[c.status] += 1
        if rows:
            stats["dbs_with_recoveries"] += 1
        case.db.execute("update evidence_files set parsed_by=coalesce(parsed_by,'recovery') where relpath=?", (rel,))
    case.commit()
    ctx.log(f"recovery: {dict(stats)}")
    return dict(stats)


def _short(v):
    if isinstance(v, (bytes, bytearray)):
        b = bytes(v)
        try:
            s = b.decode("utf-8")
            if readable(s):
                return s[:60]
        except UnicodeDecodeError:
            pass
        return f"<{len(b)} bytes>"
    return str(v)[:60]
