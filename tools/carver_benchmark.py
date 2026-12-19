#!/usr/bin/env python3
"""Ground-truth benchmark for the deleted-record recovery engine.

Builds synthetic databases with the arroyo.db ``conversation_message`` schema,
applies deletions / updates whose exact ground truth is known, captures the
database + sidecar files the way a phone extraction would (copied while the
writer connection is still open, so SQLite cannot checkpoint or truncate the
WAL behind our back), runs the real ``RecordCarver`` exactly the way
``snapinsight/parsers/messaging.py`` uses it, and scores the result.

Everything is synthetic and generated from a seeded RNG: no real evidence, no
real identifiers.  Standard library only.

    python tools/carver_benchmark.py                 # full table
    python tools/carver_benchmark.py --json          # machine readable
    python tools/carver_benchmark.py --n 160 --only S04,S05
    python tools/carver_benchmark.py --keep out_dir  # keep the generated evidence

Scoring vocabulary:

  exact      carved row whose 13 decoded column values equal a version of the
             row that really existed, and whose key really was deleted
  partial    key (client_conversation_id, client_message_id) of a really
             deleted row, but at least one other value differs (damaged)
  false+     reported as deleted, but the key was never deleted (still live,
             or never existed = garbage)
  misclass   a true earlier version reported as deleted, or a deleted row
             reported as superseded
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import random
import shutil
import sqlite3
import sys
import tempfile
import time
import uuid
from collections import Counter, defaultdict
from typing import Callable, Dict, List, Optional, Sequence, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from snapinsight import proto  # noqa: E402
from snapinsight.parsers.messaging import ORIGIN_RANK, _valid_msg  # noqa: E402
from snapinsight.sqlite_forensics import RecordCarver, open_copy, read_header, read_wal  # noqa: E402

# The table list parsers/messaging.py passes to RecordCarver.carve().
MESSAGING_TABLES = ["conversation_message", "conversation", "feed_entry", "snap_download_status_info",
                    "update_conversation_message", "local_message_content", "story_post_status"]
TABLE = "conversation_message"
DB_NAME = "arroyo.db"

# Schema copied from tests/test_e2e.py (which mirrors the real arroyo.db).  The
# composite primary key creates sqlite_autoindex_conversation_message_1; the
# fixture schema declares no further indexes.
SCHEMA = """
  create table required_values(key text primary key, value text not null);
  create table key_values(key text primary key, value text);
  create table conversation(client_conversation_id text primary key not null, conversation_metadata blob not null,
    send_state_type text not null, creation_timestamp integer, conversation_version integer not null default 0,
    sync_watermark integer not null default 0, tombstoned_at_timestamp integer, source_page integer not null default 0);
  create table feed_entry(client_conversation_id text primary key not null, conversation_title text,
    conversation_type integer not null, display_timestamp integer, streak_count integer, latest_expired_streak_count integer);
  create table conversation_message(client_conversation_id text not null, client_message_id integer not null,
    server_message_id integer, message_content blob not null, message_state_type text not null,
    creation_timestamp integer not null, read_timestamp integer not null, is_saved integer not null,
    content_type integer not null, sender_id text, quoted_server_message_id integer, bundle_id text,
    content_read_release_policy integer not null default 0,
    primary key(client_conversation_id, client_message_id));
  create table snap_download_status_info(client_conversation_id text, client_message_id integer,
    server_message_id integer, download_status integer, primary key(client_conversation_id, server_message_id));
"""
# Not part of arroyo.db: a synthetic table the messaging stage does NOT carve, with the same column
# count and declared types as snap_download_status_info.  Its pages are written in the WAL-kept
# scenarios so that any row attributed to a carved table by column count alone shows up as a false
# positive ("other table").
DECOY_SCHEMA = """
  create table bench_decoy(client_conversation_id text, seq integer, server_message_id integer,
    state integer, primary key(client_conversation_id, seq));
