"""Deleted / superseded record carving for every SQLite database in the evidence.

arroyo.db is carved by the messaging stage (with message-aware validation);
this stage covers every other database.

Two things are left for a deep import (``--deep``), and the import says so each time:

* databases over 100 MB (they are mostly content caches);
* the tables of content the app downloaded to offer: publisher stories, Discover cards, lens lists, ads.  They turn
  over constantly, so on a phone they are most of the deleted rows and most of the work (on the public Android 14
  reference image: 9 of every 10 recovered rows, and over nine tenths of the time of this stage), and a row there
  shows what the app fetched, not what anyone did.  What the account holder watched, hid or subscribed to is kept in
  other tables of the same database, and those are always searched.
"""
from __future__ import annotations

import os
from collections import Counter
from typing import Dict

from .. import recovered_groups, sensitive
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
    deep = bool(ctx.options.get("deep"))
    left_out = []                     # [database, table] of the content tables not searched in this import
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
                carver.load_schema(con)
                names = [t for t, ti in carver.tables.items() if not ti.without_rowid and not t.startswith("sqlite_")]
                content = [] if deep else recovered_groups.catalogue_tables(rel, names)
                left_out += [[rel, t] for t in content]
                wanted = [t for t in names if t not in set(content)]
                # thorough: also older page images, freelist and index pages (key-only rows).  Affordable
                # since the free-space search was made ~10x faster.
                # In a store of downloaded content, old and released pages are the content's by the ten thousand:
                # they are not searched for remnants of the few tables about the account holder (see carve()).
                rows = carver.carve(con, tables=wanted if content else None, thorough=True,
                                    skip_foreign_images=bool(content) and recovered_groups.content_store(rel)) \
                    if wanted or not content else []
        except Exception as e:
            ctx.log(f"recovery: {rel} failed: {e}")
            stats["failed"] += 1
            continue
        for c in rows:
            # credentials and key material are recorded as present, with their size, and not copied into the case
            vals = sensitive.scrub(c.table, dict(zip(carver.tables[c.table].columns, c.values)))
            prev = "; ".join(f"{k}={_short(v)}" for k, v in vals.items() if v not in (None, "", 0, b""))[:400]
            case.db.execute("""insert into recovered(db,tbl,status,origin,location,confidence,rowid_,preview,data)
                               values(?,?,?,?,?,?,?,?,?)""",
                            (rel, c.table, c.status, c.origin, c.location, RecordCarver.confidence(c.origin),
                             c.rowid, prev, jdump(vals)))
            stats[c.status] += 1
        if rows:
            stats["dbs_with_recoveries"] += 1
        case.db.execute("update evidence_files set parsed_by=coalesce(parsed_by,'recovery') where relpath=?", (rel,))
    case.set_meta("recovery_left_out", {"tables": left_out, "deep": deep})
    if left_out:
        stats["content_tables_left_out"] = len(left_out)
        ctx.log(f"recovery: {len(left_out)} content-catalogue table{'s' if len(left_out) != 1 else ''} not searched for deleted rows "
                f"(publisher stories, Discover cards, lens lists: content the app downloaded). Import with --deep to search them too.")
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
