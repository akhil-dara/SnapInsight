"""The case database: one normalized SQLite file per case.

Evidence is never modified; everything the tool derives lives here, each row
carrying a ``source`` string (``relpath:table:rowid`` or similar) so any
finding can be traced back to the exact bytes it came from.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Sequence

from . import proto

SCHEMA = r"""
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS custody(
  seq INTEGER PRIMARY KEY, ts TEXT, action TEXT, detail TEXT, prev_hash TEXT, hash TEXT);
CREATE TABLE IF NOT EXISTS evidence_files(
  relpath TEXT PRIMARY KEY, size INTEGER, sha256 TEXT, md5 TEXT, magic TEXT,
  category TEXT, parsed_by TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS users(
  user_id TEXT PRIMARY KEY, username TEXT, display_name TEXT, is_owner INTEGER DEFAULT 0,
  friend_status TEXT, friend_link_type INTEGER, added_ts INTEGER, added_me_ts INTEGER,
  streak_len INTEGER, streak_exp INTEGER, best_friend INTEGER, birthday TEXT,
  bitmoji_avatar_id TEXT, phone TEXT, extra TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS conversations(
  conv_id TEXT PRIMARY KEY, title TEXT, kind TEXT, participants TEXT, created_ts INTEGER,
  feed_ts INTEGER, first_msg_ts INTEGER, last_msg_ts INTEGER, message_count INTEGER DEFAULT 0,
  recovered_count INTEGER DEFAULT 0, media_count INTEGER DEFAULT 0, saved_count INTEGER DEFAULT 0,
  streak_count INTEGER, streak_exp INTEGER, last_expired_streak INTEGER, retention TEXT,
  pinned_ts INTEGER, tombstoned_ts INTEGER, extra TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY, conv_id TEXT, client_message_id INTEGER, server_message_id INTEGER,
  sender_id TEXT, created_ts INTEGER, read_ts INTEGER, content_type INTEGER, type_code TEXT,
  kind TEXT, text TEXT, summary TEXT, is_saved INTEGER, saved_by TEXT, seen_by TEXT,
  released_by TEXT, other_lists TEXT, reactions TEXT, quoted_server_id INTEGER,
  quoted_status INTEGER, bundle_id TEXT, bundle_index INTEGER, bundle_size INTEGER,
  state TEXT, release_policy TEXT, encryption TEXT, media_count INTEGER DEFAULT 0,
  origin TEXT, recovery_status TEXT, confidence TEXT, location TEXT, details TEXT,
  raw BLOB, source TEXT, captured_ts INTEGER);
CREATE INDEX IF NOT EXISTS ix_msg_conv ON messages(conv_id, created_ts);
CREATE INDEX IF NOT EXISTS ix_msg_sender ON messages(sender_id);
CREATE INDEX IF NOT EXISTS ix_msg_ts ON messages(created_ts);
CREATE TABLE IF NOT EXISTS message_media(
  id INTEGER PRIMARY KEY, message_id INTEGER, idx INTEGER, media_id TEXT, url TEXT,
  key_b64 TEXT, iv_b64 TEXT, width INTEGER, height INTEGER, file_relpath TEXT, file_type TEXT,
  file_sha256 TEXT, file_size INTEGER, cache_key TEXT, link_basis TEXT, media_type TEXT);
CREATE INDEX IF NOT EXISTS ix_mm_msg ON message_media(message_id);
CREATE INDEX IF NOT EXISTS ix_mm_media ON message_media(media_id);
CREATE TABLE IF NOT EXISTS media_files(
  relpath TEXT PRIMARY KEY, size INTEGER, sha256 TEXT, type TEXT, area TEXT, cache_key TEXT,
  context TEXT, external_key TEXT, linked_kind TEXT, linked_id TEXT, message_id INTEGER,
  first_seen_ts INTEGER, last_read_ts INTEGER, deleted_ts INTEGER, fragment INTEGER DEFAULT 0,
  width INTEGER, height INTEGER, extra TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS memory_files(
  relpath TEXT PRIMARY KEY, role TEXT, size INTEGER, kind TEXT, width INTEGER, height INTEGER,
  snap_id TEXT, object_id TEXT, basis TEXT, how TEXT, candidates INTEGER, could_be TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, ts INTEGER, kind TEXT, category TEXT, title TEXT, detail TEXT,
  actor TEXT, conv_id TEXT, ref TEXT, source TEXT);
CREATE INDEX IF NOT EXISTS ix_ev_ts ON events(ts);
CREATE TABLE IF NOT EXISTS locations(
  id INTEGER PRIMARY KEY, ts INTEGER, lat REAL, lon REAL, accuracy REAL, kind TEXT,
  label TEXT, ref TEXT, confidence TEXT, source TEXT, place TEXT);
CREATE TABLE IF NOT EXISTS recovered(
  id INTEGER PRIMARY KEY, db TEXT, tbl TEXT, status TEXT, origin TEXT, location TEXT,
  confidence TEXT, rowid_ INTEGER, preview TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS calls(
  call_id TEXT PRIMARY KEY, conv_id TEXT, peer_id TEXT, is_group INTEGER DEFAULT 0, start_ts INTEGER,
  end_ts INTEGER, duration_s INTEGER, direction TEXT, media TEXT, result TEXT, viewed INTEGER,
  status TEXT, origin TEXT, confidence TEXT, copies INTEGER, consistent INTEGER, raw TEXT,
  all_sources TEXT, source TEXT);
CREATE INDEX IF NOT EXISTS ix_calls_ts ON calls(start_ts);
CREATE TABLE IF NOT EXISTS user_pictures(
  id INTEGER PRIMARY KEY, user_id TEXT, kind TEXT, relpath TEXT, file_type TEXT, size INTEGER,
  sha256 TEXT, cache_key TEXT, external_key TEXT, created_ts INTEGER, deleted_ts INTEGER,
  expires_ts INTEGER, on_disk INTEGER DEFAULT 0, link_basis TEXT, source TEXT);
CREATE INDEX IF NOT EXISTS ix_up_user ON user_pictures(user_id);
CREATE TABLE IF NOT EXISTS user_facts(
  id INTEGER PRIMARY KEY, user_id TEXT, grp TEXT, field TEXT, label TEXT, raw TEXT,
  display TEXT, basis TEXT, note TEXT, source TEXT);
CREATE INDEX IF NOT EXISTS ix_uf_user ON user_facts(user_id);
CREATE TABLE IF NOT EXISTS vault_records(
  id INTEGER PRIMARY KEY, state TEXT, hashed_passcode TEXT, master_key TEXT, master_key_iv TEXT, cost INTEGER,
  copies INTEGER, source TEXT, locations TEXT, passcode TEXT, search TEXT);
CREATE TABLE IF NOT EXISTS memory_media(
  id INTEGER PRIMARY KEY, snap_id TEXT, role TEXT, object_id TEXT, url TEXT, key_b64 TEXT, iv_b64 TEXT,
  key_basis TEXT, is_private INTEGER DEFAULT 0, marked_deleted INTEGER DEFAULT 0, size INTEGER, format TEXT,
  captured_ts INTEGER, source TEXT);
CREATE INDEX IF NOT EXISTS ix_memmedia_snap ON memory_media(snap_id);
CREATE INDEX IF NOT EXISTS ix_memmedia_object ON memory_media(object_id);
CREATE TABLE IF NOT EXISTS artifact_catalog(
  name TEXT PRIMARY KEY, title TEXT, category TEXT, description TEXT, source TEXT,
  rows INTEGER, columns TEXT, basis TEXT, sort_col TEXT);
"""


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def jdump(v) -> Optional[str]:
    if v is None:
        return None
    return json.dumps(v, ensure_ascii=False, default=_json_default)


def _json_default(o):
    if isinstance(o, (bytes, bytearray, memoryview)):
        b = bytes(o)
        try:
            s = b.decode("utf-8")
            if proto.readable(s):
                return s
        except UnicodeDecodeError:
            pass
        return "hex:" + b[:256].hex() + ("…" if len(b) > 256 else "")
    if isinstance(o, set):
        return sorted(o)
    return str(o)


_SAFE = re.compile(r"[^a-z0-9_]+")


CUSTODY_ANCHOR = "custody-anchor.log"


def qident(name) -> str:
    """An SQL identifier taken from evidence, quoted so no character in it can end the name."""
    return '"' + str(name).replace('"', '""') + '"'


def import_history_of(db) -> Dict[str, Any]:
    """When and with which version the case was first imported and last processed, from any open connection.

    Reads the meta keys ``first_ingested_utc``, ``last_processed_utc``, ``first_ingest_version`` and
    ``last_processed_version``; for a case made before they existed it falls back to the custody log
    (earliest entry / the case-created entries) and to ``ingest_finished`` / ``tool_version``.
    """
    meta = dict(db.execute("select key, value from meta"))
    rows = db.execute("select ts, action, detail from custody order by seq").fetchall()

    def version_of(row):
        try:
            return json.loads(row[2]).get("version")
        except (ValueError, AttributeError, TypeError):
            return None
    created = [r for r in rows if r[1] == "case-created"]
    return {
        "first_ingested_utc": meta.get("first_ingested_utc") or (rows[0][0] if rows else None),
        "last_processed_utc": meta.get("last_processed_utc") or meta.get("ingest_finished"),
        "first_ingest_version": meta.get("first_ingest_version") or (version_of(created[0]) if created else None),
        "last_processed_version": meta.get("last_processed_version") or meta.get("tool_version"),
        "times_processed": sum(1 for r in rows if r[1] in ("case-created", "case-reprocessed")),
    }


def read_anchor_file(path: str):
    """[(entry number, hash), ...] from an anchor file, or None when there is no readable file."""
    if not os.path.isfile(path):
        return None
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) == 4 and parts[0].isdigit():
                    out.append((int(parts[0]), parts[3]))
    except OSError:
        return None
    restart = max((i for i, (n, _) in enumerate(out) if n == 1), default=0)   # a case rebuilt in place starts again at 1
    return out[restart:]


def anchor_status_of(db, anchor_path: str) -> Dict[str, Any]:
    """Compare the custody log in ``db`` (any open connection, read-only is fine) with the anchor file.

    state    "matches"  the anchor exists and every line in it equals the entry of the same number in the database
             "missing"  there is no anchor file (a case made before it existed, or the file was removed)
             "mismatch" the anchor holds a line the database no longer agrees with, or more lines than the database has
    entries  entries in the database        anchored  lines in the anchor (0 when missing)
    head     hash of the last entry         created_by_backfill  the anchor was built later from the existing chain
    """
    rows = db.execute("select action, hash from custody order by seq").fetchall()
    entries = len(rows)
    head = rows[-1][1] if rows else "0" * 64
    by_backfill = any(a == "custody-anchor-created" for a, _ in rows)
    lines = read_anchor_file(anchor_path) or None          # a file with no usable line anchors nothing
    out = {"state": "missing", "entries": entries, "anchored": 0, "head": head, "created_by_backfill": by_backfill}
    if lines is None:
        out["sentence"] = ("There is no custody anchor file beside this case, so the log can only be checked against itself: "
                           "it is internally consistent, but a rewrite of the whole log could not be detected. "
                           "One is created from the existing entries the next time the log is written to.")
        return out
    out["anchored"] = len(lines)
    ok = len(lines) <= entries and all(1 <= n <= entries and rows[n - 1][1] == h for n, h in lines)
    out["state"] = "matches" if ok else "mismatch"
    if ok:
        out["sentence"] = (f"The custody log matches the anchor file kept beside the case ({len(lines)} of {entries} entries anchored)."
                           + (" The anchor was created later from the existing log, so changes made before that cannot be detected."
                              if by_backfill else ""))
    else:
        out["sentence"] = ("The custody log does NOT match the anchor file kept beside the case: entries were removed, "
                           "changed or rewritten after they were anchored.")
    return out


class Case:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path, timeout=60)       # another job may be writing to the case
        self.db.executescript(SCHEMA)
        # columns added after 1.0: keep older case files usable
        have = {r[1] for r in self.db.execute("pragma table_info(users)")}
        for col, typ in (("avatar_relpath", "TEXT"), ("birthday_month", "INTEGER"), ("birthday_day", "INTEGER")):
            if col not in have:
                self.db.execute(f"alter table users add column {col} {typ}")
        if "place" not in {r[1] for r in self.db.execute("pragma table_info(locations)")}:
            self.db.execute("alter table locations add column place TEXT")       # the name the evidence gives a point
        if "captured_ts" not in {r[1] for r in self.db.execute("pragma table_info(messages)")}:
            self.db.execute("alter table messages add column captured_ts INTEGER")   # a snap's capture time (1.3)
        if "media_type" not in {r[1] for r in self.db.execute("pragma table_info(message_media)")}:
            self.db.execute("alter table message_media add column media_type TEXT")  # photo / video / audio ... (1.3)
        self.db.execute("create index if not exists ix_msg_captured on messages(captured_ts)")
        self.db.execute("create index if not exists ix_msg_ts on messages(created_ts)")

    # ------------------------------------------------------------------ meta
    def set_meta(self, key: str, value: Any):
        self.db.execute("insert or replace into meta values(?,?)",
                        (key, value if isinstance(value, str) else jdump(value)))

    def get_meta(self, key: str, default=None):
        r = self.db.execute("select value from meta where key=?", (key,)).fetchone()
        return r[0] if r else default

    # --------------------------------------------------------------- custody
    def custody(self, action: str, detail: Any = ""):
        """Append-only, hash-chained log (each entry hashes the previous).

        A case made before the anchor file existed has entries but no anchor: the first time anything is
        logged, the anchor is back-filled from the chain as it stands (and that is itself logged)."""
        if not self._anchoring and not read_anchor_file(self.anchor_path):
            self._backfill_anchor()
        d = detail if isinstance(detail, str) else jdump(detail)
        # Two jobs may log at the same moment (an export ending while a download runs).  Reading the last hash and
        # appending the new entry happen under one write lock, or both entries would follow the same one.
        self.db.commit()
        self.db.execute("begin immediate")
        try:
            prev = self.db.execute("select hash from custody order by seq desc limit 1").fetchone()
            prev_h = prev[0] if prev else "0" * 64
            ts = now_iso()
            h = hashlib.sha256(f"{prev_h}|{ts}|{action}|{d}".encode("utf-8")).hexdigest()
            self.db.execute("insert into custody(ts,action,detail,prev_hash,hash) values(?,?,?,?,?)",
                            (ts, action, d, prev_h, h))
            n = self.db.execute("select count(*) from custody").fetchone()[0]
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        # The anchor: one numbered line per entry, appended outside the case database.  Written after the commit, so it
        # never names an entry that does not exist; the lock only keeps two writers from appending at the same moment.
        try:
            self.db.execute("begin immediate")
            with open(self.anchor_path, "a", encoding="utf-8") as fh:
                fh.write(f"{n}\t{ts}\t{action}\t{h}\n")
        except (OSError, sqlite3.Error):
            pass
        finally:
            self.db.rollback()

    _anchoring = False

    def _backfill_anchor(self):
        """Write one anchor line per existing entry, then log that the anchor was created.  Only an intact chain is
        anchored: a chain that already disagrees with itself must not be given a clean anchor."""
        rows = self.db.execute("select seq,ts,action,hash from custody order by seq").fetchall()
        if not rows or not self._chain_intact():
            return
        try:
            with open(self.anchor_path, "w", encoding="utf-8") as fh:
                for n, (_seq, ts, action, h) in enumerate(rows, 1):
                    fh.write(f"{n}\t{ts}\t{action}\t{h}\n")
        except OSError:
            return
        self._anchoring = True
        try:
            self.custody("custody-anchor-created", {
                "from_existing_entries": len(rows),
                "note": "anchors the log as it stood; earlier changes cannot be detected"})
        finally:
            self._anchoring = False

    def _chain_intact(self) -> bool:
        prev_h = "0" * 64
        for ts, action, d, ph, h in self.db.execute("select ts,action,detail,prev_hash,hash from custody order by seq"):
            if ph != prev_h or hashlib.sha256(f"{ph}|{ts}|{action}|{d}".encode("utf-8")).hexdigest() != h:
                return False
            prev_h = h
        return True

    def anchor_status(self) -> Dict[str, Any]:
        """How the custody log stands against the anchor file kept beside the case (see ``anchor_status_of``)."""
        return anchor_status_of(self.db, self.anchor_path)

    def import_history(self) -> Dict[str, Any]:
        """First import and last processing of this case (see ``import_history_of``)."""
        return import_history_of(self.db)

    @property
    def anchor_path(self) -> str:
        return os.path.join(os.path.dirname(os.path.abspath(self.path)), CUSTODY_ANCHOR)

    def custody_head(self):
        """(number of entries, hash of the last entry): write these down to pin the log as it stands now."""
        r = self.db.execute("select count(*), (select hash from custody order by seq desc limit 1) from custody").fetchone()
        return r[0], r[1] or "0" * 64

    def verify_custody(self) -> bool:
        """The chain is intact, and it agrees with the anchor file kept beside the case (when there is one):
        an entry cut from the end, or a chain recomputed from the start, no longer matches what was appended there."""
        prev_h = "0" * 64
        chain = []
        for ts, action, d, ph, h in self.db.execute(
                "select ts,action,detail,prev_hash,hash from custody order by seq"):
            if ph != prev_h:
                return False
            if hashlib.sha256(f"{ph}|{ts}|{action}|{d}".encode("utf-8")).hexdigest() != h:
                return False
            chain.append(h)
            prev_h = h
        anchor = self.read_anchor()
        if anchor is None:
            return True
        if len(anchor) > len(chain):
            return False
        return all(chain[n - 1] == h for n, h in anchor)

    def read_anchor(self):
        """[(entry number, hash), ...] from the anchor file, or None for a case made before it existed."""
        return read_anchor_file(self.anchor_path)

    # ------------------------------------------------------- generic artifacts
    def add_artifact(self, name: str, title: str, category: str, rows: List[Dict],
                     description: str = "", source: str = "", basis: str = "",
                     sort_col: Optional[str] = None, columns: Optional[Sequence[str]] = None):
        """Store any list of dicts as a browsable table ``a_<name>``."""
        name = _SAFE.sub("_", name.lower()).strip("_")
        tbl = "a_" + name
        cols: List[str] = list(columns or [])
        for r in rows:
            for k in r.keys():
                if k not in cols:
                    cols.append(k)
        if not cols:
            cols = ["note"]
        if "_source" in cols:
            cols = [c for c in cols if c != "_source"] + ["_source"]
        self.db.execute(f'drop table if exists "{tbl}"')
        self.db.execute(f'create table "{tbl}"(' + ",".join(qident(c) for c in cols) + ")")
        def cell(v):
            if v is None or isinstance(v, (int, float, str)):
                return v
            if isinstance(v, (bytes, bytearray, memoryview)):
                return _json_default(v)
            return jdump(v)
        self.db.executemany(
            f'insert into "{tbl}" values(' + ",".join("?" * len(cols)) + ")",
            [[cell(r.get(c)) for c in cols] for r in rows])
        self.db.execute("insert or replace into artifact_catalog values(?,?,?,?,?,?,?,?,?)",
                        (name, title, category, description, source, len(rows), jdump(cols), basis, sort_col))
        self.db.commit()
        return tbl

    def commit(self):
        self.db.commit()

    def close(self):
        self.db.commit()
        self.db.close()