"""
# conversation_message as it was before three ALTER TABLE ADD COLUMN statements (scenarios S13a/S13b):
# rows written then store 10 values; the 3 later columns read as their defaults (NULL, NULL, 0).
LEGACY_TAIL = """sender_id text, quoted_server_message_id integer, bundle_id text,
    content_read_release_policy integer not null default 0,"""
LEGACY_ALTER = ["alter table conversation_message add column quoted_server_message_id integer",
                "alter table conversation_message add column bundle_id text",
                "alter table conversation_message add column content_read_release_policy integer not null default 0"]
COLS = ["client_conversation_id", "client_message_id", "server_message_id", "message_content", "message_state_type",
        "creation_timestamp", "read_timestamp", "is_saved", "content_type", "sender_id", "quoted_server_message_id",
        "bundle_id", "content_read_release_policy"]
I_CONTENT, I_SAVED = 3, 7

WORDS = ("alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november oscar papa "
         "quebec romeo sierra tango uniform victor whiskey xray yankee zulu lorem ipsum dolor sit amet "
         "consectetur adipiscing elit sed do eiusmod tempor incididunt ut labore et dolore magna aliqua").split()


# --- tiny protobuf encoder (same wire format the fixtures in tests/ use) ------
def _v(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def fv(num: int, val: int) -> bytes:
    return _v(num << 3) + _v(val)


def fl(num: int, payload: bytes) -> bytes:
    return _v(num << 3 | 2) + _v(len(payload)) + payload


# --- workload -----------------------------------------------------------------
class Workload:
    """Seeded generator of realistic conversation_message rows."""

    KINDS = (("short", 0.55), ("medium", 0.20), ("long", 0.08), ("media", 0.17))

    def __init__(self, seed: int, page_size: int):
        self.rng = random.Random(seed)
        self.page_size = page_size
        self.convs = [self._uuid() for _ in range(4)]
        self.users = [self._uuid() for _ in range(5)]
        self.next_mid = {str(c): 0 for c in self.convs}
        self.server_id = 100_000
        self.ts = 1_700_000_000_000
        self.seq = 0

    def _uuid(self) -> uuid.UUID:
        return uuid.UUID(int=self.rng.getrandbits(128), version=4)

    def _text(self, n_chars: int) -> str:
        # shortest word is 2 chars + 1 space, so n_chars // 3 + 1 words always suffice
        return " ".join(self.rng.choices(WORDS, k=n_chars // 3 + 1))[:n_chars]

    def marker(self) -> str:
        """Unique token placed in every message so raw files can be searched for residue."""
        self.seq += 1
        return "zq%06dx%08x" % (self.seq, self.rng.getrandbits(32))

    def text_content(self, conv: uuid.UUID, sender: uuid.UUID, created: int, text: str, saved=False) -> bytes:
        meta = fv(1, created) + fl(4, fl(1, self.rng.choice(self.users).bytes))
        if saved:
            meta += fl(6, fl(1, sender.bytes))
        return (fv(1, self.server_id) + fl(2, fl(1, sender.bytes)) + fl(3, fl(1, fl(1, fl(1, conv.bytes))))
                + fl(4, fv(2, 1) + fl(4, fl(2, fl(1, text.encode("utf-8"))))) + fl(6, meta))

    def media_content(self, conv: uuid.UUID, sender: uuid.UUID, created: int, marker: str) -> bytes:
        key, iv = self.rng.randbytes(32), self.rng.randbytes(16)
        media_id = "".join(self.rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789") for _ in range(21))
        media = fl(1, fl(1, fl(19, fl(1, key) + fl(2, iv)) + fl(5, fv(1, 1080) + fv(2, 1920))))
        url = "https://cdn.example.invalid/o/%s?tok=%s" % (media_id, marker)
        refs = fl(5, fl(1, fl(2, url.encode()) + fl(3, fl(2, fl(2, media_id.encode())))))
        return (fv(1, self.server_id) + fl(2, fl(1, sender.bytes)) + fl(3, fl(1, fl(1, fl(1, conv.bytes))))
                + fl(4, fl(4, fl(11, media)) + refs) + fl(6, fv(1, created)))

    def make_row(self, kind: Optional[str] = None) -> Tuple[tuple, Tuple[bytes, ...], str]:
        """-> (13-value row tuple, marker byte strings, kind)."""
        rng = self.rng
        if kind is None:
            x, acc = rng.random(), 0.0
            for kind, p in self.KINDS:
                acc += p
                if x < acc:
                    break
        conv = rng.choice(self.convs)
        sender = rng.choice(self.users)
        self.next_mid[str(conv)] += 1
        mid = self.next_mid[str(conv)]
        self.server_id += rng.randint(1, 9)
        self.ts += rng.randint(400, 90_000)
        mk = self.marker()
        markers = (mk.encode(),)
        if kind == "media":
            content, ctype = self.media_content(conv, sender, self.ts, mk), 0
        else:
            if kind == "short":
                text = mk + " " + self._text(rng.randint(4, 60))
            elif kind == "medium":
                text = mk + " " + self._text(rng.randint(100, 600))
            else:  # long: larger than one page => overflow chain
                hi = 2.5 if self.page_size <= 4096 else 1.5
                n = int(self.page_size * rng.uniform(1.15, hi))
                # second marker ~170 bytes later: the two can never both straddle a page boundary
                mk2 = "zr" + mk[2:]
                markers = (mk.encode(), mk2.encode())
                text = mk + " " + self._text(150) + " " + mk2 + " " + self._text(n)
            content, ctype = self.text_content(conv, sender, self.ts, text), 1
        read_ts = self.ts + rng.randint(1000, 600_000) if rng.random() < 0.7 else 0
        bundle = str(self._uuid()) if rng.random() < 0.05 else None
        row = (str(conv), mid, self.server_id, content, "COMMITTED", self.ts, read_ts, 0, ctype, str(sender),
               None, bundle, 0)
        return row, markers, kind

    def edited_content(self, row: tuple) -> bytes:
        """New message_content for an 'edit': different text, different length (no marker: the marker
        identifies the original version only)."""
        conv, sender = uuid.UUID(row[0]), uuid.UUID(row[9])
        n = self.rng.randint(8, 240)
        return self.text_content(conv, sender, row[5], "EDITED " + self._text(n))


class Truth:
    def __init__(self):
        self.versions: Dict[tuple, List[tuple]] = defaultdict(list)  # every committed version of a key
        self.live: Dict[tuple, tuple] = {}
        self.deleted: set = set()
        self.marker: Dict[tuple, Tuple[bytes, ...]] = {}
        self.kind: Dict[tuple, str] = {}
        self.order: List[tuple] = []          # insertion (= rowid) order
        self.rowid: Dict[tuple, int] = {}

    @property
    def superseded(self) -> Dict[tuple, List[tuple]]:
        """key -> earlier versions of rows that are still live."""
        return {pk: [v for v in vs if v != self.live[pk]] for pk, vs in self.versions.items()
                if pk in self.live and len(vs) > 1}


class Db:
    """Writer connection + ground truth kept in step with every committed change."""

    def __init__(self, workdir: str, page_size: int, seed: int, journal="wal", auto_vacuum=0, secure_delete=False,
                 legacy=False):
        self.workdir = workdir
        os.makedirs(workdir, exist_ok=True)
        self.path = os.path.join(workdir, DB_NAME)
        self.page_size = page_size
        self.journal = journal
        self.con = sqlite3.connect(self.path, isolation_level=None)
        x = self.con.execute
        x("pragma page_size=%d" % page_size)
        x("pragma auto_vacuum=%d" % auto_vacuum)
        x("pragma encoding='UTF-8'")
        got = x("pragma journal_mode=%s" % journal).fetchone()[0]
        assert got.lower() == journal.lower(), got
        x("pragma wal_autocheckpoint=0")       # never checkpoint behind our back
        x("pragma synchronous=off")            # speed only; does not change file contents
        self.secure_delete(secure_delete)
        assert LEGACY_TAIL in SCHEMA
        self.legacy = legacy
        self.con.executescript((SCHEMA.replace(LEGACY_TAIL, "sender_id text,") if legacy else SCHEMA) + DECOY_SCHEMA)
        self.decoy_seq = 0
        self.w = Workload(seed, page_size)
        self.t = Truth()
        x("insert into required_values values('USERID', ?)", (str(self.w.users[0]),))
        for c in self.w.convs:
            meta = fl(1, fl(1, c.bytes)) + b"".join(fl(3, fl(1, fl(1, u.bytes))) for u in self.w.users[:2])
            x("insert into conversation values(?,?,?,?,?,?,?,?)", (str(c), meta, "COMMITTED", 1_699_999_999_000, 1, 0, None, 0))
            x("insert into feed_entry values(?,?,?,?,?,?)", (str(c), None, 0, 1_700_000_005_000, 3, 12))
        assert x("pragma page_size").fetchone()[0] == page_size

    # -- pragmas / maintenance -----------------------------------------------
    def secure_delete(self, on: bool):
        self.con.execute("pragma secure_delete=%s" % ("on" if on else "off"))

    def checkpoint(self, mode="TRUNCATE"):
        busy = self.con.execute("pragma wal_checkpoint(%s)" % mode).fetchone()[0]
        assert busy == 0, "checkpoint blocked"

    def vacuum(self):
        self.con.execute("vacuum")

    def alter(self):
        """ALTER TABLE ADD COLUMN x3: the table gets its present 13 columns; rows already stored are
        not rewritten."""
        for stmt in LEGACY_ALTER:
            self.con.execute(stmt)
        self.legacy = False

    # -- data changes ------------------------------------------------------------
    def insert(self, n: int, kinds: Optional[Sequence[str]] = None, batch: int = 50) -> List[tuple]:
        """Insert n generated rows, committing every `batch` rows (batch=0: one transaction)."""
        pks = []
        self.con.execute("begin")
        for i in range(n):
            row, mk, kind = self.w.make_row(kinds[i % len(kinds)] if kinds else None)
            if self.legacy:
                row = row[:10] + (None, None, 0)      # what SQL returns for the columns added later
                cur = self.con.execute("insert into conversation_message values(?,?,?,?,?,?,?,?,?,?)", row[:10])
            else:
                cur = self.con.execute("insert into conversation_message values(?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
            pk = (row[0], row[1])
            self.t.rowid[pk] = cur.lastrowid
            self.t.versions[pk].append(row)
            self.t.live[pk] = row
            self.t.marker[pk] = mk
            self.t.kind[pk] = kind
            self.t.order.append(pk)
            pks.append(pk)
            if batch and (i + 1) % batch == 0:
                self.con.execute("commit")
                self.con.execute("begin")
        self.con.execute("commit")
        return pks

    def delete(self, pks: Sequence[tuple]):
        self.con.execute("begin")
        for pk in pks:
            n = self.con.execute("delete from conversation_message where client_conversation_id=? and client_message_id=?",
                                 pk).rowcount
            assert n == 1, pk
            del self.t.live[pk]
            self.t.deleted.add(pk)
        self.con.execute("commit")

    def flip_saved(self, pks: Sequence[tuple]):
        """is_saved 0 -> 1: same record size, SQLite overwrites the cell in place."""
        self.con.execute("begin")
        for pk in pks:
            old = self.t.live[pk]
            new = old[:I_SAVED] + (1,) + old[I_SAVED + 1:]
            self.con.execute("update conversation_message set is_saved=1 where client_conversation_id=? and client_message_id=?", pk)
            self.t.versions[pk].append(new)
            self.t.live[pk] = new
        self.con.execute("commit")

    def edit_content(self, pks: Sequence[tuple]):
        """message_content replaced by a different-length blob: old cell freed, new cell allocated."""
        self.con.execute("begin")
        for pk in pks:
            old = self.t.live[pk]
            new = old[:I_CONTENT] + (self.w.edited_content(old),) + old[I_CONTENT + 1:]
            self.con.execute("update conversation_message set message_content=? where client_conversation_id=? and client_message_id=?",
                             (new[I_CONTENT],) + pk)
            self.t.versions[pk].append(new)
            self.t.live[pk] = new
        self.con.execute("commit")

    def filler(self, n_rows: int, size: int = 1500):
        """Writes to a table the messaging stage does not carve (key_values): only there to grow the WAL."""
        self.con.execute("begin")
        base = self.con.execute("select count(*) from key_values").fetchone()[0]
        for i in range(n_rows):
            self.con.execute("insert into key_values values(?,?)", ("FILLER_%06d" % (base + i), "f" * size))
        self.con.execute("commit")

    def decoy(self, n_rows: int = 240):
        """Insert rows into bench_decoy, then delete a third of them (two transactions)."""
        conv = str(self.w.convs[0])
        self.con.execute("begin")
        first = self.decoy_seq
        for _ in range(n_rows):
            self.decoy_seq += 1
            self.con.execute("insert into bench_decoy values(?,?,?,?)",
                             (conv, self.decoy_seq, 900_000 + self.decoy_seq, self.decoy_seq % 5))
        self.con.execute("commit")
        self.con.execute("begin")
        self.con.execute("delete from bench_decoy where seq > ? and seq % 3 = 0", (first,))
        self.con.execute("commit")

    # -- capture -------------------------------------------------------------------
    def snapshot(self, dest_dir: str) -> str:
        """Copy db + sidecars while this writer connection is still open (like a phone extraction)."""
        os.makedirs(dest_dir, exist_ok=True)
        for suf in ("", "-wal", "-shm", "-journal"):
            if os.path.exists(self.path + suf):
                shutil.copyfile(self.path + suf, os.path.join(dest_dir, DB_NAME + suf))
        return os.path.join(dest_dir, DB_NAME)

    def close(self):
        self.con.close()


# --- deletion patterns ----------------------------------------------------------
def scattered(rng: random.Random, pks: Sequence[tuple], frac: float) -> List[tuple]:
    k = max(1, int(len(pks) * frac))
    return sorted(rng.sample(list(pks), k), key=list(pks).index)


def contiguous(pks: Sequence[tuple], start_frac: float, len_frac: float) -> List[tuple]:
    a = int(len(pks) * start_frac)
    return list(pks[a: a + max(1, int(len(pks) * len_frac))])


def _uniq(seq):
    seen, out = set(), []
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


# --- scenarios --------------------------------------------------------------------
# Each builder receives (workdir, evidence_dir, n, page_size, seed) and returns
# (evidence_db_path, Truth, description).  The description is the exact recipe.
def s01_wal_uncheckpointed(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed)
    pks = d.insert(n)
    d.checkpoint("TRUNCATE")
    rng = random.Random(seed + 1)
    d.delete(_uniq(scattered(rng, pks, 0.15) + contiguous(pks, 0.55, 0.10)))
    d.decoy()
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("WAL mode; insert N rows; wal_checkpoint(TRUNCATE); DELETE 15% scattered + a contiguous 10% "
                       "run in one transaction; files copied with the WAL not checkpointed")


def s02_wal_only_current(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed)
    d.insert(int(n * 0.7))
    d.checkpoint("TRUNCATE")
    new = d.insert(n - int(n * 0.7), batch=0)          # one transaction, lives only in the WAL
    rng = random.Random(seed + 2)
    d.delete(_uniq(scattered(rng, new, 0.35) + contiguous(new, 0.5, 0.2)))
    d.decoy()
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("WAL mode; insert 70% of N; wal_checkpoint(TRUNCATE); insert the remaining 30% in ONE "
                       "transaction; DELETE about half of those in a second transaction; no checkpoint, so the "
                       "deleted rows never reached the main file (current-generation WAL frames only)")


def s03_wal_stale(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed)
    d.insert(int(n * 0.7))
    d.checkpoint("TRUNCATE")
    # generation 1: a large filler transaction first, then the target rows at the tail of the WAL
    d.filler(max(60, n), size=max(1500, ps // 2))
    d.decoy()
    new = d.insert(n - int(n * 0.7), batch=0)
    d.checkpoint("RESTART")                             # backfill; WAL file is NOT truncated
    # generation 2 restarts the WAL from frame 0 with new salts
    d.secure_delete(True)                               # so the main file / current frames keep no copy
    rng = random.Random(seed + 3)
    d.delete(_uniq(scattered(rng, new, 0.35) + contiguous(new, 0.5, 0.2)))
    d.secure_delete(False)
    d.decoy()
    d.checkpoint("PASSIVE")                             # zeroed pages reach the main file; WAL bytes stay
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("WAL mode; insert 70% of N; wal_checkpoint(TRUNCATE); generation 1 = filler transaction on "
                       "key_values, then the remaining 30% of rows in one transaction; wal_checkpoint(RESTART) (WAL "
                       "file kept); secure_delete=ON; DELETE about half of the new rows (generation 2 overwrites "
                       "only the first WAL frames, new salts); wal_checkpoint(PASSIVE).  Every deleted row now "
                       "exists in stale-salt frames at the tail of the WAL; the main file and the current "
                       "frames hold zeroes instead (except for stale duplicates left by earlier page splits, "
                       "which secure_delete does not erase - see the residue columns)")


def s13a_short_rows_stale_wal(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed, legacy=True)
    d.insert(int(n * 0.7))
    d.checkpoint("TRUNCATE")
    d.filler(max(60, n), size=max(1500, ps // 2))
    new = d.insert(n - int(n * 0.7), batch=0)           # 10-column records, generation 1 of the WAL
    d.checkpoint("RESTART")
    d.alter()
    d.secure_delete(True)
    rng = random.Random(seed + 13)
    d.delete(_uniq(scattered(rng, new, 0.35) + contiguous(new, 0.4, 0.4)))
    d.secure_delete(False)
    d.decoy(max(600, 4 * n))                            # another table takes over the freed pages
    d.checkpoint("PASSIVE")
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("conversation_message created with 10 columns; insert 70% of N; wal_checkpoint(TRUNCATE); "
                       "generation 1 = filler transaction, then the remaining 30% in one transaction; "
                       "wal_checkpoint(RESTART); ALTER TABLE ADD COLUMN x3 (13 columns now); secure_delete=ON; "
                       "DELETE most of the generation-1 rows; secure_delete=OFF; INSERT into bench_decoy until the "
                       "freed pages are re-used by that table; wal_checkpoint(PASSIVE).  The deleted rows are "
                       "10-value records in stale-salt WAL frames, on page numbers that now belong to another table")


def s13b_short_rows_free_space(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed, legacy=True)
    pks = d.insert(n)
    d.checkpoint("TRUNCATE")
    d.alter()
    d.insert(max(10, n // 10))                          # some rows with the present width
    rng = random.Random(seed + 13)
    d.delete(_uniq(scattered(rng, [pk for pk in pks if d.t.kind[pk] != "long"], 0.20) + contiguous(pks, 0.55, 0.15)))
    d.checkpoint("TRUNCATE")
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("conversation_message created with 10 columns; insert N; checkpoint; ALTER TABLE ADD COLUMN "
                       "x3; insert N/10 rows of the new width; DELETE 20% scattered + a contiguous 15% run of the old "
                       "rows; wal_checkpoint(TRUNCATE): 10-value records in freeblocks and on freelist pages")


def s14_free_space_only_in_old_frames(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed)
    pks = d.insert(n, kinds=["short", "medium", "media"])
    d.checkpoint("TRUNCATE")
    rng = random.Random(seed + 14)
    d.filler(max(60, n), size=max(1500, ps // 2))       # generation A: filler first, the delete at the tail
    d.delete(scattered(rng, pks, 0.20))
    d.checkpoint("RESTART")                             # main file now holds the pages WITH freeblocks
    survivors = [pk for pk in pks if pk in d.t.live]
    d.edit_content(rng.sample(survivors, int(len(survivors) * 0.5)))   # generation B re-uses the free space
    d.checkpoint("PASSIVE")
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("WAL mode; insert N; checkpoint; generation A = filler transaction, then DELETE 20% scattered "
                       "(the frames of that transaction hold the pages with the freed records); "
                       "wal_checkpoint(RESTART); generation B: UPDATE message_content of half of the surviving rows "
                       "(re-uses the freeblocks); wal_checkpoint(PASSIVE).  No intact cell of a deleted row exists "
                       "anywhere; the complete records are only in the free space of stale generation-A frames")


def s04_freeblocks(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed)
    pks = d.insert(n)
    d.checkpoint("TRUNCATE")
    rng = random.Random(seed + 4)
    d.delete(scattered(rng, [pk for pk in pks if d.t.kind[pk] != "long"], 0.20))
    d.checkpoint("TRUNCATE")
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("WAL mode; insert N rows; checkpoint; DELETE 20% scattered single rows, none with an "
                       "overflow chain (the leaf pages stay in the b-tree, the space becomes freeblocks / "
                       "unallocated space); wal_checkpoint(TRUNCATE) so only the main file is left")


def s05_freelist(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed)
    pks = d.insert(n)
    d.checkpoint("TRUNCATE")
    d.delete(_uniq(contiguous(pks, 0.20, 0.25) + contiguous(pks, 0.60, 0.12)))
    d.checkpoint("TRUNCATE")
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("WAL mode; insert N rows; checkpoint; DELETE two contiguous runs (25% and 12% of N, whole "
                       "leaf pages go to the freelist); wal_checkpoint(TRUNCATE)")


def _overflow_pks(d: Db) -> List[tuple]:
    return [pk for pk in d.t.order if d.t.kind[pk] == "long"]


def s06a_overflow_wal(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed)
    d.insert(n, kinds=["short", "long", "medium", "long", "media"])
    d.checkpoint("TRUNCATE")
    longs = _overflow_pks(d)
    d.delete(longs[::2])
    d.decoy()
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("WAL mode; 40% of rows have message_content larger than a page (overflow chains); "
                       "checkpoint; DELETE every second overflow row; WAL not checkpointed")


def s06b_overflow_checkpointed(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed)
    d.insert(n, kinds=["short", "long", "medium", "long", "media"])
    d.checkpoint("TRUNCATE")
    longs = _overflow_pks(d)
    d.delete(longs[::2])
    d.checkpoint("TRUNCATE")
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("as S06a, then wal_checkpoint(TRUNCATE): the cells are free space and the overflow pages "
                       "are on the freelist")


def _updates(d: Db, pks, seed):
    rng = random.Random(seed + 7)
    pool = [pk for pk in pks if d.t.kind[pk] != "long"]
    chosen = rng.sample(pool, max(3, int(len(pool) * 0.30)))
    third = len(chosen) // 3
    d.flip_saved(chosen[:third])
    d.edit_content(chosen[third:2 * third])
    d.delete(chosen[2 * third:])


def s07a_updates_wal(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed)
    pks = d.insert(n)
    d.checkpoint("TRUNCATE")
    _updates(d, pks, seed)
    d.decoy()
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("WAL mode; insert N; checkpoint; UPDATE is_saved 0->1 on 10% (in-place), UPDATE "
                       "message_content (different length) on 10%, DELETE 10%; WAL not checkpointed")


def s07b_updates_checkpointed(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed)
    pks = d.insert(n)
    d.checkpoint("TRUNCATE")
    _updates(d, pks, seed)
    d.checkpoint("TRUNCATE")
    path = d.snapshot(ev)
    d.close()
    return path, d.t, "as S07a, then wal_checkpoint(TRUNCATE)"


def s08_overwrite(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed)
    pks = d.insert(n)
    d.checkpoint("TRUNCATE")
    rng = random.Random(seed + 8)
    gone = _uniq(scattered(rng, pks, 0.15) + contiguous(pks, 0.30, 0.20))
    d.delete(gone)
    # reuse: new rows take pages from the freelist, edits re-allocate inside pages that have freeblocks
    d.insert(int(n * 0.25))
    survivors = [pk for pk in pks if pk in d.t.live and d.t.kind[pk] != "long"]
    d.edit_content(rng.sample(survivors, max(2, int(len(survivors) * 0.15))))
    d.checkpoint("TRUNCATE")
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("WAL mode; insert N; checkpoint; DELETE 15% scattered + a contiguous 20% run; then INSERT "
                       "25% of N new rows (freelist pages are reused) and UPDATE message_content of 15% of the "
                       "surviving rows (freeblocks are reused); wal_checkpoint(TRUNCATE)")


def s09a_secure_delete(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed, secure_delete=True)
    pks = d.insert(n)
    d.checkpoint("TRUNCATE")
    rng = random.Random(seed + 9)
    d.delete(_uniq(scattered(rng, pks, 0.15) + contiguous(pks, 0.55, 0.15)))
    d.checkpoint("TRUNCATE")
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("WAL mode, PRAGMA secure_delete=ON; insert N; checkpoint; DELETE 15% scattered + contiguous "
                       "15%; wal_checkpoint(TRUNCATE)")


def s09b_secure_delete_wal(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed, secure_delete=True)
    pks = d.insert(n)
    d.checkpoint("TRUNCATE")
    rng = random.Random(seed + 9)
    d.delete(_uniq(scattered(rng, pks, 0.15) + contiguous(pks, 0.55, 0.15)))
    d.decoy()
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("as S09a but the files are copied before the final checkpoint: secure_delete zeroes the "
                       "new page images, the main file still holds the pre-delete pages")


def s10a_auto_vacuum(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed, auto_vacuum=1)
    pks = d.insert(n)
    d.checkpoint("TRUNCATE")
    rng = random.Random(seed + 10)
    d.delete(_uniq(scattered(rng, pks, 0.15) + contiguous(pks, 0.55, 0.15)))
    d.checkpoint("TRUNCATE")
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("WAL mode, auto_vacuum=FULL (secure_delete off); insert N; checkpoint; DELETE 15% scattered "
                       "+ contiguous 15%; wal_checkpoint(TRUNCATE)")


def s10b_vacuum(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed)
    pks = d.insert(n)
    d.checkpoint("TRUNCATE")
    rng = random.Random(seed + 10)
    d.delete(_uniq(scattered(rng, pks, 0.15) + contiguous(pks, 0.55, 0.15)))
    d.vacuum()
    d.checkpoint("TRUNCATE")
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("WAL mode; insert N; checkpoint; DELETE 15% scattered + contiguous 15%; VACUUM; "
                       "wal_checkpoint(TRUNCATE)")


def s12_rollback_journal(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed, journal="delete")
    pks = d.insert(n)
    rng = random.Random(seed + 12)
    d.delete(_uniq(scattered(rng, pks, 0.15) + contiguous(pks, 0.55, 0.15)))
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("journal_mode=DELETE (rollback journal, no WAL); insert N; DELETE 15% scattered + contiguous "
                       "15%; files copied after commit (the journal file no longer exists)")


def s12b_journal_persist(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed, journal="persist")
    pks = d.insert(n)
    rng = random.Random(seed + 12)
    d.delete(_uniq(scattered(rng, pks, 0.15) + contiguous(pks, 0.55, 0.15)))
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("journal_mode=PERSIST; insert N; DELETE 15% scattered + contiguous 15% in one transaction, "
                       "which is the last write: the -journal file stays (header zeroed) and holds the pre-delete "
                       "image of every page that transaction changed")


def s12c_journal_persist_older(wd, ev, n, ps, seed):
    d = Db(wd, ps, seed, journal="persist")
    pks = d.insert(n)
    rng = random.Random(seed + 12)
    d.delete(_uniq(scattered(rng, pks, 0.15) + contiguous(pks, 0.55, 0.15)))
    d.flip_saved([pk for pk in pks if pk in d.t.live][:3])     # a later, much smaller transaction
    path = d.snapshot(ev)
    d.close()
    return path, d.t, ("as S12b, then a second transaction that updates 3 rows: it re-uses the start of the "
                       "-journal file, the records of the delete transaction behind it are remnants")


SCENARIOS: Dict[str, Tuple[str, Callable]] = {
    "S01": ("WAL, delete not checkpointed", s01_wal_uncheckpointed),
    "S02": ("rows only ever in WAL (current gen)", s02_wal_only_current),
    "S03": ("rows only in stale WAL frames", s03_wal_stale),
    "S04": ("freeblocks in live pages", s04_freeblocks),
    "S05": ("whole pages on freelist", s05_freelist),
    "S06a": ("overflow rows, WAL kept", s06a_overflow_wal),
    "S06b": ("overflow rows, checkpointed", s06b_overflow_checkpointed),
    "S07a": ("updates + deletes, WAL kept", s07a_updates_wal),
    "S07b": ("updates + deletes, checkpointed", s07b_updates_checkpointed),
    "S08": ("freed space partly overwritten", s08_overwrite),
    "S09a": ("secure_delete=ON, checkpointed", s09a_secure_delete),
    "S09b": ("secure_delete=ON, WAL kept", s09b_secure_delete_wal),
    "S10a": ("auto_vacuum=FULL", s10a_auto_vacuum),
    "S10b": ("VACUUM after delete", s10b_vacuum),
    "S13a": ("pre-ALTER rows, stale WAL, pages reused", s13a_short_rows_stale_wal),
    "S13b": ("pre-ALTER rows in free space", s13b_short_rows_free_space),
    "S14": ("free space only in stale WAL frames", s14_free_space_only_in_old_frames),
    "S12": ("rollback journal (DELETE mode)", s12_rollback_journal),
    "S12b": ("journal PERSIST, delete is last txn", s12b_journal_persist),
    "S12c": ("journal PERSIST, older txn remnants", s12c_journal_persist_older),
}
# Facts about the captured files that must hold for the scenario to be what its recipe says.  They are
# checked on every run; a failure means the construction failed (not the carver).
#   "all" = marker of every deleted row present, 0 = of none
EXPECT = {
    "S01": {"wal_frames_current": ">0", "wal_frames_stale": 0, "deleted_markers_in_main": "all"},
    "S02": {"wal_frames_current": ">0", "deleted_markers_in_main": 0, "deleted_markers_in_wal_current": "all"},
    # (main file / current frames can keep a stale duplicate of a row that a page split left behind:
    # secure_delete zeroes the cell it deletes, not older copies of it - reported, not required to be 0)
    "S03": {"wal_frames_stale": ">0", "deleted_markers_in_wal_stale": "all"},
    "S04": {"wal_bytes": 0},
    "S05": {"wal_bytes": 0, "freelist_pages_hdr": ">0"},
    "S06a": {"wal_frames_current": ">0", "deleted_markers_in_main": "all"},
    "S06b": {"wal_bytes": 0, "freelist_pages_hdr": ">0"},
    "S07a": {"wal_frames_current": ">0", "deleted_markers_in_main": "all"},
    "S07b": {"wal_bytes": 0},
    "S08": {"wal_bytes": 0},
    "S09a": {"wal_bytes": 0},
    "S09b": {"wal_frames_current": ">0", "deleted_markers_in_main": "all", "deleted_markers_in_wal_current": 0},
    "S10a": {"wal_bytes": 0, "freelist_pages_hdr": 0},
    "S10b": {"wal_bytes": 0, "freelist_pages_hdr": 0, "deleted_markers_anywhere": 0},
    "S13a": {"wal_frames_stale": ">0", "deleted_markers_in_wal_stale": "all"},
    "S13b": {"wal_bytes": 0},
    "S14": {"wal_frames_stale": ">0", "deleted_markers_only_in_wal": ">0"},
    "S12": {"wal_bytes": 0, "journal_bytes": 0},
    # (a leaf page that SQLite frees without ever writing its changed image is not journalled either:
    # its rows stay intact in the main file instead, so "all" cannot be required of the journal)
    "S12b": {"wal_bytes": 0, "journal_bytes": ">0", "deleted_markers_in_journal": ">0"},
    "S12c": {"wal_bytes": 0, "journal_bytes": ">0", "deleted_markers_in_journal": ">0"},
}


def check_construction(sid: str, phys: Dict, n_deleted: int):
    for key, want in EXPECT.get(sid, {}).items():
        got = phys[key]
        ok = got > 0 if want == ">0" else got == (n_deleted if want == "all" else want)
        if not ok:
            raise AssertionError("scenario %s was not constructed as described: %s=%r, expected %r (%r)"
                                 % (sid, key, got, want, phys))


# S11 = page-size sweep: these scenarios are repeated at every extra page size.
PAGE_SIZE_SWEEP = ["S01", "S03", "S04", "S05", "S06a", "S06b", "S08", "S13b"]
DEFAULT_PAGE_SIZE = 4096
EXTRA_PAGE_SIZES = [1024, 65536]


# --- scoring ----------------------------------------------------------------------
CONFIDENCES = ("high", "medium", "low")
BASE_ORIGINS = ("wal-frame", "main-file", "freelist", "freeblock", "index", "journal")


def source_of(row) -> str:
    """Where the bytes came from: wal-current, wal-stale, main-file, freelist or freeblock.

    The carver's origin may carry a suffix (-unverified / -partial); the suffix decides the confidence
    label, not the source.  A record carved from the free space of a WAL frame has origin 'freeblock'
    and is counted under 'freeblock'."""
    base = next((b for b in BASE_ORIGINS if row.origin == b or row.origin.startswith(b + "-")), row.origin)
    if base == "index":
        return "index"                   # entries of an index b-tree, whatever file they were read from
    if base == "wal-frame":
        return "wal-stale" if "stale generation" in row.location else "wal-current"
    return base


def physical_facts(db_path: str, truth: Truth) -> Dict:
    """Independent of the carver: where do the unique markers of deleted rows still exist?"""
    with open(db_path, "rb") as fh:
        main = fh.read()
    hdr = read_header(main)
    wal = b""
    if os.path.exists(db_path + "-wal"):
        with open(db_path + "-wal", "rb") as fh:
            wal = fh.read()
    journal = b""
    if os.path.exists(db_path + "-journal"):
        with open(db_path + "-journal", "rb") as fh:
            journal = fh.read()
    _, frames = read_wal(db_path + "-wal")
    cur = b"".join(f.data for f in frames if f.generation == "current")
    stale = b"".join(f.data for f in frames if f.generation == "stale")

    def present(blob):
        return sum(1 for pk in truth.deleted if any(m in blob for m in truth.marker[pk]))

    in_main, in_cur, in_stale, anywhere = present(main), present(cur), present(stale), present(main + wal + journal)
    return {"page_size": hdr.page_size, "main_bytes": len(main), "wal_bytes": len(wal),
            "wal_frames_current": sum(1 for f in frames if f.generation == "current"),
            "wal_frames_stale": sum(1 for f in frames if f.generation == "stale"),
            "freelist_pages_hdr": hdr.freelist_count,
            "deleted_markers_in_main": in_main, "deleted_markers_in_wal_current": in_cur,
            "deleted_markers_in_wal_stale": in_stale, "deleted_markers_anywhere": anywhere,
            "journal_bytes": len(journal), "deleted_markers_in_journal": present(journal),
            "deleted_markers_only_in_wal": sum(1 for pk in truth.deleted
                                               if any(m in wal for m in truth.marker[pk])
                                               and not any(m in main for m in truth.marker[pk]))}


_IMPL = {"RecordCarver": RecordCarver, "open_copy": open_copy, "file": None, "carve_kwargs": {}}


def set_carve_options(**kwargs):
    """Extra keyword arguments for RecordCarver.carve() (e.g. include_indexes=False), to measure what
    one technique contributes.  parsers/messaging.py calls carve() without any of them."""
    _IMPL["carve_kwargs"] = dict(kwargs)


def use_carver_file(path: Optional[str]):
    """Benchmark another copy of sqlite_forensics.py (e.g. an older revision) instead of the installed one."""
    if not path:
        _IMPL.update(RecordCarver=RecordCarver, open_copy=open_copy, file=None)
        return
    import importlib.util
    name = "_carver_under_test"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod                  # dataclasses need the module registered
    spec.loader.exec_module(mod)
    _IMPL.update(RecordCarver=mod.RecordCarver, open_copy=mod.open_copy, file=os.path.abspath(path))


def run_carver(db_path: str):
    """Exactly the call sequence of parsers/messaging.py."""
    with _IMPL["open_copy"](db_path) as con:
        live = {}
        for r in con.execute("select * from conversation_message"):
            vals = tuple(bytes(v) if isinstance(v, memoryview) else v for v in tuple(r))
            live[(vals[0], vals[1])] = vals
        carver = _IMPL["RecordCarver"](db_path)
        carved = carver.carve(con, tables=MESSAGING_TABLES, **_IMPL["carve_kwargs"])
    return carver, carved, live


def _text_of(content) -> Optional[str]:
    return proto.get_text(proto.decode(content) or [], (4, 4, 2, 1))


def messaging_view(carver: RecordCarver, carved, live: Dict[tuple, tuple]):
    """Mirror of the selection logic in parsers/messaging.py (lines 'recovered messages' .. 'choose
    representatives'): one 'deleted' message per key that is not live, 'earlier-version' entries for
    live keys whose text differs."""
    cols = carver.tables[TABLE].columns
    by_pk = defaultdict(list)
    stats = Counter()
    for c in carved:
        if c.table != TABLE:
            stats["other_table_rows"] += 1
            continue
        vals = dict(zip(cols, c.values))
        if not _valid_msg(vals):
            stats["carved_invalid"] += 1
            if c.origin.startswith("index"):
                stats["index_key_only_not_shown"] += 1
            continue
        by_pk[(vals["client_conversation_id"], vals["client_message_id"])].append((c, vals))
    reported = []
    for pk, versions in by_pk.items():
        versions.sort(key=lambda cv: (ORIGIN_RANK.get(cv[0].origin, 9), cv[0].location))
        if pk not in live:
            c, vals = versions[0]
            reported.append(("deleted", pk, c, tuple(vals[k] for k in cols)))
        else:
            live_txt = _text_of(live[pk][I_CONTENT])
            seen = set()
            for c, vals in versions:
                dec_txt = _text_of(vals["message_content"])
                sig = (dec_txt, vals.get("is_saved"), vals.get("message_state_type"))
                if sig in seen:
                    continue
                seen.add(sig)
                if dec_txt != live_txt and (dec_txt or live_txt):
                    reported.append(("earlier-version", pk, c, tuple(vals[k] for k in cols)))
                else:
                    stats["superseded_metadata_only"] += 1
    return reported, stats


def score(carver: RecordCarver, carved, live: Dict[tuple, tuple], truth: Truth) -> Dict:
    assert live == truth.live, "generator ground truth and the database disagree"
    sup_truth = truth.superseded
    n_sup_versions = sum(len(v) for v in sup_truth.values())

    # ---- carver level: every row carve() returned for conversation_message ----
    rows = Counter()                      # (source, confidence, verdict) -> n
    exact_pks = defaultdict(set)          # confidence -> deleted keys recovered exactly
    exact_pks_src = defaultdict(set)      # source -> deleted keys recovered exactly
    partial_pks = set()
    sup_found = set()
    key_pks = defaultdict(set)            # confidence -> deleted keys evidenced by an index entry
    corroborated = set()                  # deleted keys whose exact table row also has an index entry
    examples = defaultdict(list)
    for c in carved:
        conf = carver.confidence(c.origin)
        src = source_of(c)
        if c.table != TABLE:
            verdict = "false_positive_other_table"   # nothing is ever deleted from the other tables
        elif src == "index":
            # key-only row from the primary-key index: (conversation id, message id) + rowid
            vals = tuple(c.values)
            pk = (vals[0], vals[1])
            if (c.status == "deleted" and pk in truth.deleted and c.rowid == truth.rowid[pk]
                    and all(v is None for v in vals[2:])):
                verdict = "key_only"
                key_pks[conf].add(pk)
            else:
                verdict = "key_false"
        else:
            vals = tuple(c.values)
            pk = (vals[0], vals[1])
            hist = truth.versions.get(pk, [])
            is_exact = vals in hist
            if c.status not in ("deleted", "superseded"):
                verdict = "status_" + c.status   # e.g. 'unknown': never expected for a table with a declared key
            elif pk in truth.deleted:
                if c.status == "deleted":
                    verdict = "exact" if is_exact else "partial"
                else:
                    verdict = "misclassified_deleted_as_superseded"
            elif pk in truth.live:
                if is_exact and vals != truth.live[pk]:
                    verdict = "superseded_ok" if c.status == "superseded" else "misclassified_superseded_as_deleted"
                elif c.status == "deleted":
                    verdict = "false_positive"
                else:
                    verdict = "false_superseded"     # damaged copy of a live row shown as an earlier version
            else:
                verdict = "false_positive" if c.status == "deleted" else "false_superseded"
            if verdict == "partial":
                want = truth.versions[pk][0]
                sus = set(getattr(c, "suspect_columns", ()) or ())
                if any(vals[k] != want[k] and k not in sus for k in range(len(want))):
                    rows[(src, conf, "partial_unflagged_column")] += 1
            if verdict == "exact":
                exact_pks[conf].add(pk)
                exact_pks_src[src].add(pk)
                if getattr(c, "corroboration", None):
                    corroborated.add(pk)
            elif verdict == "partial":
                partial_pks.add(pk)
            elif verdict == "superseded_ok":
                sup_found.add((pk, vals))
        rows[(src, conf, verdict)] += 1
        if verdict not in ("exact", "superseded_ok", "key_only") and len(examples[verdict]) < 3:
            examples[verdict].append({"location": c.location, "status": c.status, "origin": c.origin})

    def tot(verdicts, conf=None, src=None):
        return sum(n for (s, cf, v), n in rows.items()
                   if v in verdicts and (conf is None or cf == conf) and (src is None or s == src))

    FP = ("false_positive", "false_positive_other_table", "false_superseded", "key_false")
    MIS = ("misclassified_superseded_as_deleted", "misclassified_deleted_as_superseded")
    n_del = len(truth.deleted)
    all_exact = set().union(*exact_pks.values()) if exact_pks else set()
    all_key = set().union(*key_pks.values()) if key_pks else set()

    def prec(conf):
        good = tot(("exact",), conf)
        bad = tot(("partial", "false_positive", "false_positive_other_table",
                   "misclassified_superseded_as_deleted"), conf)
        return round(good / (good + bad), 4) if good + bad else None

    by_conf = {}
    for conf in CONFIDENCES:
        by_conf[conf] = {"exact_rows": tot(("exact",), conf), "partial_rows": tot(("partial",), conf),
                         "false_positive_rows": tot(FP, conf), "misclassified_rows": tot(MIS, conf),
                         "superseded_ok_rows": tot(("superseded_ok",), conf),
                         "key_only_rows": tot(("key_only",), conf),
                         "deleted_keys_exact": len(exact_pks[conf]),
                         "recall": round(len(exact_pks[conf]) / n_del, 4) if n_del else None,
                         "precision_deleted": prec(conf)}
    by_source = {}
    for src in sorted({s for (s, _, _) in rows}):
        by_source[src] = {"exact_rows": tot(("exact",), src=src), "partial_rows": tot(("partial",), src=src),
                          "false_positive_rows": tot(FP, src=src), "misclassified_rows": tot(MIS, src=src),
                          "superseded_ok_rows": tot(("superseded_ok",), src=src),
                          "key_only_rows": tot(("key_only",), src=src),
                          "deleted_keys_exact": len(exact_pks_src[src]),
                          "recall": round(len(exact_pks_src[src]) / n_del, 4) if n_del else None}

    # ---- message level: what parsers/messaging.py would put in the case ----
    reported, mstats = messaging_view(carver, carved, live)
    m = Counter()
    m_conf = Counter()
    for kind, pk, c, vals in reported:
        conf = carver.confidence(c.origin)
        if kind == "deleted":
            if pk in truth.deleted:
                v = "deleted_exact" if vals in truth.versions[pk] else "deleted_partial"
            else:
                v = "deleted_false_positive"
        else:
            v = "earlier_ok" if (pk in truth.live and vals in truth.versions[pk] and vals != truth.live[pk]) \
                else "earlier_false"
        m[v] += 1
        m_conf[(conf, v)] += 1
    n_msg_deleted = m["deleted_exact"] + m["deleted_partial"] + m["deleted_false_positive"]
    messages = {"reported_deleted": n_msg_deleted, "deleted_exact": m["deleted_exact"],
                "deleted_partial": m["deleted_partial"], "deleted_false_positive": m["deleted_false_positive"],
                "earlier_version_ok": m["earlier_ok"], "earlier_version_false": m["earlier_false"],
                "recall": round(m["deleted_exact"] / n_del, 4) if n_del else None,
                "precision": round(m["deleted_exact"] / n_msg_deleted, 4) if n_msg_deleted else None,
                "by_confidence": {conf: {v: m_conf[(conf, v)] for v in
                                         ("deleted_exact", "deleted_partial", "deleted_false_positive",
                                          "earlier_ok", "earlier_false")} for conf in CONFIDENCES},
                "carved_invalid": mstats["carved_invalid"],
                "index_key_only_not_shown": mstats["index_key_only_not_shown"],
                "superseded_metadata_only": mstats["superseded_metadata_only"]}

    return {"truth": {"live": len(truth.live), "deleted": n_del, "superseded_versions": n_sup_versions,
                      "deleted_overflow_rows": sum(1 for pk in truth.deleted if truth.kind[pk] == "long")},
            "carver": {"rows_returned": len(carved),
                       "deleted_keys_exact": len(all_exact),
                       "deleted_keys_partial_only": len(partial_pks - all_exact),
                       "recall": round(len(all_exact) / n_del, 4) if n_del else None,
                       # index b-tree evidence
                       "deleted_keys_index_only": len(all_key - all_exact - partial_pks),
                       "deleted_keys_any_evidence": len(all_exact | partial_pks | all_key),
                       "evidence_recall": round(len(all_exact | partial_pks | all_key) / n_del, 4) if n_del else None,
                       "exact_keys_corroborated_by_index": len(corroborated),
                       "key_only_rows": tot(("key_only",)),
                       # truncated rows in which a wrong / missing value is NOT listed in suspect_columns
                       "partial_rows_with_unflagged_column": tot(("partial_unflagged_column",)),
                       "exact_rows": tot(("exact",)), "partial_rows": tot(("partial",)),
                       "false_positive_rows": tot(FP), "misclassified_rows": tot(MIS),
                       "superseded_versions_found": len(sup_found),
                       "superseded_recall": round(len(sup_found) / n_sup_versions, 4) if n_sup_versions else None,
                       "by_confidence": by_conf, "by_source": by_source,
                       "verdict_rows": {"%s|%s|%s" % k: n for k, n in sorted(rows.items())},
                       "examples": dict(examples)},
            "messages": messages}


def run_scenario(sid: str, n: int, page_size: int, seed: int, keep: Optional[str] = None) -> Dict:
    title, builder = SCENARIOS[sid]
    tmp = tempfile.mkdtemp(prefix="carverbench_")
    try:
        ev = os.path.join(keep, "%s_ps%d" % (sid, page_size)) if keep else os.path.join(tmp, "evidence")
        if keep and os.path.isdir(ev):
            shutil.rmtree(ev)
        path, truth, recipe = builder(os.path.join(tmp, "work"), ev, n, page_size, seed)
        phys = physical_facts(path, truth)
        assert phys["page_size"] == page_size, phys
        check_construction(sid, phys, len(truth.deleted))
        t0 = time.perf_counter()
        carver, carved, live = run_carver(path)
        dt = time.perf_counter() - t0
        res = score(carver, carved, live, truth)
        res.update({"id": sid, "title": title, "page_size": page_size, "n": n, "seed": seed, "recipe": recipe,
                    "physical": phys, "carve_seconds": round(dt, 3)})
        return res
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def perf_case(rows: int, txns: int, seed: int = 7, page_size: int = 4096) -> Dict:
    """Carve time on a database of realistic size: `rows` messages checkpointed into the main file,
    then `txns` small transactions (3 deletes, 2 edits, 5 inserts each) left in the WAL."""
    tmp = tempfile.mkdtemp(prefix="carverperf_")
    try:
        d = Db(os.path.join(tmp, "work"), page_size, seed)
        pks = d.insert(rows, batch=500)
        d.checkpoint("TRUNCATE")
        rng = random.Random(seed)
        for _ in range(txns):
            live = rng.sample(pks, 8)
            live = [pk for pk in live if pk in d.t.live and d.t.kind[pk] != "long"]
            d.delete(live[:3])
            if live[3:5]:
                d.edit_content(live[3:5])
            pks += d.insert(5, batch=0)
        path = d.snapshot(os.path.join(tmp, "evidence"))
        d.close()
        phys = physical_facts(path, d.t)
        w0, c0 = time.perf_counter(), time.process_time()
        carver, carved, live_rows = run_carver(path)
        wall, cpu = time.perf_counter() - w0, time.process_time() - c0
        res = score(carver, carved, live_rows, d.t)
        return {"rows": rows, "txns": txns, "main_bytes": phys["main_bytes"], "wal_bytes": phys["wal_bytes"],
                "wal_frames": phys["wal_frames_current"], "carve_wall_s": round(wall, 1), "carve_cpu_s": round(cpu, 1),
                "rows_returned": len(carved), "deleted": len(d.t.deleted), "recall": res["carver"]["recall"],
                "recall_high": res["carver"]["by_confidence"]["high"]["recall"],
                "false_rows": res["carver"]["false_positive_rows"], "carver_file": _IMPL["file"],
                "python": platform.python_version(), "sqlite_library": sqlite3.sqlite_version}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def plan(only: Optional[Sequence[str]] = None, page_sizes: Optional[Sequence[int]] = None) -> List[Tuple[str, int]]:
    out = [(sid, DEFAULT_PAGE_SIZE) for sid in SCENARIOS]
    for ps in (EXTRA_PAGE_SIZES if page_sizes is None else page_sizes):
        if ps != DEFAULT_PAGE_SIZE:
            out += [(sid, ps) for sid in PAGE_SIZE_SWEEP]
    if only:
        out = [(sid, ps) for sid, ps in out if sid in only]
    return out


def run_all(n: int = 600, seed: int = 20240601, only=None, page_sizes=None, keep=None, progress=None) -> Dict:
    results = []
    for sid, ps in plan(only, page_sizes):
        if progress:
            progress("%s page_size=%d ..." % (sid, ps))
        results.append(run_scenario(sid, n, ps, seed, keep))
    return {"python": platform.python_version(), "sqlite_library": sqlite3.sqlite_version,
            "platform": platform.platform(), "n": n, "seed": seed, "carver_file": _IMPL["file"],
            "carve_options": dict(_IMPL["carve_kwargs"]),
            "results": results}


# --- presentation -------------------------------------------------------------------
def _pct(x) -> str:
    return "-" if x is None else "%.1f%%" % (100 * x)


def format_table(report: Dict) -> str:
    L = []
    L.append("Carver benchmark - Python %s, SQLite library %s, N=%d rows per database, seed=%d"
             % (report["python"], report["sqlite_library"], report["n"], report["seed"]))
    if report.get("carver_file"):
        L.append("Carver under test: %s" % report["carver_file"])
    if report.get("carve_options"):
        L.append("carve() options: %s" % report["carve_options"])
    L.append("")
    L.append("Table 1 - recovered messages as parsers/messaging.py would report them (one per deleted key)")
    h = ("%-5s %-35s %6s %4s %7s | %5s %5s %5s %5s | %7s %7s | %5s %6s | %7s %7s"
         % ("id", "scenario", "page", "del", "residue", "exact", "trunc", "wrong", "false", "recall", "prec",
            "ev.ok", "ev.bad", "keyonly", "evid"))
    L.append(h)
    L.append("-" * len(h))
    for r in report["results"]:
        m, t, p, cv = r["messages"], r["truth"], r["physical"], r["carver"]
        low_part = m["by_confidence"]["low"]["deleted_partial"]
        L.append("%-5s %-35s %6d %4d %7d | %5d %5d %5d %5d | %7s %7s | %5d %6d | %7d %7s"
                 % (r["id"], r["title"][:35], r["page_size"], t["deleted"], p["deleted_markers_anywhere"],
                    m["deleted_exact"], low_part, m["deleted_partial"] - low_part, m["deleted_false_positive"],
                    _pct(m["recall"]), _pct(m["precision"]), m["earlier_version_ok"], m["earlier_version_false"],
                    cv["deleted_keys_index_only"], _pct(cv["evidence_recall"])))
    L.append("")
    L.append("  del = rows really deleted; residue = deleted rows whose unique marker bytes still exist in the captured")
    L.append("  files; exact = deleted messages reported with all 13 values exact; trunc = reported at LOW confidence with")
    L.append("  the trailing columns cut off (what is shown is correct); wrong = reported above low confidence with a wrong")
    L.append("  value; false = reported deleted but never deleted; recall = exact / del; prec = exact / reported;")
    L.append("  ev.ok / ev.bad = 'earlier-version' entries that are / are not a real earlier version; keyonly = deleted rows")
    L.append("  for which the carver returns only the key from the primary-key index (the messaging stage does not show")
    L.append("  these today); evid = deleted rows with any correct evidence (exact, truncated or key-only) / del.")
    L.append("")
    L.append("Table 2 - carver rows by confidence label (RecordCarver.confidence), all rows carve() returned")
    h = "%-5s %6s %5s |" % ("id", "page", "del")
    for conf in CONFIDENCES:
        h += " %-6s %5s %4s %5s %4s %6s %4s %7s %7s |" % (conf.upper(), "exact", "part", "false", "misc", "sup.ok", "key", "recall", "prec")
    L.append(h)
    L.append("-" * len(h))
    for r in report["results"]:
        line = "%-5s %6d %5d |" % (r["id"], r["page_size"], r["truth"]["deleted"])
        for conf in CONFIDENCES:
            b = r["carver"]["by_confidence"][conf]
            line += " %-6s %5d %4d %5d %4d %6d %4d %7s %7s |" % (
                "", b["exact_rows"], b["partial_rows"], b["false_positive_rows"], b["misclassified_rows"],
                b["superseded_ok_rows"], b["key_only_rows"], _pct(b["recall"]), _pct(b["precision_deleted"]))
        L.append(line)
    L.append("")
    L.append("  exact / part = rows of really deleted keys with all values exact / with missing or wrong values; false = rows")
    L.append("  that are not a version of any row that existed, or of a row never deleted; misc = deleted/superseded mix-ups;")
    L.append("  sup.ok = correct earlier versions; key = correct key-only rows from the index; recall = distinct deleted keys")
    L.append("  recovered with exact content at that confidence / del; prec = exact / (exact + part + false + misc-as-deleted).")
    L.append("")
    L.append("Table 3 - carver rows by source (distinct deleted keys recovered exactly | partial rows | false rows)")
    srcs = ["wal-current", "wal-stale", "main-file", "freelist", "freeblock", "journal", "index"]
    extra = sorted({s for r in report["results"] for s in r["carver"]["by_source"]} - set(srcs))
    srcs += extra
    h = "%-5s %6s %5s | " % ("id", "page", "del") + " | ".join("%-17s" % s for s in srcs) + " | sup found/truth"
    L.append(h)
    L.append("-" * len(h))
    for r in report["results"]:
        cells = []
        for s in srcs:
            b = r["carver"]["by_source"].get(s)
            if b and s == "index":
                cells.append("%-17s" % ("key %d | %d" % (b["key_only_rows"], b["false_positive_rows"])))
            else:
                cells.append("%-17s" % ("%d | %d | %d" % (b["deleted_keys_exact"], b["partial_rows"],
                                                         b["false_positive_rows"]) if b else "."))
        L.append("%-5s %6d %5d | " % (r["id"], r["page_size"], r["truth"]["deleted"]) + " | ".join(cells)
                 + " | %d/%d" % (r["carver"]["superseded_versions_found"], r["truth"]["superseded_versions"]))
    L.append("")
    L.append("  index column: correct key-only rows | false rows.  Exact table rows that an index entry corroborates:")
    L.append("  " + ", ".join("%s@%d %d/%d" % (r["id"], r["page_size"], r["carver"]["exact_keys_corroborated_by_index"],
                                              r["carver"]["deleted_keys_exact"]) for r in report["results"]))
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--n", type=int, default=600, help="rows inserted per database (default 600)")
    ap.add_argument("--seed", type=int, default=20240601)
    ap.add_argument("--only", help="comma separated scenario ids, e.g. S04,S05")
    ap.add_argument("--page-sizes", help="extra page sizes for the sweep (default 1024,65536); '' for none")
    ap.add_argument("--json", action="store_true", help="print the full result as JSON instead of tables")
    ap.add_argument("--keep", help="directory in which to keep the generated evidence files")
    ap.add_argument("--carver", metavar="FILE", help="benchmark this copy of sqlite_forensics.py instead of "
                    "snapinsight/sqlite_forensics.py (A/B against an older revision)")
    ap.add_argument("--no-indexes", action="store_true", help="carve(include_indexes=False): table b-trees only")
    ap.add_argument("--no-freeblocks", action="store_true", help="carve(include_freeblocks=False): intact cells only")
    ap.add_argument("--perf", metavar="ROWS,TXNS", help="time one carve of a large database instead of the "
                    "scenarios, e.g. 30000,450 (about 15 MB main file + 9 MB WAL)")
    a = ap.parse_args(argv)
    only = [s.strip() for s in a.only.split(",")] if a.only else None
    if only:
        bad = [s for s in only if s not in SCENARIOS]
        if bad:
            ap.error("unknown scenario(s): %s" % ", ".join(bad))
    use_carver_file(a.carver)
    opts = {}
    if a.no_indexes:
        opts["include_indexes"] = False
    if a.no_freeblocks:
        opts["include_freeblocks"] = False
    set_carve_options(**opts)
    if a.perf:
        r, t = (int(x) for x in a.perf.split(","))
        print(json.dumps(perf_case(r, t, a.seed), indent=1))
        return 0
    sizes = None if a.page_sizes is None else [int(x) for x in a.page_sizes.split(",") if x.strip()]
    report = run_all(a.n, a.seed, only, sizes, a.keep,
                     progress=None if a.json else (lambda s: print(s, file=sys.stderr, flush=True)))
    if a.json:
        json.dump(report, sys.stdout, indent=1, sort_keys=True)
        print()
    else:
        print(format_table(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
