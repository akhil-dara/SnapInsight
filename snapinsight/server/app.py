"""Local web UI server (Python standard library only).

* Binds to 127.0.0.1 only.  No outbound network access is ever made.
* The case database is opened read-only (``mode=ro``).
* Evidence files are served only if their relpath is listed in the case's
  ``evidence_files`` table (no path traversal), read with ``open(..., 'rb')``,
  and their SHA-256 can be re-verified on demand.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

from .. import __version__, enums, proto, recovered_groups, sensitive
from .provenance import Resolver
from ..remote import RemoteStore

STATIC = os.path.join(os.path.dirname(__file__), "static")
MIME = {"jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif",
        "mp4": "video/mp4", "heic": "image/heic", "mp3": "audio/mpeg", "ogg": "audio/ogg",
        "webm": "video/webm", "json": "application/json", "xml": "text/plain; charset=utf-8"}


def _sort_name(name) -> tuple:
    """Where a name belongs in a list: letters with accents beside the plain ones, people without a name at the end."""
    text = unicodedata.normalize("NFKD", name or "")
    return (not text, "".join(c for c in text if not unicodedata.combining(c)).casefold(), text)


def zone_rules(text) -> List[Tuple[int, int]]:
    """A time zone as [(from this moment in Unix ms, minutes east of UTC), …], oldest first.

    The page writes it as "minutes@from,minutes@from,…" because a zone's offset changes during the year; a single number is
    one fixed offset.  Anything else means UTC.
    """
    try:
        rules = sorted((int(at or 0), int(minutes)) for minutes, _, at in (x.partition("@") for x in str(text or "0").split(",")))
    except ValueError:
        return [(0, 0)]
    return rules if len(rules) <= 500 and all(abs(m) <= 1440 for _t, m in rules) else [(0, 0)]


def local_ms(col: str, rules: List[Tuple[int, int]]) -> str:
    """SQL for the wall-clock time of ``col`` (Unix ms) in that zone."""
    if len(rules) == 1:
        return f"({col} + {rules[0][1] * 60000})"
    steps = " ".join(f"when {col} >= {t} then {m * 60000}" for t, m in reversed(rules[1:]))
    return f"({col} + case {steps} else {rules[0][1] * 60000} end)"


class Api:
    def __init__(self, case_path: str, warm: bool = False):
        self.case_path = case_path
        self.local = threading.local()
        self.case_dir = os.path.dirname(os.path.abspath(case_path))
        self.thumb_dir = os.path.join(self.case_dir, "thumbs")
        os.makedirs(self.thumb_dir, exist_ok=True)
        c = self.db()
        self.root = self.meta("evidence_root")
        self.owner = self.meta("owner_user_id")
        self._names = None
        self._xref: Dict[str, List] = {}
        self._slim_lock = threading.Lock()
        self._heavy = threading.RLock()      # one computation of the cached summaries at a time
        self._slim_keeper = None
        self.remote = RemoteStore(self.case_dir)
        self._job: Dict[str, Any] = {"running": False}      # the download run (remote.py), as the pages show it
        self._job_stop = False
        self._job_thread: Optional[threading.Thread] = None
        self.prov = Resolver(self)
        self.token = secrets.token_hex(16)
        self.ann_path = os.path.join(self.case_dir, "annotations.db")
        a = sqlite3.connect(self.ann_path)
        a.execute("""create table if not exists tags(id integer primary key, target_type text, target_id text,
                     label text, note text, created_utc text, updated_utc text, unique(target_type, target_id))""")
        a.commit()
        a.close()
        if warm:
            threading.Thread(target=self._warm, daemon=True, name="snapinsight-warm").start()

    def _warm(self):
        """Compute the summaries the first screens need while the window is still opening."""
        try:
            self.slim()
            self.conversations({})       # the chat list and what a first chat needs: shared-media map, bundles, opens
            self._broadcast()
            self.account_links()
            self._opens()
            self.overview({})
            self.traces({})
            self._places()           # groups every coordinate and names it from the offline town list
        except Exception:      # a failed warm-up only means the first page computes it itself
            pass
        finally:
            c = getattr(self.local, "c", None)
            if c is not None:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
                self.local.c = None
                self.local.slim = False

    # ------------------------------------------------------------------ util
    def db(self) -> sqlite3.Connection:
        c = getattr(self.local, "c", None)
        if c is None:
            c = sqlite3.connect(f"file:{urllib.parse.quote(self.case_path)}?mode=ro", uri=True,
                                check_same_thread=False)
            c.row_factory = sqlite3.Row
            self.local.c = c
        return c

    def slim(self) -> sqlite3.Connection:
        """This thread's connection with ``mem.msg`` attached: a narrow in-memory copy of the
        messages table (no payloads) with one 0/1 column per focused list, so counts and
        charts do not have to scan megabytes of protobuf.  Built once per server start."""
        c = self.db()
        if getattr(self.local, "slim", False):
            return c
        name = f"file:si_slim_{self.token}?mode=memory&cache=shared"
        with self._slim_lock:
            if self._slim_keeper is None:
                k = sqlite3.connect(name, uri=True, check_same_thread=False)
                k.execute(f"attach database 'file:{urllib.parse.quote(self.case_path)}?mode=ro' as c")
                tabs = {r[0] for r in k.execute("select name from c.sqlite_master where type='table'")}
                mcols = {r[1] for r in k.execute("pragma c.table_info(messages)")}
                usable = lambda key: key != "inmemories" or ("a_memories" in tabs and "captured_ts" in mcols)   # older cases
                flags = ", ".join(f"({cond if usable(key) else '0'}) as v_{key}" for key, (cond, _t) in self.MSG_VIEWS.items())
                k.execute(f"""create table msg as select id, conv_id, sender_id, created_ts, kind, content_type, recovery_status,
                              is_saved, media_count, server_message_id, quoted_server_id, origin, confidence, state,
                              {flags} from c.messages""")
                k.execute("create index ix_slim_srv on msg(conv_id, server_message_id)")
                k.execute("create index ix_slim_ts on msg(created_ts)")
                k.execute("create index ix_slim_conv on msg(conv_id)")
                k.execute("create index ix_slim_sender on msg(sender_id)")
                k.commit()
                k.execute("detach database c")
                self._slim_keeper = k
        c.execute(f"attach database '{name}' as mem")
        c.execute("pragma read_uncommitted=1")
        self.local.slim = True
        return c

    def _lens_names(self) -> Dict[str, str]:
        """Lens ID -> name, from the device's own lens tables (only lenses this device has seen)."""
        if getattr(self, "_lens", None) is None:
            names: Dict[str, str] = {}
            if self._has("a_lens_usage"):
                try:
                    for r in self.db().execute("select lens_id, max(lens_name) from a_lens_usage where lens_name is not null group by 1"):
                        names[str(r[0])] = r[1]
                except sqlite3.Error:
                    pass
            self._lens = names
        return self._lens

    def _enrich(self, d):
        """Resolve user ids and lens ids inside a message's decoded details, in place."""
        if not isinstance(d, dict):
            return d
        if d.get("lens_ids"):
            names = self._lens_names()
            d["lenses"] = [{"id": i, "name": names.get(str(i))} for i in d["lens_ids"]]
        g = d.get("group_created")
        if g:
            g["creator_who"] = self.who(g["creator"]) if g.get("creator") else None
            g["members_who"] = [self.who(u) for u in g.get("members") or []]
        if d.get("save") and d["save"].get("user"):
            d["save"]["user_who"] = self.who(d["save"]["user"])
        if d.get("status_type") == "MESSAGE_ERASE" and d.get("user"):
            d["user_who"] = self.who(d["user"])
        sh = d.get("share")
        if isinstance(sh, dict):
            for k in ("author", "poster", "user"):
                if sh.get(k):
                    sh[k + "_who"] = self.who(sh[k])
        return d

    @staticmethod
    def _stem(s: Optional[str]) -> str:
        import re as _re
        return _re.sub(r"[^a-z]", "", (s or "").lower())

    def account_links(self) -> Dict[str, List[Dict[str, Any]]]:
        """Accounts that are probably the same person: an account the owner's friend list marks removed or deleted,
        and another account with the same birthday and a matching name that appears after the old one went quiet.
        A suggestion for the examiner (INFER), never a merge: the phone does not record that two accounts are one person."""
        if getattr(self, "_acl", None) is not None:
            return self._acl
        cols = """user_id, username, display_name, friend_status, friend_link_type, added_ts, birthday,
                  birthday_month, birthday_day, extra"""
        # only removed accounts and the accounts sharing their birthday are read: a few rows, not the whole friend list
        olds = self.q(f"select {cols} from users where friend_link_type=3 and user_id<>coalesce(?, '')", (self.owner,))
        days = {(o["birthday_month"], o["birthday_day"]) for o in olds if o["birthday_month"] and o["birthday_day"]}
        by_bday: Dict[Tuple, List[Dict]] = {}
        if days:
            for u in self.q("""select user_id, username, display_name, friend_status, friend_link_type, added_ts, birthday,
                               birthday_month, birthday_day from users where birthday_month is not null and user_id<>coalesce(?, '')""", (self.owner,)):
                if (u["birthday_month"], u["birthday_day"]) in days:
                    by_bday.setdefault((u["birthday_month"], u["birthday_day"]), []).append(u)
        out: Dict[str, List[Dict[str, Any]]] = {}
        for old in olds:
            ox = self._j(old["extra"]) or {}
            lm = self.db().execute("select max(created_ts) from messages where sender_id=?", (old["user_id"],)).fetchone()[0]
            quiet = max(lm or 0, ox.get("friend_score_updated") or 0)
            cands = by_bday.get((old["birthday_month"], old["birthday_day"]), [])
            for new in cands:
                if new["user_id"] == old["user_id"] or new["friend_link_type"] == 3:
                    continue
                os_, ns = self._stem(old["username"]), self._stem(new["username"])
                name_user = bool(os_) and bool(ns) and (os_ == ns or ((os_.startswith(ns) or ns.startswith(os_)) and min(len(os_), len(ns)) >= 5))
                f_old = self._stem((old["display_name"] or "").split(" ")[0]); f_new = self._stem((new["display_name"] or "").split(" ")[0])
                name_disp = bool(f_old) and f_old == f_new
                if not (name_user or name_disp):
                    continue
                nx = self._j((self.q("select extra from users where user_id=?", (new["user_id"],)) or [{}])[0].get("extra")) or {}
                ev = [f"Same birthday ({old['birthday'] or ''})".strip()]
                if name_user:
                    ev.append(f"Usernames match apart from digits and symbols (@{old['username']} / @{new['username']})")
                if name_disp:
                    ev.append(f"Same first name ({(new['display_name'] or '').split(' ')[0]})")
                if nx.get("birthday") and nx.get("birthday") == ox.get("birthday"):
                    ev[0] = "Same stored birthday value (" + (old["birthday"] or "") + ")"
                after = bool(new["added_ts"] and quiet and new["added_ts"] > quiet)
                if after:
                    days = (new["added_ts"] - quiet) / 86400000
                    ev.append(f"Added as a friend {days:.0f} days after the old account's last activity")
                strength = "strong" if name_user and after else "possible"
                rec = {"old": old["user_id"], "new": new["user_id"], "evidence": ev, "strength": strength, "basis": "INFER",
                       "old_last_activity": quiet or None, "new_added": new["added_ts"],
                       "source": ["databases/main.db Friend (birthday, username, addedTimestamp, friendLinkType)", "databases/arroyo.db messages (last message time)"]}
                out.setdefault(old["user_id"], []).append(rec)
                out.setdefault(new["user_id"], []).append(rec)
        self._acl = out
        return out

    def _account_view(self, uid: str) -> Optional[Dict[str, Any]]:
        """What happened to one account, as far as the phone shows, plus linked accounts."""
        u = self.q("select friend_link_type, friend_status from users where user_id=?", (uid,))
        if not u:
            return None
        links = [dict(x, old_who=self.who(x["old"]), new_who=self.who(x["new"])) for x in self.account_links().get(uid, [])]
        removed = u[0]["friend_link_type"] == 3
        if not removed and not links:
            return None
        return {"removed": removed, "status": u[0]["friend_status"], "links": links,
                "status_note": "friendLinkType 3: the account was removed from the owner's friends, or deleted. The phone does not say which." if removed else None}

    def meta(self, k, default=None):
        r = self.db().execute("select value from meta where key=?", (k,)).fetchone()
        return r[0] if r else default

    def q(self, sql, args=()):
        return [dict(r) for r in self.db().execute(sql, args)]

    def names(self) -> Dict[str, Dict]:
        if self._names is None:
            cols = {r[1] for r in self.db().execute("pragma table_info(users)")}
            av = "avatar_relpath" if "avatar_relpath" in cols else "null as avatar_relpath"
            self._names = {r["user_id"]: r for r in self.q(
                f"select user_id, username, display_name, is_owner, friend_status, bitmoji_avatar_id, {av} from users")}
        return self._names

    def who(self, uid: Optional[str]) -> Dict:
        if not uid:
            return {"id": None, "name": "Unknown"}
        u = self.names().get(uid)
        if not u:
            return {"id": uid, "name": uid[:8] + "…", "unresolved": True, "owner": uid == self.owner}
        return {"id": uid, "name": u["display_name"] or u["username"] or uid[:8],
                "username": u["username"], "owner": bool(u["is_owner"]) or uid == self.owner,
                "status": u["friend_status"], "avatar": u.get("avatar_relpath")}

    @staticmethod
    def _j(v):
        if v is None:
            return None
        try:
            return json.loads(v)
        except (TypeError, ValueError):
            return v

    # --------------------------------------------------------------- endpoints
    def overview(self, p):
        if getattr(self, "_ov", None) is None:  # the case database is read-only: compute once
            self._ov = self._overview()
        return self._ov

    def _overview(self):
        m = {r["key"]: r["value"] for r in self.q("select key, value from meta")}
        counts = {}
        for t in ("messages", "conversations", "users", "media_files", "message_media", "events",
                  "locations", "recovered", "evidence_files"):
            try:
                counts[t] = self.db().execute(f"select count(*) from {t}").fetchone()[0]
            except sqlite3.Error:
                counts[t] = 0
        try:        # the recovered rows that are about the account holder; the rest is app state and downloaded content
            counts["recovered_account"] = recovered_groups.account_rows(self.q("select db, tbl, count(*) n from recovered group by 1,2"))
        except sqlite3.Error:
            counts["recovered_account"] = 0
        msg = self._sq("""select sum(recovery_status='live') live, sum(recovery_status='deleted') deleted,
                          sum(recovery_status='earlier-version') versions, sum(kind='snap') snaps,
                          sum(kind='snap' and recovery_status<>'live') snaps_rec, sum(kind='text' and recovery_status<>'live') texts_rec,
                          sum(kind='text') texts, sum(is_saved=1) saved, sum(kind='voice_note') voice_notes,
                          min(nullif(created_ts,0)) first_ts, max(created_ts) last_ts from mem.msg""")[0]
        by_kind = self._sq("select kind, recovery_status, count(*) n from mem.msg group by 1,2 order by 3 desc")
        days = self._sq("""select date(created_ts/1000,'unixepoch') d, count(*) n,
                           sum(recovery_status='deleted') rec from mem.msg where created_ts>0 group by 1""")
        top = self.q("""select c.conv_id, c.title, c.kind, c.participants, c.message_count, c.recovered_count,
                        c.last_msg_ts from conversations c order by c.message_count + c.recovered_count desc limit 8""")
        for t in top:
            t["display"] = self.conv_title(t)
        owner = self.who(self.owner)
        acct = self.q("select * from a_account_summary") if self._has("a_account_summary") else []
        cats = self.q("select category, count(*) n, sum(size) bytes from evidence_files group by 1 order by 3 desc")
        stages = self._j(m.get("stage_results")) or {}
        dtz = None
        if self._has("a_memories"):
            try:  # the zone the phone itself wrote next to each saved snap
                r = self.db().execute("""select time_zone_id, count(*) n from a_memories where time_zone_id like '%/%'
                                         group by 1 order by 2 desc limit 1""").fetchone()
                dtz = r[0] if r else None
            except sqlite3.Error:
                dtz = None
        extra = {}
        for key, sql in (("calls", "select count(*) from calls"), ("pictures", "select count(*) from user_pictures where on_disk=1"),
                         ("people_with_picture", "select count(avatar_relpath) from users"),
                         ("friends", "select count(*) from users where friend_status='Friend (mutual)'"),
                         ("groups", "select count(*) from conversations where kind='Group'"),
                         ("reactions", "select sum(v_reactions) from mem.msg"), ("replies", "select sum(v_replies) from mem.msg"),
                         ("status_events", "select sum(v_status) from mem.msg"), ("captures", "select sum(v_captures) from mem.msg"),
                         ("replayed", "select sum(v_replayed) from mem.msg"), ("links", "select sum(v_links) from mem.msg"),
                         ("media_on_device", "select count(*) from message_media where file_relpath is not null"),
                         ("media_refs", "select count(*) from message_media"),
                         ("memories", "select rows from artifact_catalog where name='memories'"),
                         ("stories", "select rows from artifact_catalog where name='stories'"),
                         ("notifications", "select rows from artifact_catalog where name='notifications'")):
            try:
                r = self.slim().execute(sql).fetchone()
                extra[key] = (r[0] if r else 0) or 0
            except sqlite3.Error:
                extra[key] = 0
        try:
            archive = json.loads(m.get("evidence_source") or "null")
        except ValueError:
            archive = None
        from .. import __version__ as app_version
        return {"device_timezone": dtz, "extra": extra, "archive": archive, "app_version": app_version, "meta": {k: m.get(k) for k in ("tool_version", "evidence_root", "evidence_seal_sha256",
                                                "evidence_file_count", "evidence_total_bytes",
                                                "ingest_started", "ingest_finished", "owner_user_id")},
                "history": __import__("snapinsight.case", fromlist=["import_history_of"]).import_history_of(self.db()),
                "owner": owner, "account": acct, "counts": counts, "messages": msg, "by_kind": by_kind,
                "days": days, "top_conversations": top, "categories": cats,
                "stages": {k: {"ok": v.get("ok"), "seconds": v.get("seconds"), "error": v.get("error")}
                           for k, v in stages.items()},
                "artifacts": self.q("select name, title, category, rows from artifact_catalog order by category, title")}

    def _cols(self, table: str) -> set:
        try:
            return {r[1] for r in self.db().execute(f'pragma table_info("{table}")')}
        except sqlite3.Error:
            return set()

    def _has(self, t):
        return bool(self.db().execute("select 1 from sqlite_master where name=?", (t,)).fetchone())

    def conv_title(self, c) -> str:
        if c.get("title"):
            return c["title"]
        parts = self._j(c.get("participants")) or []
        others = [self.who(u)["name"] for u in parts if u != self.owner]
        if not others:
            cid = c.get("conv_id") or ""
            if isinstance(cid, (bytes, bytearray)):
                cid = cid.hex()
            return "Conversation " + str(cid)[:8]
        return ", ".join(others[:4]) + (f" +{len(others) - 4}" if len(others) > 4 else "")

    def conversations(self, p):
        q = (p.get("q") or "").strip().lower()
        flt = p.get("filter") or "all"
        rows = self.q("""select conv_id, title, kind, participants, created_ts, feed_ts, first_msg_ts, last_msg_ts,
                         message_count, recovered_count, media_count, saved_count, streak_count, last_expired_streak,
                         pinned_ts, tombstoned_ts from conversations""")
        out = []
        for r in rows:
            r["pinned"] = r.get("pinned_ts") is not None      # set means pinned (the app's own schema comment)
            r["display"] = self.conv_title(r)
            r["participants"] = [self.who(u) for u in (self._j(r["participants"]) or [])]
            if q and q not in r["display"].lower() and not any(q in (x.get("username") or "").lower() for x in r["participants"]):
                continue
            if flt == "groups" and r["kind"] != "Group":
                continue
            if flt == "recovered" and not r["recovered_count"]:
                continue
            if flt == "empty" and (r["message_count"] or r["recovered_count"]):
                continue
            if flt == "unopened" and not (self._opens().get(r["conv_id"]) or {}).get("recv_snaps_pending_live"):
                continue
            if flt != "empty" and not (r["message_count"] or r["recovered_count"]) and not q:
                r["_empty"] = True
            last = self.db().execute("""select kind, text, summary, sender_id, recovery_status from messages
                                        where conv_id=? order by created_ts desc limit 1""", (r["conv_id"],)).fetchone()
            r["last"] = dict(last) if last else None
            op = self._opens().get(r["conv_id"]) or {}
            r["unopened"] = op.get("recv_snaps_pending_live", 0)
            r["oldest_unopened"] = op.get("oldest_pending")
            if r["last"]:
                r["last"]["sender"] = self.who(r["last"]["sender_id"])
            out.append(r)
        out.sort(key=lambda r: (r.get("_empty", False), -(r["last_msg_ts"] or r["feed_ts"] or 0)))
        return {"conversations": out, "owner": self.owner}

    def streak_history(self, cid: str, current: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Streak lines of one chat and the restores they prove (see snapinsight/streaks.py)."""
        from .. import streaks
        rows = self.q("""select id, created_ts, details from messages where conv_id=? and kind='status'
                         and details like '%"STREAK"%' order by created_ts""", (cid,))
        started, ended = 0, []
        for r in rows:
            d = self._j(r["details"]) or {}
            if d.get("streak_event") == 1:
                started += 1
            elif d.get("streak_event") == 2 and d.get("streak_count"):
                ended.append((r["created_ts"], int(d["streak_count"]), r["id"]))
        if not hasattr(self, "_asof"):
            self._asof = self.db().execute("select max(created_ts) from messages").fetchone()[0]
        res = streaks.restores(ended, (int(current), self._asof) if current and self._asof else None)
        if not rows and not res:
            return None
        return {"started": started, "ended": len(ended), "restores": res,
                "source": "arroyo.db status lines (payload 4.4.8.21) and feed_entry.streak_count",
                "note": "Snapchat writes a line when a streak starts and when it ends, never when it is restored."}

    def messages(self, p):
        cid = p.get("conv")
        args: List[Any] = [cid]
        where = "conv_id=?"
        if p.get("hide_recovered") == "1":
            where += " and recovery_status='live'"
        if p.get("kind"):
            where += " and kind=?"
            args.append(p["kind"])
        if p.get("q"):
            where += " and (text like ? or summary like ?)"
            args += [f"%{p['q']}%"] * 2
        rows = self.q(f"""select id, client_message_id, server_message_id, sender_id, created_ts, read_ts, content_type,
                         type_code, kind, text, summary, is_saved, saved_by, seen_by, released_by, other_lists, reactions,
                         quoted_server_id, bundle_id, bundle_index, bundle_size, state, media_count, origin,
                         recovery_status, confidence, details, source from messages where {where}
                         order by created_ts, client_message_id""", args)
        media = {}
        ids = [r["id"] for r in rows]
        for i in range(0, len(ids), 900):
            chunk = ids[i:i + 900]
            mt = "media_type" if self._has_col("message_media", "media_type") else "null as media_type"
            for m in self.q(f"""select message_id, idx, media_id, width, height, file_relpath, file_type, file_size, {mt}
                                from message_media where message_id in ({','.join('?' * len(chunk))})""", chunk):
                media.setdefault(m["message_id"], []).append(m)
        self._attach_remote([m for lst in media.values() for m in lst])
        by_server = {r["server_message_id"]: r for r in rows if r["server_message_id"]}
        bc = self._broadcast()
        have: Dict[str, set] = {}
        for r in rows:                          # which parts of each recording this conversation holds
            if (r.get("bundle_size") or 0) > 1:
                r["bundle_key"] = self._bundle_of(r, media.get(r["id"]))
                if r["bundle_key"]:
                    if not r.get("bundle_id"):
                        r["bundle_id_inferred"] = True
                    have.setdefault(r["bundle_key"], set()).add(r.get("bundle_index") or 0)
        for r in rows:
            if r.get("bundle_key") and len(have[r["bundle_key"]]) < (r.get("bundle_size") or 0):
                r["parts_elsewhere"] = self._parts_elsewhere(cid, r["bundle_key"], have[r["bundle_key"]], r["bundle_size"])
            r["sender"] = self.who(r["sender_id"])
            for k in ("saved_by", "seen_by", "released_by", "other_lists", "reactions", "details"):
                r[k] = self._j(r[k])
            self._enrich(r["details"])
            r["media"] = media.get(r["id"], [])
            n_to = max((bc.get(m.get("media_id"), 1) for m in r["media"]), default=1)
            if n_to > 1:
                r["sent_to"] = n_to                              # the same media item is in this many conversations
            for k in ("saved_by", "seen_by", "released_by"):      # names, so the chat can say who without a second request
                r[k + "_who"] = [self.who(u) for u in (r[k] or [])]
            ol = r["other_lists"] or {}
            r["replayed_who"] = [self.who(u) for u in ol.get("replayed_by", [])]
            if r["reactions"]:
                for x in r["reactions"]:
                    x["who"] = self.who(x.get("user"))
            if r["quoted_server_id"] and r["quoted_server_id"] in by_server:
                qm = by_server[r["quoted_server_id"]]
                r["quoted"] = {"id": qm["id"], "text": qm["text"] or qm["summary"] or qm["kind"],
                               "sender": self.who(qm["sender_id"])["name"]}
        parts_n = len(self._j((self.q("select participants from conversations where conv_id=?", (cid,)) or [{}])[0].get("participants")) or [])
        for r in rows:
            if (r.get("read_ts") or 0) > 0:
                mine = r["sender_id"] == self.owner
                r["opened"] = {"ts": r["read_ts"], "lag_s": max(0, (r["read_ts"] - (r["created_ts"] or r["read_ts"])) // 1000),
                               "by": ("someone" if parts_n > 2 else "them") if mine else "owner"}
        conv = self.q("select * from conversations where conv_id=?", (cid,))
        c = conv[0] if conv else {}
        if c:
            c["opens"] = self._opens().get(cid) or {}
            pp = [u for u in (self._j(c.get("participants")) or []) if u != self.owner]
            if len(pp) == 1:
                c["account"] = self._account_view(pp[0])
            c["streak_history"] = self.streak_history(cid, c.get("streak_count"))
        if c:
            c["display"] = self.conv_title(c)
            c["participants"] = [self.who(u) for u in (self._j(c["participants"]) or [])]
            c["extra"] = self._j(c.get("extra"))
            c["retention"] = self._j(c.get("retention"))
            c["feed_state"] = self._feed_state(c)
        return {"conversation": c, "messages": rows, "owner": self.owner}

    # The app's NotificationPreference enum (com/snapchat/client/messaging), in declaration order (APK).
    NOTIFICATION_PREFERENCE = {0: "ALL_MESSAGES", 1: "SILENT", 2: "MENTION_ONLY"}

    def _feed_state(self, c) -> Dict[str, Any]:
        """What the chat's feed record (arroyo.db feed_entry) says now, and what earlier or deleted copies of it said.
        Field meanings are the app's own schema comments ("if set, the feed entry is pinned to the feed") (SCHEMA)."""
        feed = ((c.get("extra") or {}).get("feed")) or {}
        st: Dict[str, Any] = {"source": "databases/arroyo.db:feed_entry"}
        pin = c.get("pinned_ts")
        if pin is not None:
            st["pinned"] = {"value": pin, "is_time": isinstance(pin, (int, float)) and pin > 1e12}
        if feed.get("clear_conversation_timestamp_ms"):
            st["cleared_ts"] = feed["clear_conversation_timestamp_ms"]
        for key, name in (("chat_notification_preference", "chat_notifications"), ("calling_notification_preference", "call_notifications")):
            v = feed.get(key)
            if v:
                st[name] = self.NOTIFICATION_PREFERENCE.get(v, f"value {v}")
        for key, name in (("temporary_chat_mute_expiration_deadline_millis", "chat_muted_until"),
                          ("temporary_calling_mute_expiration_deadline_millis", "calls_muted_until"),
                          ("conversation_hidden_internally_timestamp_ms", "hidden_ts")):
            if feed.get(key):
                st[name] = feed[key]
        if feed.get("is_locked"):
            st["locked"] = True
        if feed.get("is_streak_frozen"):
            st["streak_frozen"] = True
        hist = []
        for x in self.q("select status, location, data from recovered where tbl='feed_entry' and data like ?", (f'%{c["conv_id"]}%',)):
            v = self._j(x["data"]) or {}
            if v.get("client_conversation_id") != c["conv_id"]:
                continue
            when = v.get("display_timestamp") or v.get("last_updated_timestamp")
            src = "databases/arroyo.db:" + (x["location"] or "")
            if v.get("pinned_timestamp_ms") is not None:
                hist.append({"what": "pinned", "value": v["pinned_timestamp_ms"], "record_ts": when, "status": x["status"], "source": src})
            if v.get("clear_conversation_timestamp_ms") and v["clear_conversation_timestamp_ms"] != st.get("cleared_ts"):
                hist.append({"what": "cleared", "value": v["clear_conversation_timestamp_ms"], "record_ts": when, "status": x["status"], "source": src})
            pref = v.get("chat_notification_preference")
            if isinstance(pref, int) and pref:
                hist.append({"what": "chat_notifications", "value": self.NOTIFICATION_PREFERENCE.get(pref, f"value {pref}"), "record_ts": when,
                             "status": x["status"], "source": src})
        hist.sort(key=lambda h: h.get("record_ts") or 0)
        st["history"] = hist
        return st


    def message(self, p):
        r = self.q("select * from messages where id=?", (int(p["id"]),))
        if not r:
            return {"error": "not found"}
        r = r[0]
        raw = r.pop("raw")
        r["protobuf"] = proto.to_tree(proto.decode(raw)) if raw else None
        r["raw_size"] = len(raw) if raw else 0
        r["raw_hex"] = raw[:4096].hex() if raw else None
        for k in ("saved_by", "seen_by", "released_by", "other_lists", "reactions", "details"):
            r[k] = self._j(r[k])
        self._enrich(r["details"])
        r["sender"] = self.who(r["sender_id"])
        for k in ("saved_by", "seen_by", "released_by"):
            if r[k]:
                r[k] = [self.who(u) for u in r[k]]
        if r["other_lists"]:
            r["other_lists"] = {k: [self.who(u) for u in v] for k, v in r["other_lists"].items()}
        for x in r["reactions"] or []:
            x["who"] = self.who(x.get("user"))
        r["media"] = self.q("select * from message_media where message_id=?", (r["id"],))
        self._attach_remote(r["media"], full=True)
        from ..remote import server_time_reading
        for md in r["media"]:                     # the server's own upload time next to the phone's message time
            rem = md.get("remote") or {}
            if rem.get("status") == "recovered":
                # one stored object serves every message that sent the same media: saved in any of them counts
                saved_any = self.db().execute(
                    """select 1 from message_media x join messages m2 on m2.id=x.message_id where x.media_id=?
                       and (m2.is_saved=1 or (m2.saved_by is not null and m2.saved_by not in ('', '[]'))) limit 1""",
                    (md.get("media_id"),)).fetchone() is not None
                rem["server_time"] = server_time_reading(rem.get("server_last_modified"), r.get("created_ts"),
                                                         saved=bool(saved_any or r.get("is_saved") or r.get("saved_by")))
        r["tag"] = self.tag_of("message", r["id"])
        r["versions"] = self.q("""select id, origin, recovery_status, text, location, source from messages
                                  where conv_id=? and client_message_id=? and id<>?""",
                               (r["conv_id"], r["client_message_id"], r["id"]))
        # The same media item in other conversations: one snap sent to several people at once.
        mids = [m["media_id"] for m in r["media"] if m.get("media_id")]
        r["also_in"] = []
        if mids:
            marks = ",".join("?" * len(mids))
            for o in self.q(f"""select m.id, m.conv_id, m.created_ts, m.recovery_status, m.read_ts, m.is_saved from message_media mm
                                join messages m on m.id=mm.message_id where mm.media_id in ({marks}) and m.conv_id<>?
                                group by m.conv_id order by m.created_ts""", mids + [r["conv_id"]]):
                c = self.q("select conv_id, title, kind, participants from conversations where conv_id=?", (o["conv_id"],))
                o["name"] = self.conv_title(c[0]) if c else "Conversation " + (o["conv_id"] or "")[:8]
                r["also_in"].append(o)
        # The other parts of the same recording (Snapchat stores a long video as a bundle of segments).
        r["parts"] = []
        if (r.get("bundle_size") or 0) > 1:
            key = self._bundle_of(r, r["media"])
            if key and not r.get("bundle_id"):
                r["bundle_id_inferred"] = key
            if key:
                here = self.q("""select id, bundle_index, recovery_status, origin, server_message_id from messages where conv_id=? and
                                 (bundle_id=? or id=?) order by bundle_index""", (r["conv_id"], key, r["id"]))
                r["parts"] = here
                got = {p["bundle_index"] or 0 for p in here}
                r["parts_elsewhere"] = self._parts_elsewhere(r["conv_id"], key, got, r["bundle_size"])
                sid = r.get("server_message_id")
                for pe in r["parts_elsewhere"]:        # where the missing part would sit in this conversation's numbering
                    if sid is not None:
                        exp = sid - ((r.get("bundle_index") or 0) - pe["bundle_index"])
                        taken = self.q("select id from messages where conv_id=? and server_message_id=?", (r["conv_id"], exp))
                        pe["expected_number"], pe["number_free"] = exp, not taken
                if getattr(self, "_bundle_order", None) is None:      # how often part order and numbering agree, in this case
                    okn = badn = 0
                    last = None
                    for x in self.db().execute("""select conv_id, bundle_id, bundle_index, server_message_id from messages where bundle_size>1
                                                  and bundle_id is not null and server_message_id is not null order by conv_id, bundle_id, bundle_index"""):
                        if last and last[0] == x[0] and last[1] == x[1]:
                            if x[3] - last[3] == (x[2] or 0) - (last[2] or 0):
                                okn += 1
                            else:
                                badn += 1
                        last = x
                    self._bundle_order = (okn, okn + badn)
                r["bundle_order_stats"] = self._bundle_order
            elif r.get("bundle_id"):
                r["parts"] = self.q("""select id, bundle_index, recovery_status, origin from messages where conv_id=? and bundle_id=?
                                       order by bundle_index""", (r["conv_id"], r["bundle_id"]))
            else:       # a partly overwritten record may have lost its bundle ID: neighbours of the same sender and bundle size
                r["parts"] = self.q("""select id, bundle_index, recovery_status, origin from messages where conv_id=? and sender_id=?
                                       and bundle_size=? and abs(created_ts-?)<15000 order by bundle_index""",
                                    (r["conv_id"], r["sender_id"], r["bundle_size"], r["created_ts"]))
        if r["recovery_status"] != "live":
            r["removal"] = self._removal_context(r)
        r["memories"] = self._memories_of(r)
        return r

    # ---- a sent snap and the Memory it was saved as ---------------------------------------------------------
    def _has_col(self, table: str, col: str) -> bool:
        key = (table, col)
        cache = self.__dict__.setdefault("_has_col_cache", {})
        if key not in cache:
            try:
                cache[key] = col in {c["name"] for c in self.q(f'pragma table_info("{table}")')}
            except sqlite3.Error:
                cache[key] = False
        return cache[key]

    def _memories_of(self, r) -> List[Dict[str, Any]]:
        """Memories with the same capture time as this snap, to the millisecond (the same capture).  Parts of one
        recording share a capture time: the part whose length equals this snap's video length comes first."""
        cap = r.get("captured_ts")
        if not cap or not self._has_col("a_memories", "snap_capture_time"):
            return []
        rows = self.q("select * from a_memories where cast(snap_capture_time as integer)=?", (int(cap),))   # columns vary by app version
        vms = (self._j(r.get("details")) or {}).get("video_ms")
        out = []
        gz = None
        for m in rows:
            place = None
            try:
                la, lo = float(m.get("latitude")), float(m.get("longitude"))
                if not (la == 0 and lo == 0):
                    if gz is None:
                        from .. import gazetteer
                        gz = gazetteer.default()
                    hit = gz.nearest(la, lo)
                    place = "near " + hit["label"] if hit else None
            except (TypeError, ValueError):
                pass
            try:
                same = bool(vms and m.get("duration") and abs(float(m["duration"]) * 1000 - vms) <= 100)
            except (TypeError, ValueError):
                same = False
            out.append({"snap_id": m.get("snap_id"), "media_type": m.get("media_type"), "duration": m.get("duration"),
                        "latitude": m.get("latitude"), "longitude": m.get("longitude"), "time_zone": m.get("time_zone_id"),
                        "my_eyes_only": m.get("is_private") in (1, "1"), "saved_ts": m.get("create_time"),
                        "captured_ts": m.get("snap_capture_time"), "same_length": same, "source": m.get("_source"), "place": place})
        out.sort(key=lambda m: (not m["same_length"], str(m["snap_id"])))
        return out

    MEMORY_TYPE = {0: "Photo", 1: "Video", 2: "Video, no sound"}   # DATA: from Memories and sent snaps with the same capture time

    def memories(self, p):
        """Every Memory with its place (offline name, INFER), its own time zone, the app and device that made it, the
        chats it was sent to and the files cached for it; plus time away from home and the app / device history."""
        d = self._memories_base()
        links = self._memory_file_links()["by_snap"]         # not cached: a fetch from the servers can confirm a link later
        objects = self._memory_objects()
        for r in d["rows"]:
            r["files"] = links.get(r["snap_id"], [])
            # the list carries only what it shows of each stored object; a long list of them is sent on every visit
            r["objects"] = [{k: o[k] for k in ("role", "status", "type", "path", "size", "key_basis") if o.get(k) is not None}
                            for o in objects.get(r["snap_id"], [])]
        d["server"] = self._saved_totals(objects)
        return d

    def _saved_object_ids(self) -> set:
        """Ids of the stored objects of saved snaps (Memories and My Eyes Only).  Fetched copies of them share one
        store with message media, and are shown on their own pages."""
        if not hasattr(self, "_saved_ids"):
            self._saved_ids = {r["object_id"] for r in self.q("select object_id from memory_media")} if self._has("memory_media") else set()
        return self._saved_ids

    def _saved_totals(self, objects: Optional[Dict[str, List[Dict]]] = None) -> Dict:
        every = {o["object_id"]: o for objs in (self._memory_objects() if objects is None else objects).values() for o in objs}
        return {"objects": len(every), "fetched": sum(o["status"] == "recovered" for o in every.values()),
                "gone": sum(o["status"] == "not on server" for o in every.values())}

    def _memory_objects(self, private_only: bool = False) -> Dict[str, List[Dict]]:
        """The stored objects (media, thumbnail, overlay) of each saved snap, with what a fetch from the servers
        found.  Never a key or an address: a page gets the role, the size and the state."""
        if not self._has("memory_media"):
            return {}
        rows = self.q("select snap_id, role, object_id, size, format, key_basis from memory_media"
                      + (" where is_private=1" if private_only else "") + " order by id")
        got = self.remote.get([o["object_id"] for o in rows]) if self.remote.exists() else {}
        out: Dict[str, List[Dict]] = {}
        for o in rows:
            rem = got.get(o["object_id"]) or {}
            out.setdefault(o["snap_id"], []).append({
                "role": o["role"], "object_id": o["object_id"], "size": o["size"], "format": o["format"], "key_basis": o["key_basis"],
                "status": rem.get("status") or "not asked", "type": rem.get("type"), "path": rem.get("path"),
                "fetched_utc": rem.get("fetched_utc")})
        return out

    def _memory_file_links(self):
        """Cached Memories files and the record each belongs to.

        The import links a media file to the one stored object it fits (INFER).  Here a file whose SHA-256 equals that
        of a copy fetched from the servers is linked to that object's record as a fact (DATA), whatever the import
        concluded: the same bytes are the same picture."""
        if not self._has("memory_files"):
            return {"files": [], "by_snap": {}}
        files = self.q("""select f.relpath, f.role, f.size, f.kind, f.width, f.height, f.snap_id, f.object_id, f.basis, f.how,
                          f.candidates, f.could_be, m.sha256, m.type from memory_files f left join media_files m on m.relpath=f.relpath
                          order by f.relpath""")
        fetched = {}
        if self.remote.exists() and self._has("memory_media"):
            objs = {r["object_id"]: r for r in self.q("select object_id, snap_id, role, marked_deleted from memory_media order by marked_deleted desc")}
            c = self.remote.db()
            try:
                for mid, sha in c.execute("select media_id, plain_sha256 from remote_media where status='recovered' and plain_sha256 is not null"):
                    if mid in objs:
                        fetched[sha] = objs[mid]
            finally:
                c.close()
        by_snap: Dict[str, List[Dict]] = {}
        for f in files:
            hit = fetched.get(f["sha256"]) if f["sha256"] else None
            if hit:
                f.update(snap_id=hit["snap_id"], object_id=hit["object_id"], basis="DATA",
                         how="Same SHA-256 as the copy fetched from Snapchat's servers for this Memory: the same bytes.")
            f["could_be"] = self._j(f["could_be"]) or []
            f["state"] = "linked" if f["snap_id"] else "several" if f["candidates"] else "none"
            if f["snap_id"]:
                by_snap.setdefault(f["snap_id"], []).append({k: f[k] for k in ("relpath", "role", "size", "type", "basis", "how")})
        return {"files": files, "by_snap": by_snap}

    def memory_files(self, p):
        """The Memories files cached on the phone, each with the record it belongs to or why it has none."""
        files = self._memory_file_links()["files"]
        when = {r["snap_id"]: r for r in self._memories_base()["rows"]}
        for f in files:
            m = when.get(f["snap_id"]) if f["snap_id"] else None
            f["captured_ts"] = m["captured_ts"] if m else None
            f["my_eyes_only"] = bool(m and m["my_eyes_only"])
        media = [f for f in files if f["role"] == "media"]
        return {"files": files, "total": len(media), "linked": sum(f["state"] == "linked" for f in media),
                "several": sum(f["state"] == "several" for f in media), "none": sum(f["state"] == "none" for f in media),
                "confirmed": sum(f["basis"] == "DATA" for f in files)}

    def _memories_base(self):
        """The Memories list without the cached files.  Cached per case."""
        if getattr(self, "_memories_cache", None) is not None:
            return self._memories_cache
        if not self._has_col("a_memories", "snap_id"):
            self._memories_cache = {"rows": [], "total": 0, "away": {"periods": []}, "devices": []}
            return self._memories_cache
        from .. import gazetteer, travel
        gz = gazetteer.default()
        sends = self.memory_sends({})["by_capture"]

        def place(lat, lon):
            try:
                lat, lon = float(lat), float(lon)
            except (TypeError, ValueError):
                return None
            if (lat == 0 and lon == 0) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                return None
            hit = gz.nearest(lat, lon)
            return {"label": "near " + hit["label"], "cc": hit["cc"], "distance_m": hit["distance_m"], "basis": "INFER"} if hit else {"label": None, "cc": None}
        rows = []
        for r in self.q("select * from a_memories"):
            try:
                cap = int(float(r.get("snap_capture_time") or r.get("capture_ts") or r.get("create_time") or 0)) or None
            except (TypeError, ValueError):
                cap = None
            try:
                mt = int(r["media_type"]) if r.get("media_type") not in (None, "") else None
            except (TypeError, ValueError):
                mt = None
            pl = place(r.get("latitude"), r.get("longitude")) if r.get("latitude") not in (None, "") else None
            rows.append({"snap_id": r.get("snap_id"), "captured_ts": cap, "saved_ts": r.get("create_time"),
                         "time_zone": r.get("time_zone_id"), "media_type": mt, "type": self.MEMORY_TYPE.get(mt, f"type {mt}" if mt is not None else ""),
                         "duration": r.get("duration"), "width": r.get("width"), "height": r.get("height"),
                         "latitude": r.get("latitude"), "longitude": r.get("longitude"), "place": pl,
                         "my_eyes_only": r.get("is_private") in (1, "1"), "favorite": r.get("is_favorite") in (1, "1"),
                         "no_limit": r.get("is_infinite_duration") in (1, "1"), "marked_deleted": r.get("has_deleted") in (1, "1"),
                         "camera_roll": bool(r.get("camera_roll_id")), "device": travel.parse_user_agent(r.get("snap_create_user_agent")),
                         "sent": sends.get(str(cap), []) if cap else [], "source": r.get("_source")})
        rows.sort(key=lambda x: -(x["captured_ts"] or 0))
        pts = [{"ts": x["captured_ts"], "cc": x["place"]["cc"], "label": x["place"]["label"], "tz": x["time_zone"]}
               for x in rows if x["place"] and x["place"].get("cc")]
        own = [k for k in travel.OWN_KINDS if k != "memory"]
        for x in self.q("select ts, lat, lon from locations where kind in (%s)" % ",".join("?" * len(own)), own):
            pl = place(x["lat"], x["lon"])
            if pl and pl.get("cc") and x["ts"]:
                pts.append({"ts": x["ts"], "cc": pl["cc"], "label": pl["label"], "tz": ""})
        away = travel.away_periods(pts)
        devices = travel.device_history(self._memory_user_agents())
        from collections import Counter as _C
        cc = _C(x["place"]["cc"] for x in rows if x["place"] and x["place"].get("cc"))
        self._memories_cache = {"rows": rows, "total": len(rows), "away": away, "devices": devices,
                                "sent_count": sum(1 for x in rows if x["sent"]),
                                "countries": [{"cc": c, "name": travel.country_name(c), "count": n} for c, n in cc.most_common()]}
        return self._memories_cache

    def _memory_user_agents(self):
        out = []
        for r in self.q("select snap_capture_time, capture_ts, create_time, snap_create_user_agent from a_memories"
                        if self._has_col("a_memories", "snap_create_user_agent") else "select 1 where 0"):
            try:
                ts = int(float(r.get("snap_capture_time") or r.get("capture_ts") or r.get("create_time") or 0))
            except (TypeError, ValueError):
                continue
            try:
                saved = int(float(r.get("create_time") or 0)) or None
            except (TypeError, ValueError):
                saved = None
            out.append((ts, saved, r.get("snap_create_user_agent")))
        return out

    def device_history(self, p):
        return {"devices": self.memories({})["devices"], "basis": "DATA",
                "source": "the user-agent string Snapchat stores with each Memory (memories_snap.snap_create_user_agent)"}

    def memory_sends(self, p):
        """Capture time -> the chat messages that sent that capture, for the Memories page."""
        if not self._has_col("messages", "captured_ts") or not self._has_col("a_memories", "snap_capture_time"):
            return {"by_capture": {}}
        rows = self.q("""select m.captured_ts, m.id as message_id, m.conv_id, m.created_ts, m.recovery_status, c.title
                         from messages m left join conversations c on c.conv_id=m.conv_id
                         where m.captured_ts in (select cast(snap_capture_time as integer) from a_memories)
                         order by m.created_ts""")
        out: Dict[str, List[Dict[str, Any]]] = {}
        for x in rows:
            out.setdefault(str(x["captured_ts"]), []).append({"message_id": x["message_id"], "conv_id": x["conv_id"],
                                                              "ts": x["created_ts"], "recovery_status": x["recovery_status"],
                                                              "conversation": x["title"]})
        return {"by_capture": out}

    def _bundle_map(self):
        """Every bundle in the case, joined across conversations:
        by_bundle[bundle_id][part] = {media: [...], convs: n, example: (message id, conversation id)}
        by_media[media_id] = (bundle_id, part), only where the media ID belongs to exactly one bundle."""
        if getattr(self, "_bm", None) is None:
            by_bundle: Dict[str, Dict[int, Dict[str, Any]]] = {}
            seen: Dict[str, set] = {}
            for r in self.db().execute("""select m.bundle_id, m.bundle_index, m.id, m.conv_id, mm.media_id, mm.file_relpath, mm.file_type,
                                          mm.width, mm.height from messages m left join message_media mm on mm.message_id=m.id
                                          where m.bundle_size>1 and m.bundle_id is not null order by (mm.file_relpath is null), m.id"""):
                part = by_bundle.setdefault(r[0], {}).setdefault(r[1] or 0, {"media": [], "conv_ids": set(), "example": (r[2], r[3])})
                part["conv_ids"].add(r[3])
                if r[4] and r[4] not in [x["media_id"] for x in part["media"]]:
                    part["media"].append({"media_id": r[4], "file_relpath": r[5], "file_type": r[6], "width": r[7], "height": r[8]})
                if r[4]:
                    seen.setdefault(r[4], set()).add((r[0], r[1] or 0))
            by_media = {mid: next(iter(v)) for mid, v in seen.items() if len(v) == 1}
            self._bm = (by_bundle, by_media)
        return self._bm

    def _bundle_of(self, row, media) -> Optional[str]:
        """The bundle a record belongs to: its own ID, or the one its media ID belongs to in other conversations."""
        if row.get("bundle_id"):
            return row["bundle_id"]
        by_media = self._bundle_map()[1]
        for m in media or []:
            hit = by_media.get(m.get("media_id"))
            if hit:
                return hit[0]
        return None

    def _parts_elsewhere(self, conv_id, bundle_id, have, size) -> List[Dict[str, Any]]:
        """Parts of a recording that this conversation has no record of, taken from the same bundle in others."""
        parts = self._bundle_map()[0].get(bundle_id) or {}
        out = []
        for i in sorted(parts):          # the parts that exist, never a count the evidence claims
            if i in have or i < 0 or i >= (size or 0):
                continue
            p = parts[i]
            media = [dict(m) for m in p["media"]]
            self._attach_remote(media)
            out.append({"bundle_index": i, "media": media, "conversations": len(p["conv_ids"] - {conv_id}),
                        "example_message": p["example"][0], "example_conv": p["example"][1]})
        return out

    def _opens(self) -> Dict[str, Dict[str, Any]]:
        """Per conversation: snaps and chats the owner received and opened or not, and those the owner sent and the
        other side opened or not, with the time it took.  A snap's read time is set exactly when somebody is in its
        own seen-by list (every case makes that comparison, see crosscheck.py), so "opened" is a stored fact and the
        read time is when it was first opened."""
        if getattr(self, "_op", None) is None:
            import statistics
            out: Dict[str, Dict[str, Any]] = {}
            lags: Dict[Tuple[str, str], List[float]] = {}
            for r in self.db().execute("""select conv_id, sender_id=? mine, kind, coalesce(read_ts,0)>0 rd, read_ts, created_ts, recovery_status
                                           from messages where kind in ('snap','text','media')""", (self.owner,)):
                cid, mine, kind, rd, read_ts, created, status = r
                o = out.setdefault(cid, {"recv_snaps": 0, "recv_snaps_open": 0, "recv_snaps_pending_live": 0, "oldest_pending": None,
                                         "sent_snaps": 0, "sent_snaps_open": 0, "recv_chats": 0, "recv_chats_open": 0,
                                         "sent_chats": 0, "sent_chats_open": 0, "last_owner_open": None, "last_their_open": None})
                side = "sent" if mine else "recv"
                key = side + ("_snaps" if kind in ("snap", "media") else "_chats")
                o[key] += 1
                if rd:
                    o[key + "_open"] += 1
                    if created and read_ts >= created:
                        lags.setdefault((cid, key), []).append((read_ts - created) / 1000)
                    k2 = "last_their_open" if mine else "last_owner_open"
                    o[k2] = max(o[k2] or 0, read_ts)
                elif key == "recv_snaps" and status == "live":
                    o["recv_snaps_pending_live"] += 1
                    o["oldest_pending"] = min(o["oldest_pending"] or created, created) if created else o["oldest_pending"]
            for (cid, key), v in lags.items():
                out[cid][key + "_median_s"] = round(statistics.median(v))
            self._op = out
        return self._op

    def _merge_opens(self, conv_ids) -> Dict[str, Any]:
        """Opening figures of a person's one-to-one chats, added together (medians kept from the busiest chat)."""
        out: Dict[str, Any] = {}
        best = None
        for cid in conv_ids or []:
            o = self._opens().get(cid) or {}
            for k, v in o.items():
                if k.endswith("_median_s"):
                    continue
                if k in ("oldest_pending",):
                    out[k] = min(x for x in (out.get(k), v) if x) if (out.get(k) or v) else None
                elif k.startswith("last_"):
                    out[k] = max(out.get(k) or 0, v or 0) or None
                else:
                    out[k] = (out.get(k) or 0) + (v or 0)
            if o and (best is None or o.get("recv_snaps", 0) + o.get("sent_snaps", 0) > best[0]):
                best = (o.get("recv_snaps", 0) + o.get("sent_snaps", 0), o)
        if best:
            for k, v in best[1].items():
                if k.endswith("_median_s"):
                    out[k] = v
        return out

    def media_usage(self, p):
        """Every message that carries a media item, in every conversation: who sent it, to which chat, when, and
        whether each recipient opened or saved it.  Looked up by media ID, by a message, or by a cached file."""
        mids: List[str] = []
        if p.get("media_id"):
            mids = [p["media_id"]]
        elif p.get("message_id"):
            mids = [r["media_id"] for r in self.q("select media_id from message_media where message_id=? and media_id is not null", (int(p["message_id"]),))]
        elif p.get("rel"):
            mids = [r["media_id"] for r in self.q("select media_id from message_media where file_relpath=? and media_id is not null", (p["rel"],))]
            if not mids:
                mids = [r["media_id"] for r in self.q("""select mm.media_id from media_files f join message_media mm on mm.message_id=f.message_id
                                                         where f.relpath=? and mm.media_id is not null""", (p["rel"],))]
        mids = list(dict.fromkeys(mids))
        if not mids:
            return {"media_ids": [], "uses": [], "conversations": 0}
        marks = ",".join("?" * len(mids))
        uses = self.q(f"""select m.id, m.conv_id, m.sender_id, m.created_ts, m.read_ts, m.is_saved, m.recovery_status, m.origin, m.kind,
                          m.bundle_index, m.bundle_size, m.seen_by, m.saved_by, mm.media_id, mm.file_relpath, m.source
                          from message_media mm join messages m on m.id=mm.message_id where mm.media_id in ({marks})
                          order by m.created_ts, m.conv_id""", mids)
        names: Dict[str, str] = {}
        for u in uses:
            if u["conv_id"] not in names:
                c = self.q("select conv_id, title, kind, participants from conversations where conv_id=?", (u["conv_id"],))
                names[u["conv_id"]] = self.conv_title(c[0]) if c else "Conversation " + (u["conv_id"] or "")[:8]
                u["participants"] = [self.who(x) for x in (self._j(c[0]["participants"]) if c else []) or [] if x != self.owner]
            u["conversation"] = names[u["conv_id"]]
            u["sender"] = self.who(u["sender_id"])
            u["seen_by"] = [self.who(x) for x in self._j(u["seen_by"]) or []]
            u["saved_by"] = [self.who(x) for x in self._j(u["saved_by"]) or []]
        remote = self.remote.get(mids) if self.remote.exists() else {}
        times = [u["created_ts"] for u in uses if u["created_ts"]]
        return {"media_ids": mids, "uses": uses, "conversations": len({u["conv_id"] for u in uses}),
                "opened": sum(1 for u in uses if (u["read_ts"] or 0) > 0), "saved": sum(1 for u in uses if u["is_saved"]),
                "recovered": sum(1 for u in uses if u["recovery_status"] != "live"),
                "span_s": round((max(times) - min(times)) / 1000) if len(times) > 1 else 0,
                "server": {k: {"status": v.get("status"), "path": v.get("path")} for k, v in remote.items()}}

    @staticmethod
    def _selfie_parts(data: bytes) -> List[Dict[str, Any]]:
        """Split a Cameos ("My Selfie") photo file: a 16-byte header (version, flags, offset, JPEG length), the JPEG,
        a block of face-landmark numbers, then a PNG segmentation mask (hair, face and body in separate colours).  Offsets are reported."""
        import struct
        parts: List[Dict[str, Any]] = []
        if len(data) >= 16:
            ver, _f, off, ln = struct.unpack("<IIII", data[:16])
            if data[off:off + 3] == b"\xff\xd8\xff" and off + ln <= len(data):
                parts.append({"kind": "jpeg", "offset": off, "length": ln, "label": "Selfie photo"})
        k = data.find(b"\x89PNG\r\n\x1a\n")
        if k >= 0:
            end = data.find(b"IEND", k)
            if end > 0:
                parts.append({"kind": "png", "offset": k, "length": end + 8 - k, "label": "Segmentation mask the app made (hair, face, body)"})
        for p in parts:
            p["sha256"] = hashlib.sha256(data[p["offset"]:p["offset"] + p["length"]]).hexdigest()
        return parts

    def ai_bitmoji(self, p):
        """The owner's Bitmoji and the AI features that use the owner's face: Cameos ("My Selfie"), with sources."""
        if getattr(self, "_aib", None) is not None:
            return self._aib
        import re as _re
        out: Dict[str, Any] = {"selfies": [], "selfie_log": [], "registry": None, "cameos": [], "catalog": None, "bitmoji": {}, "my_ai": None}
        files = {r["relpath"]: r for r in self.q("select relpath, size, sha256 from evidence_files where relpath like 'files/bloops/%' or relpath like 'files/file_manager/bitmoji%' or relpath like 'files/file_manager/non_user_bitmoji/%'")}
        # My Selfie photos
        for rel, f in sorted(files.items()):
            if rel.startswith("files/bloops/photos/") and rel.endswith(".bin"):
                full = self._safe(rel)
                data = open(full, "rb").read() if full else b""
                out["selfies"].append({"rel": rel, "name": rel.rsplit("/", 1)[-1], "size": f["size"], "sha256": f["sha256"], "parts": self._selfie_parts(data)})
        # which selfie the app treats as the owner's, and its analysis
        pref = self._safe("shared_prefs/target_cache.xml.xml") or self._safe("shared_prefs/target_cache.xml")
        if pref:
            try:
                txt = open(pref, encoding="utf-8", errors="replace").read()
                m = _re.search(r'name="firstTarget">([^<]+)<', txt)
                if m:
                    import html as _h
                    reg = json.loads(_h.unescape(m.group(1)))
                    out["registry"] = {"values": reg, "source": os.path.relpath(pref, self.root).replace("\\", "/") + "#firstTarget"}
            except (OSError, ValueError):
                pass
        # every selfie the app logged as used, including ones no longer on the phone
        app_db = self._safe("databases/app.db")
        if app_db:
            from ..sqlite_forensics import open_copy
            try:
                with open_copy(app_db) as con:
                    tabs = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
                    if "SelectedPhotoLogger" in tabs:
                        on = {s["name"] for s in out["selfies"]}
                        for r in con.execute("select rowid, photoPath, scenarioId from SelectedPhotoLogger order by rowid"):
                            out["selfie_log"].append({"n": r[0], "file": r[1], "scenario": r[2], "on_device": r[1] in on,
                                                      "source": f"databases/app.db:SelectedPhotoLogger:rowid={r[0]}"})
                    if "Scenario" in tabs:
                        c = con.execute("select count(*), sum(isWatched=1), sum(isDuoMode=1), sum(isDownloaded=1) from Scenario").fetchone()
                        out["catalog"] = {"scenarios": c[0], "watched": c[1] or 0, "duo": c[2] or 0, "downloaded": c[3] or 0, "source": "databases/app.db:Scenario"}
            except Exception:
                pass
        # Cameo videos the app made and cached: one folder of numbered frames per Cameo
        groups: Dict[str, List[Tuple[int, str]]] = {}
        for rel in files:
            m = _re.match(r"files/bloops/fullscreen_images_cache/([^/]+)/([^/]+)/(\d+)\.jpg$", rel)
            if m:
                groups.setdefault(m.group(1) + "/" + m.group(2), []).append((int(m.group(3)), rel))
        for key, frames in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            frames.sort()
            name = key.split("/", 1)[1]
            lenses = _re.findall(r"L(\d{8,})", name)
            out["cameos"].append({"key": key, "frames": [r for _, r in frames], "count": len(frames), "lens_ids": lenses,
                                  "folder": "files/bloops/fullscreen_images_cache/" + key + "/"})
        # Bitmoji
        own = self.owner
        facts = {r["field"]: (r["raw"], r["source"]) for r in self.q("""select field, raw, source from user_facts where user_id=? and field in
                 ('bitmojiAvatarId','bitmojiSelfieId','bitmojiSceneId','bitmojiBackgroundId','bitmojiBackgroundUrl','petName','petUrl','shouldShowPetInChat','bitmojiAvatarMetadata')""", (own,))} if own else {}
        pics = self.q("select kind, relpath, source from user_pictures where user_id=? and relpath is not null", (own,)) if own and self._has("user_pictures") else []
        out["bitmoji"] = {"facts": [{"field": k, "value": v[0], "source": v[1]} for k, v in facts.items()],
                          "pictures": pics,
                          "backgrounds": sorted(r for r in files if r.startswith("files/file_manager/bitmoji-3d-background/")),
                          "stickers": sum(1 for r in files if r.startswith("files/file_manager/bitmoji-ua-sticker/")),
                          "avatar_files": sorted(r for r in files if r.startswith("files/file_manager/bitmoji_avatar/"))}
        # My AI
        ai = self.q("select user_id, display_name from users where username='myai' or display_name='My AI'")
        if ai:
            convs = [c["conv_id"] for c in self.q("select conv_id, participants from conversations") if ai[0]["user_id"] in (self._j(c["participants"]) or [])]
            n = self.db().execute(f"select count(*) from messages where conv_id in ({','.join('?' * len(convs))})", convs).fetchone()[0] if convs else 0
            out["my_ai"] = {"user_id": ai[0]["user_id"], "conversations": convs, "messages": n}
        self._aib = out
        return out

    def _broadcast(self) -> Dict[str, int]:
        """media ID -> number of conversations it appears in (only those in more than one)."""
        if getattr(self, "_bc", None) is None:
            self._bc = {x[0]: x[1] for x in self.db().execute(
                """select mm.media_id, count(distinct m.conv_id) n from message_media mm join messages m on m.id=mm.message_id
                   where mm.media_id is not null group by 1 having n>1""")}
        return self._bc

    def _removal_stats(self):
        """How messages of each kind fared in this case, by age and by read / saved state.  Cached."""
        if getattr(self, "_rm", None) is None:
            ref = self.db().execute("select max(created_ts) from messages where recovery_status='live'").fetchone()[0] or 0
            out = {}
            for r in self.db().execute(f"""select kind, (coalesce(read_ts,0)>0) rd, (coalesce(is_saved,0)=1) sv,
                    case when ({ref}-created_ts)<86400000 then 0 when ({ref}-created_ts)<31*86400000 then 1 else 2 end age,
                    sum(recovery_status='live') live, sum(recovery_status<>'live') gone from messages
                    where kind in ('snap','text','media') group by 1,2,3,4"""):
                out[(r[0], r[1], r[2], r[3])] = (r[4] or 0, r[5] or 0)
            self._rm = (ref, out)
        return self._rm

    def _removal_context(self, r) -> Dict[str, Any]:
        """What the evidence says about a record that is gone from the live table.  The device keeps no log of
        removals, so this never states a cause: it sets the record beside the conversation's retention setting
        and beside how records of the same kind, age and read / saved state fared in the same case."""
        ref, stats = self._removal_stats()
        c = self.q("select retention from conversations where conv_id=?", (r["conv_id"],))
        ret = (self._j(c[0]["retention"]) if c else None) or {}
        durs = sorted(set(ret.get("durations_s") or []))
        read, saved, created = (r.get("read_ts") or 0) > 0, bool(r.get("is_saved")), r.get("created_ts") or 0
        age_ms = max(0, ref - created)
        bucket = 0 if age_ms < 86400000 else 1 if age_ms < 31 * 86400000 else 2
        live, gone = stats.get((r.get("kind"), int(read), int(saved), bucket), (0, 0))
        since_read = (ref - r["read_ts"]) / 1000 if read else None
        verdict = "unexplained"
        if saved:
            verdict = "saved"
        elif read and durs and since_read is not None and since_read > durs[0]:
            verdict = "after_view"
        elif not read and durs and age_ms / 1000 > durs[-1]:
            verdict = "expired"
        erase = self.q("""select id, created_ts, sender_id from messages where conv_id=? and kind='status'
                          and json_extract(details,'$.status_type')='MESSAGE_ERASE' and created_ts between ? and ?
                          order by abs(created_ts-?) limit 1""", (r["conv_id"], created, created + 31 * 86400000, created))
        return {"verdict": verdict, "retention_s": durs, "read": read, "saved": saved, "reference_ts": ref,
                "age_days": round(age_ms / 86400000, 1), "since_read_days": round(since_read / 86400, 1) if since_read is not None else None,
                "same_class": {"live": live, "gone": gone, "age": ["under a day old", "1 to 31 days old", "over 31 days old"][bucket]},
                "erase_notice": ({"id": erase[0]["id"], "ts": erase[0]["created_ts"], "who": self.who(erase[0]["sender_id"])} if erase else None)}

    SIGNAL_NAMES = {
        "one_of_your_bf": "One of the owner's best friends", "on_fire": "On a streak",
        "you_share_BF": "Shares a best friend with the owner",
        "your_number_one_bf_is_their_number_one_bf": "Each other's #1 best friend",
        "your_number_one_bf": "Owner's #1 best friend", "you_are_their_bf": "Owner is one of their best friends",
    }

    def signals(self) -> Dict[str, List[Dict]]:
        """Connection markers the app itself stored per user (friend emoji categories, how they
        were added, why they were suggested).  Values are shown as stored; the plain-language
        names are a literal reading of the app's own category names."""
        if getattr(self, "_signals", None) is None:
            out: Dict[str, List[Dict]] = {}
            if self._has("user_facts"):
                for f in self.q("""select user_id, grp, field, raw, source from user_facts
                                   where field in ('friendmojiCategories','addSource','suggestionReason')"""):
                    vals = [v for v in (f["raw"] or "").split(",") if v] if f["field"] == "friendmojiCategories" else [f["raw"]]
                    for v in vals:
                        if not v or re.match(r"(official_story|public):", v):
                            continue
                        kind = {"friendmojiCategories": "Friend emoji", "addSource": "How they added the owner",
                                "suggestionReason": "Why Snapchat suggested them"}[f["field"]]
                        out.setdefault(f["user_id"], []).append({
                            "kind": kind, "raw": v, "label": self.SIGNAL_NAMES.get(v, v), "source": f["source"],
                            "mutual": bool(re.search(r"mutual|share|number_one_bf_is_their", v, re.I))})
            self._signals = out
        return self._signals

    def people(self, p):
        q = (p.get("q") or "").strip().lower()
        st = p.get("status")
        where, args = [], []
        if q:
            where.append("(lower(username) like ? or lower(display_name) like ? or user_id like ?)")
            args += [f"%{q}%"] * 3
        service = list(enums.SERVICE_ACCOUNTS)
        not_service = "user_id not in (%s)" % ",".join("?" * len(service))
        if st:
            where.append("friend_status=?")
            args.append(st)
            if st == "Friend (mutual)":             # the friends someone made; the app's own two accounts have their own list
                where.append(not_service)
                args += service
        elif p.get("scope") == "service":
            where.append("user_id in (%s)" % ",".join("?" * len(service)))
            args += service
        elif p.get("scope") != "all" and not p.get("has"):
            # the default list: everyone the account holder has a relationship with.  Not the holder, not the app's
            # own accounts, not the accounts the app merely suggested or knows of.
            where.append("friend_status not in ('Suggested','Known user (no friend link)') and coalesce(is_owner,0)=0 and " + not_service)
            args += service
        cols = {r[1] for r in self.db().execute("pragma table_info(users)")}
        more = ", avatar_relpath, birthday_month, birthday_day" if "avatar_relpath" in cols else ", null avatar_relpath, null birthday_month, null birthday_day"
        if p.get("has") == "picture":
            where.append("avatar_relpath is not null")
        if p.get("has") == "birthday":
            where.append("birthday is not null")
        if p.get("has") == "plus":
            where.append("user_id in (select user_id from user_facts where field='isPlusSubscriber' and raw in ('1','true'))")
        if p.get("has") == "fof" and self._has("a_stories"):    # people whose story the app showed as "friend of a friend"
            where.append("user_id in (select user_id from a_stories where is_friend_of_friend=1 and user_id is not null)")
        if p.get("has") == "messages":
            where.append("user_id in (select distinct sender_id from messages)")
        sig = self.signals()
        if p.get("has") == "mutual":
            ids = [u for u, v in sig.items() if any(x["mutual"] for x in v)]
            where.append("user_id in (%s)" % ",".join("?" * len(ids)) if ids else "0")
            args += ids
        sql = ("select user_id, username, display_name, is_owner, friend_status, added_ts, added_me_ts, streak_len, best_friend, birthday"
               + more + " from users" + (" where " + " and ".join(where) if where else ""))
        matched = self.db().execute("select count(*) from users" + (" where " + " and ".join(where) if where else ""), args).fetchone()[0]
        sql += " order by is_owner desc, (friend_status='Friend (mutual)') desc, coalesce(added_ts, added_me_ts, 0) desc limit ? offset ?"
        lim, off = min(int(p.get("limit") or 300), 20000), int(p.get("offset") or 0)
        msgc = {r["sender_id"]: r["n"] for r in self.q("select sender_id, count(*) n from messages group by 1")}
        order = {"name": lambda r: _sort_name(r["display_name"] or r["username"]),
                 "messages": lambda r: -msgc.get(r["user_id"], 0),
                 "birthday": lambda r: r["birthday_month"] * 100 + (r["birthday_day"] or 0) if r["birthday_month"] else 9999}.get(p.get("sort"))
        if order:                                   # over everyone who matches, not over the portion on screen
            rows = sorted(self.q(sql, args + [-1, 0]), key=order)[off:off + lim]
        else:
            rows = self.q(sql, args + [lim, off])
        for r in rows:
            r["messages_sent"] = msgc.get(r["user_id"], 0)
            r["signals"] = [{"label": x["label"], "mutual": x["mutual"], "kind": x["kind"]} for x in sig.get(r["user_id"], [])]
            r["service"] = r["user_id"] in enums.SERVICE_ACCOUNTS
            if r["service"]:
                r["service_note"] = enums.SERVICE_NOTE
        statuses = self.q("select friend_status s, count(*) n from users group by 1 order by 2 desc")
        one = lambda sql, a=(): self.db().execute(sql, a).fetchone()[0]
        n_service = one("select count(*) from users where user_id in (%s)" % ",".join("?" * len(service)), service)
        groups = {"friends": one("select count(*) from users where friend_status='Friend (mutual)' and " + not_service, service),
                  "service": n_service, "suggested": one("select count(*) from users where friend_status='Suggested'"),
                  "known": one("select count(*) from users where friend_status='Known user (no friend link)'"),
                  "relationships": one("select count(*) from users where friend_status not in ('Suggested','Known user (no friend link)') "
                                       "and coalesce(is_owner,0)=0 and " + not_service, service),
                  "everyone": one("select count(*) from users")}
        holder = self.q("select user_id, username, display_name" + more + " from users where is_owner=1 limit 1")
        tot = self.q("""select count(*) total, count(avatar_relpath) pictures, count(birthday) birthdays from users""")[0] \
            if "avatar_relpath" in cols else {"total": self.db().execute("select count(*) from users").fetchone()[0], "pictures": 0, "birthdays": 0}
        return {"people": rows, "statuses": statuses, "groups": groups, "holder": holder[0] if holder else None,
                "matched": matched, "total": tot["total"], "with_picture": tot["pictures"],
                "with_birthday": tot["birthdays"],
                "with_mutual": sum(1 for v in sig.values() if any(x["mutual"] for x in v))}

    def person(self, p):
        """Everything the case holds about one user, each part with its source."""
        uid = p["id"]
        u = self.q("select * from users where user_id=?", (uid,))
        user = u[0] if u else {"user_id": uid, "friend_status": "Not in the friends database"}
        user["extra"] = self._j(user.get("extra"))
        if uid in enums.SERVICE_ACCOUNTS:           # the app's own account, not a friend anyone made
            user["service"], user["service_note"] = True, enums.SERVICE_NOTE
        facts = self.q("""select grp, field, label, raw, display, basis, note, source from user_facts
                          where user_id=? order by id""", (uid,)) if self._has("user_facts") else []
        pics = self.q("""select * from user_pictures where user_id=?
                         order by on_disk desc, created_ts desc""", (uid,)) if self._has("user_pictures") else []
        convs = [c for c in self.q("""select conv_id, title, kind, participants, message_count, recovered_count,
                                      first_msg_ts, last_msg_ts, streak_count, source from conversations""")
                 if uid in (self._j(c["participants"]) or [])]
        for c in convs:
            c["display"] = self.conv_title(c)
            c["size"] = len(self._j(c.pop("participants")) or [])
        convs.sort(key=lambda c: (c["size"] > 2, -(c["last_msg_ts"] or 0)))
        stats = self.q("select kind, recovery_status, count(*) n from messages where sender_id=? group by 1,2", (uid,))
        span = self.q("""select min(created_ts) first_ts, max(created_ts) last_ts, count(*) n,
                         sum(recovery_status<>'live') recovered from messages where sender_id=? and created_ts>0""", (uid,))[0]
        ends = []
        for label, order in (("First message from this user on the device", "asc"), ("Latest message from this user on the device", "desc")):
            m = self.q(f"""select id, conv_id, created_ts ts, kind, source from messages where sender_id=? and created_ts>0
                           order by created_ts {order} limit 1""", (uid,))
            if m:
                ends.append({"ts": m[0]["ts"], "label": label, "source": m[0]["source"], "msg": m[0]["id"], "conv_id": m[0]["conv_id"]})
        try:                                 # every known position, with the place it falls in (snapinsight/places.py)
            from .. import places as _pl
            _items, _clusters = self._places()
            _me = "owner" if uid == self.owner else uid
            _mv = _pl.movements(_items, _clusters, _me) + [dict(v, place_name=v["name"], place_basis="DATA", lat=None, lon=None)   # a venue label has no coordinates; "area" is approximate
                                                             for v in self._venue_cache if v["who"] == _me]
            places = sorted(_mv, key=lambda x: x.get("ts") or 0, reverse=True)[:1000]
        except Exception:
            places = self.q("""select id, ts, lat, lon, accuracy, kind, source from locations
                               where label like ? order by ts desc limit 500""", (f"%{uid}%",))
        media = self.q("""select m.relpath, m.type, m.size, m.sha256, m.source, mm.id message_id, mm.conv_id, mm.created_ts msg_ts,
                          mm.recovery_status from media_files m join messages mm on mm.id=m.message_id
                          where mm.sender_id=? order by mm.created_ts desc limit 60""", (uid,))
        timeline = list(ends)
        for f in facts:
            if f["raw"] and f["raw"].isdigit() and (f["display"] or "").endswith(" UTC"):
                timeline.append({"ts": int(f["raw"]), "label": f["label"] if f["grp"].startswith("Profile") else f"{f['grp']}: {f['label']}",
                                 "source": f["source"]})
        for pc in pics:
            if pc["created_ts"]:
                timeline.append({"ts": pc["created_ts"], "label": f"{pc['kind']} cached on the device", "source": pc["source"]})
        timeline.sort(key=lambda t: t["ts"])
        notes = []
        if self._has("a_notifications"):
            try:
                notes = self.q("""select received_ts, type, title, conversation_id, message_present_in_arroyo, _source
                                  from a_notifications where subject_user_id=? order by received_ts desc limit 50""", (uid,))
            except sqlite3.Error:
                notes = []
        stories, their_stories = [], []
        if self._has("a_stories"):
            try:
                stories = self.q("""select display_name, mob_display_name, kind_name, mob_created, _source from a_stories
                                    where mob_creator_user_id=? and kind=1""", (uid,))
                their_stories = self.q("""select story_id, kind_name, display_name, cached_story_snaps, first_post_time_from_seq,
                                          latest_post_time_from_seq, _source from a_stories where user_id=?""", (uid,))
            except sqlite3.Error:
                pass
        direct = [c["conv_id"] for c in convs if c["size"] <= 2]
        exch = {"from_them": 0, "from_owner": 0, "saved": 0, "snaps_from_them": 0, "snaps_from_owner": 0, "media_on_device": 0}
        if direct:
            marks = ",".join("?" * len(direct))
            r = self.q(f"""select sum(sender_id=?) a, sum(sender_id=?) b, sum(is_saved=1) s, sum(sender_id=? and kind='snap') sa,
                           sum(sender_id=? and kind='snap') sb from messages where conv_id in ({marks})""",
                       [uid, self.owner, uid, self.owner] + direct)[0]
            m = self.db().execute(f"""select count(*) from message_media mm join messages m on m.id=mm.message_id
                                      where m.conv_id in ({marks}) and mm.file_relpath is not null""", direct).fetchone()[0]
            exch = {"from_them": r["a"] or 0, "from_owner": r["b"] or 0, "saved": r["s"] or 0, "snaps_from_them": r["sa"] or 0,
                    "snaps_from_owner": r["sb"] or 0, "media_on_device": m}
        # how this person entered the case: every independent store that names them
        entered = []
        seen_grp = {}
        for f in facts:
            seen_grp.setdefault(f["grp"], f["source"].rsplit(":column=", 1)[0])
        for g, src in seen_grp.items():
            entered.append({"where": g, "source": src})
        if span.get("n"):
            entered.append({"where": f"Sender of {span['n']} message(s) in the messaging database", "source": ends[0]["source"] if ends else None})
        for c in convs:
            entered.append({"where": f"Participant of conversation “{c['display']}”", "source": c["source"]})
        if pics:
            entered.append({"where": f"{len(pics)} picture reference(s) in the content-cache index", "source": pics[0]["source"]})
        if notes:
            entered.append({"where": f"Subject of {len(notes)} notification(s)", "source": notes[0]["_source"]})
        if their_stories:
            entered.append({"where": f"Owner of {len(their_stories)} story record(s)", "source": their_stories[0]["_source"]})
        charms, aura, score = [], [], None
        if self._has("a_social_features"):
            try:
                charms = self.q("""select display_name, description, charm_id, hidden, unviewed, _source from a_social_features
                                   where artifact='charm' and owner_id=? order by display_order""", (uid,))
                aura = self.q("""select gender, created, personality_profile_len, compatibility_profile_len, _source
                                 from a_social_features where artifact='aura' and (user_id=? or owner_id=?)""", (uid, uid))
            except sqlite3.Error:
                pass
        if user.get("is_owner") and self._has("a_core_user_store"):
            try:   # the owner's own score lives in core.db, not in the Friend table
                rows = self.q("""select property_no, value, _source from a_core_user_store where "group"='UserScore' order by cast(property_no as integer)""")
                tot = max(rows, key=lambda r: r["value"] or 0) if rows else None
                if tot:
                    score = {"total": tot["value"], "source": tot["_source"], "parts": rows}
            except sqlite3.Error:
                pass
        conv_streak = None
        for c in convs:
            if c["size"] <= 2 and c.get("streak_count"):
                conv_streak = {"count": c["streak_count"], "source": c["source"]}
        reacts = {"given": 0, "received": 0}
        try:
            reacts["given"] = self.db().execute("select count(*) from messages where reactions like ?", (f'%"user": "{uid}"%',)).fetchone()[0]
            reacts["received"] = self.db().execute("""select count(*) from messages where sender_id=? and reactions is not null
                                                      and reactions not in ('[]','null','')""", (uid,)).fetchone()[0]
        except sqlite3.Error:
            pass
        return {"account": self._account_view(uid), "user": user, "who": self.who(uid), "facts": facts, "pictures": pics, "conversations": convs,
                "charms": charms, "aura": aura, "owner_score": score, "conv_streak": conv_streak, "reactions": reacts,
                "signals": self.signals().get(uid, []), "group_stories": stories, "stories": their_stories,
                "story_excluded": next((x["source"] for x in self.story_audience()["excluded"] if x.get("id") == uid), None),
                "direct": direct, "exchange": exch, "entered": entered,
                "map_sharing": (self.map_sharing().get("friends") or {}).get(uid),
                "opens": self._merge_opens(direct),
                "calls": self.q("select * from calls where peer_id=? order by start_ts desc", (uid,)) if self._has("calls") else [],
                "stats": stats, "span": span, "places": places, "media": media, "timeline": timeline,
                "notifications": notes, "tag": self.tag_of("person", uid)}

    def person_xrefs(self, p):
        """Every artifact table that mentions this user id anywhere (cached)."""
        uid = p["id"]
        if not re.fullmatch(r"[0-9a-fA-F-]{16,40}", uid or ""):
            return {"items": []}
        if uid not in self._xref:
            hits = []
            for a in self.q("select name, title, category, columns from artifact_catalog"):
                cols = self._j(a["columns"]) or []
                if not cols:
                    continue
                try:
                    n = self.db().execute(f'select count(*) from "a_{a["name"]}" where ' +
                                          " or ".join(f'cast("{_qi(c)}" as text) like ?' for c in cols),
                                          [f"%{uid}%"] * len(cols)).fetchone()[0]
                except sqlite3.Error:
                    n = 0
                if n:
                    hits.append({"name": a["name"], "title": a["title"], "category": a["category"], "n": n})
            rec = self.db().execute("select count(*) from recovered where data like ?", (f"%{uid}%",)).fetchone()[0]
            self._xref[uid] = {"items": sorted(hits, key=lambda h: -h["n"]), "recovered_rows": rec}
        return self._xref[uid]

    def groups(self, p):
        """Group chats with their members, and group (custom) stories."""
        out = []
        for c in self.q("select * from conversations"):
            parts = self._j(c["participants"]) or []
            if c["kind"] != "Group" and len(parts) <= 2:
                continue
            extra = self._j(c.get("extra")) or {}
            meta = extra.get("metadata") or {}
            feed = extra.get("feed") or {}
            sent = {r["sender_id"]: r for r in self.q("""select sender_id, count(*) n, sum(recovery_status<>'live') rec,
                        min(created_ts) first_ts, max(created_ts) last_ts from messages where conv_id=? group by 1""", (c["conv_id"],))}
            members = []
            for u in dict.fromkeys(parts + [x for x in sent if x]):
                w = self.who(u)
                st = sent.get(u) or {}
                w.update(messages=st.get("n", 0), recovered=st.get("rec", 0) or 0, last_ts=st.get("last_ts"),
                         listed=u in parts, creator=u == meta.get("creator_pb_7_1"))
                members.append(w)
            out.append({"conv_id": c["conv_id"], "title": c["title"] or self.conv_title(c), "created_ts": c["created_ts"],
                        "creator": self.who(meta.get("creator_pb_7_1")) if meta.get("creator_pb_7_1") else None,
                        "added_to_feed_by": self.who(feed.get("feedItemCreator")) if feed.get("feedItemCreator") else None,
                        "members": members, "message_count": c["message_count"], "recovered_count": c["recovered_count"],
                        "media_count": c["media_count"], "first_msg_ts": c["first_msg_ts"], "last_msg_ts": c["last_msg_ts"],
                        "retention": self._j(c.get("retention")), "source": c["source"]})
        # A "group chat created" notice lists the members at creation.  It can survive (also as a recovered
        # record) when the conversation record itself is gone, and it adds the creation-time list to a known group.
        known = {g["conv_id"]: g for g in out}
        for m in self.q("""select id, conv_id, sender_id, created_ts, recovery_status, details, source from messages
                           where kind='status' and json_extract(details,'$.status_type')='GROUP_CHAT_CREATED' order by created_ts"""):
            gc = (self._j(m["details"]) or {}).get("group_created") or {}
            notice = {"message_id": m["id"], "created_ts": m["created_ts"], "recovered": m["recovery_status"] != "live", "source": m["source"],
                      "creator": self.who(gc["creator"]) if gc.get("creator") else None,
                      "members": [self.who(u) for u in gc.get("members") or []]}
            if m["conv_id"] in known:
                known[m["conv_id"]]["created_notice"] = notice
                continue
            sent = {r["sender_id"]: r for r in self.q("""select sender_id, count(*) n, sum(recovery_status<>'live') rec, max(created_ts) last_ts
                                                         from messages where conv_id=? group by 1""", (m["conv_id"],))}
            members = []
            for u in dict.fromkeys((gc.get("members") or []) + [x for x in sent if x]):
                w = self.who(u)
                st = sent.get(u) or {}
                w.update(messages=st.get("n", 0), recovered=st.get("rec", 0) or 0, last_ts=st.get("last_ts"),
                         listed=u in (gc.get("members") or []), creator=u == gc.get("creator"))
                members.append(w)
            tot = self.q("select count(*) n, sum(recovery_status<>'live') rec, min(created_ts) a, max(created_ts) b from messages where conv_id=?", (m["conv_id"],))[0]
            g = {"conv_id": m["conv_id"], "title": gc.get("name") or "Group known only from its creation notice", "created_ts": m["created_ts"],
                 "creator": notice["creator"], "added_to_feed_by": None, "members": members, "message_count": tot["n"],
                 "recovered_count": tot["rec"] or 0, "media_count": None, "first_msg_ts": tot["a"], "last_msg_ts": tot["b"],
                 "retention": None, "source": m["source"], "created_notice": notice, "trace_only": True}
            out.append(g)
            known[m["conv_id"]] = g
        stories = []
        if self._has("a_stories"):
            try:
                stories = self.q("""select story_id, display_name, mob_display_name, mob_creator_user_id, mob_creator_display_name,
                                    mob_creator_username, mob_created, is_postable, cached_story_snaps, latest_post_time_from_seq,
                                    _source from a_stories where kind=1 order by mob_created desc""")
                for st in stories:
                    st["creator"] = self.who(st["mob_creator_user_id"]) if st.get("mob_creator_user_id") else None
            except sqlite3.Error:
                stories = []
        return {"groups": out, "group_stories": stories}

    # ------------------------------------------------------------ focused message lists
    MSG_VIEWS = {
        "all": ("1=1", "All messages"),
        "saved": ("is_saved=1", "Messages saved in chat"),
        "reactions": ("reactions is not null and reactions not in ('[]','null','')", "Messages with reactions"),
        "replies": ("quoted_server_id is not null and quoted_server_id>0", "Replies to another message"),
        "status": ("kind='status'", "Status events"),
        "shares": ("kind in ('share','story_reply','creative_tool_item','map_reaction','sticker','notification_item')", "Shares, stickers and story replies"),
        "links": ("details like '%\"links\"%'", "Messages containing a web address"),
        "texts": ("kind='text'", "Chat texts"),
        "recovered": ("recovery_status<>'live'", "Recovered messages"),
        "replayed": ("other_lists like '%replayed_by%'", "Snaps that were replayed"),
        "captures": ("content_type in (9,10,11)", "Screenshot, screen-recording and save notices"),
        "unopened": ("kind in ('snap','media') and coalesce(read_ts,0)=0 and sender_id<>(select value from meta where key='owner_user_id') and recovery_status='live'",
                     "Snaps the owner has not opened"),
        "notopenedbythem": ("kind in ('snap','media') and coalesce(read_ts,0)=0 and sender_id=(select value from meta where key='owner_user_id') and recovery_status='live'",
                            "Sent snaps with no open recorded"),
        "erased": ("kind='status' and json_extract(details,'$.status_type')='MESSAGE_ERASE'", "“Deleted a chat” notices"),
        "voicenotes": ("kind='voice_note'", "Voice notes"),
        "inmemories": ("captured_ts in (select cast(snap_capture_time as integer) from c.a_memories)", "Snaps also saved to Memories"),
        "captions": ("kind='snap' and json_extract(details,'$.captions') is not null", "Snaps with caption text"),
        "placetags": ("kind='snap' and json_extract(details,'$.place_stickers') is not null", "Snaps with a place sticker"),
        "lenses": ("kind='snap' and json_extract(details,'$.lens_ids') is not null", "Snaps made with a lens"),
        "missedcalls": ("content_type in (12,13)", "Missed-call notices in chat"),
        "located": ("source in (select 'databases/arroyo.db:conversation_message:rowid=' || substr(source, 42) from locations "
                    "where source like 'databases/arroyo.db:conversation_message:%')", "Snaps carrying a location"),
    }

    def msglist(self, p):
        view = p.get("view") or "saved"
        if view not in self.MSG_VIEWS:
            view = "saved"
        cond, title = self.MSG_VIEWS[view]
        sl = self.slim()
        where, args = [f"v_{view}"], []
        if p.get("conv"):
            where.append("conv_id=?"); args.append(p["conv"])
        if p.get("sender"):
            where.append("sender_id=?"); args.append(p["sender"])
        if p.get("status"):
            where.append("recovery_status=?"); args.append(p["status"])
        if p.get("kind"):
            where.append("kind=?"); args.append(p["kind"])
        if p.get("from"):
            where.append("created_ts>=?"); args.append(int(p["from"]))
        if p.get("to"):
            where.append("created_ts<=?"); args.append(int(p["to"]))
        if p.get("media") == "1":
            where.append("media_count>0")
        off, lim = int(p.get("offset") or 0), min(int(p.get("limit") or 200), 5000)
        cols = """id, conv_id, sender_id, created_ts, kind, text, summary, is_saved, saved_by, seen_by, reactions,
                  quoted_server_id, recovery_status, origin, details, other_lists, source"""
        if p.get("q"):   # free text needs the full rows
            w = " and ".join([cond] + where[1:] + ["(text like ? or summary like ? or details like ?)"])
            a2 = args + [f"%{p['q']}%"] * 3
            total = self.db().execute(f"select count(*) from messages where {w}", a2).fetchone()[0]
            rows = self.q(f"select {cols} from messages where {w} order by created_ts desc limit ? offset ?", a2 + [lim, off])
        else:
            w = " and ".join(where)
            total = sl.execute(f"select count(*) from mem.msg where {w}", args).fetchone()[0]
            ids = [r[0] for r in sl.execute(f"select id from mem.msg where {w} order by created_ts desc limit ? offset ?", args + [lim, off])]
            rows = self.q(f"select {cols} from messages where id in ({','.join('?' * len(ids))}) order by created_ts desc", ids) if ids else []
        titles: Dict[str, str] = {}

        def conv_name(cid):
            if cid not in titles:
                c = self.q("select conv_id, title, kind, participants from conversations where conv_id=?", (cid,))
                titles[cid] = self.conv_title(c[0]) if c else (cid or "")[:8]
            return titles[cid]
        for r in rows:
            r["sender"] = self.who(r["sender_id"])
            for k in ("saved_by", "seen_by", "reactions", "details", "other_lists"):
                r[k] = self._j(r[k])
            if r["saved_by"]:
                r["saved_by"] = [self.who(u) for u in r["saved_by"]]
            if r["reactions"]:
                for x in r["reactions"]:
                    x["who"] = self.who(x.get("user"))
            ol = r.pop("other_lists") or {}
            r["replayed_by"] = [self.who(u) for u in ol.get("replayed_by", [])]
            d = self._enrich(r.pop("details") or {})
            r["status_type"] = d.get("status_type")
            r["capture"] = d.get("capture")
            r["save"] = d.get("save")
            r["places"] = [x.get("name") for x in d.get("place_stickers") or []]
            r["lenses"] = d.get("lenses")
            r["group_members"] = len((d.get("group_created") or {}).get("members") or []) or None
            r["replays"] = d.get("replays")
            r["strings"] = [x for x in (d.get("strings") or []) if isinstance(x, str)][:6]
            r["conversation"] = conv_name(r["conv_id"])
        by_conv = [dict(r) for r in sl.execute(f"select conv_id, count(*) n from mem.msg where v_{view} group by 1 order by 2 desc")]
        for c in by_conv:
            c["name"] = conv_name(c["conv_id"])
        cr = sl.execute("select " + ", ".join(f"sum(v_{k})" for k in self.MSG_VIEWS) + " from mem.msg").fetchone()
        counts = {k: (cr[i] or 0) for i, k in enumerate(self.MSG_VIEWS)}
        return {"view": view, "title": title, "total": total, "rows": rows, "by_conversation": by_conv, "counts": counts}

    # ------------------------------------------------------------ media fetched from Snapchat's servers (opt-in)
    def _attach_remote(self, media_rows, full=False):
        """Add the server-recovery record (if any) to message media rows."""
        got = self.remote.get([m.get("media_id") for m in media_rows])
        for m in media_rows:
            r = got.get(m.get("media_id"))
            if not r:
                continue
            for k in ("members", "headers", "tried"):
                r[k] = self._j(r.get(k))
            m["remote"] = r if full else {k: r[k] for k in ("status", "type", "path", "members", "server_last_modified", "fetched_utc")}

    def remote_status(self, p):
        """What a download could ask for, what has been answered so far, and how the last run ended."""
        saved = self._saved_object_ids()                  # shown on the Memories and My Eyes Only pages, not counted here
        owner, status = self.owner, {m: s for m, s in self.remote.statuses().items() if m not in saved}
        pool = dict.fromkeys(("all", "missing", "deleted", "with_stored_address", "received", "sent", "conversation"), 0)
        todo = dict.fromkeys(pool, 0)                     # of these, the ones the next run would ask for
        for mid, *group in self.db().execute("""
                select mm.media_id, 1, max(mm.file_relpath is null), max(m.recovery_status<>'live'), max(coalesce(mm.url,'')<>''),
                       max(m.sender_id is not ?), max(m.sender_id is ?), max(m.conv_id is ?)
                from message_media mm join messages m on m.id=mm.message_id
                where mm.media_id is not null and mm.key_b64 is not null and mm.iv_b64 is not null group by 1""",
                (owner, owner, p.get("conv") or "")):
            ask = status.get(mid, "failed") == "failed"
            for k, member in zip(pool, group):
                pool[k] += member
                todo[k] += member and ask
        return {"summary": self.remote.summary(exclude=saved), "pool": pool, "todo": todo, "attempted": len(status),
                "saved": self._saved_totals(), "job": self.remote_job(p), "last_run": self._last_run()}

    def _last_run(self) -> Optional[Dict]:
        """How the last download run of this case ended.  Read from the custody log, so it outlives the program."""
        row = self.q("select ts, action, detail from custody where action like 'remote-media-fetch%' order by seq desc limit 1")
        if not row or self._job.get("running"):
            return None
        d = self._j(row[0]["detail"]) or {}
        out = {"ts": row[0]["ts"], **{k: d.get(k) for k in ("started", "scope", "conversation", "items", "recovered", "left", "outcome", "message")}}
        if row[0]["action"] == "remote-media-fetch-started":
            out.update(outcome="cut off", message="The program was closed while this run was going. Everything it had already fetched is kept.")
        elif not out["outcome"]:                          # logged by a version before 1.3.1
            out.update(outcome="no connection" if d.get("stopped") else "finished", message=str(d.get("stopped") or ""), items=d.get("asked"))
        return out

    def remote_job(self, p=None):
        """The download run now going, or how the last one of this session ended.  Asked for about once a second."""
        return {**self._job, "now": time.time()}

    def remote_media(self, p):
        """Recovered files, each with the first message that carries it; newest message first."""
        offset, limit = max(0, int(p.get("offset") or 0)), min(500, max(1, int(p.get("limit") or 120)))
        if not self.remote.exists():
            return {"total": 0, "rows": []}
        c = self.remote.db()
        saved = self._saved_object_ids()                  # a Memory or a vault item is shown on its own page
        recs = {r["media_id"]: dict(r) for r in c.execute("select media_id, type, path, members, plain_size from remote_media where status='recovered'")
                if r["media_id"] not in saved}
        c.close()
        first: Dict[str, Dict] = {}
        for r in self.db().execute("""select mm.media_id, m.id, m.conv_id, m.sender_id, m.created_ts, m.recovery_status from message_media mm
                                      join messages m on m.id=mm.message_id where mm.media_id is not null order by m.created_ts"""):
            if r[0] in recs and r[0] not in first:
                first[r[0]] = {k: r[k] for k in ("id", "conv_id", "sender_id", "created_ts", "recovery_status")}
        order = sorted(recs, key=lambda m: (-(first.get(m, {}).get("created_ts") or 0), m))
        rows = []
        for mid in order[offset:offset + limit]:
            r, m = recs[mid], first.get(mid)
            r["members"] = [{k: x.get(k) for k in ("role", "type", "path")} for x in self._j(r["members"]) or []]
            r["message"], r["sender"] = m, self.who(m["sender_id"]) if m else None
            rows.append(r)
        return {"total": len(order), "rows": rows}

    def remote_fetch(self, body):
        """Start a download run in the background.  Requires the explicit acknowledgement flag."""
        if not body.get("acknowledged"):
            return {"error": "The examiner must confirm that the tool may contact Snapchat's servers."}
        if self._job.get("running"):
            return {"error": "A download run is already in progress."}
        scope = body.get("scope") if body.get("scope") in ("missing", "deleted", "all", "memories", "vault") else "missing"
        try:                                   # no number given means "all of them"; the run can be stopped at any time
            limit = max(1, int(body.get("limit"))) if body.get("limit") else None
        except (TypeError, ValueError):
            limit = None
        conv, mid = body.get("conv") or None, body.get("message_id") or None
        job = self._job = {"id": secrets.token_hex(4), "running": True, "state": "starting", "why": "", "next_try": None, "done": 0, "total": None,
                           "recovered": 0, "not_on_server": 0, "undecryptable": 0, "failed": 0, "left": None, "bytes": 0,
                           "scope": scope, "conv": conv, "message_id": mid, "limit": limit, "label": str(body.get("label") or "")[:120],
                           "started": time.time(), "finished": None, "outcome": None, "message": ""}
        self._job_stop = False

        def tell(d):
            job.update(state=d["state"], why=d["why"], next_try=time.time() + d["wait_s"] if d["wait_s"] else None,
                       done=d["done"], total=d["total"], recovered=d["recovered"], not_on_server=d["not on server"],
                       undecryptable=d["undecryptable"], failed=d["failed"], left=d["total"] - d["done"] + d["failed"], bytes=d["bytes"])

        def work():
            from .. import remote
            end = {"outcome": "error"}
            try:
                r = remote.run(self.case_dir, scope=scope, conv=conv, message_id=mid, limit=limit or 10 ** 9,
                               retry_failed=bool(body.get("retry_failed")), tell=tell, stop=lambda: self._job_stop)
                end = {k: r[k] for k in ("outcome", "message", "left")}
            except Exception as e:             # shown to the examiner; the run has logged its own end
                end["message"] = f"{type(e).__name__}: {e}"
            finally:
                job.update(end, state="ended", why="", next_try=None, finished=time.time())
                job["running"] = False
        self._job_thread = threading.Thread(target=work, daemon=True, name="snapinsight-download")
        self._job_thread.start()
        return {"ok": True}

    @property
    def downloading(self) -> bool:
        return bool(self._job.get("running"))

    def stop_download(self, wait: float = 0) -> bool:
        """Ask a running download to stop.  With ``wait`` seconds, also wait for it to end and log itself."""
        self._job_stop = True
        t = self._job_thread
        if t is not None and wait:
            t.join(wait)
        return t is None or not t.is_alive()

    def export_package(self, body):
        """Start writing an HTML export package in the background (see snapinsight/export_package.py)."""
        if (getattr(self, "_export", None) or {}).get("running"):
            return {"error": "An export is already being written."}
        out_parent = os.path.join(self.case_dir, "exports")
        os.makedirs(out_parent, exist_ok=True)
        convs = [c for c in (body.get("convs") or []) if isinstance(c, str)]
        job = {"running": True, "step": "Starting", "started": __import__("time").time(), "result": None, "error": None, "folder": out_parent}
        self._export = job

        def work():
            from .. import export_package
            try:
                job["result"] = export_package.build(self.case_path, out_parent, conversations=convs or None,
                                                     date_from=int(body["from"]) if body.get("from") else None,
                                                     date_to=int(body["to"]) if body.get("to") else None,
                                                     include_media=body.get("media", True) is not False, include_recovered=body.get("recovered", True) is not False,
                                                     make_zip=bool(body.get("zip")), zone=zone_rules(body.get("tz") or body.get("tzmin")), tz_label=str(body.get("tzlabel") or "UTC")[:60],
                                                     examiner=str(body.get("examiner") or "")[:120], progress=lambda s: job.__setitem__("step", s))
            except Exception as e:      # reported to the examiner; nothing is left half-claimed
                import traceback
                job["error"] = f"{type(e).__name__}: {e}"
                job["trace"] = traceback.format_exc()[-2000:]
            finally:
                job["running"] = False
        threading.Thread(target=work, daemon=True, name="snapinsight-export").start()
        return {"ok": True, "folder": out_parent}

    def export_status(self, p):
        j = dict(getattr(self, "_export", None) or {"running": False})
        j.pop("trace", None)
        return j

    def remote_stop(self, body):
        self.stop_download()
        return {"ok": True}

    # ------------------------------------------------------------ My Eyes Only (see snapinsight/vault.py)
    VAULT_FIELDS = {"hash": "hashed_passcode", "master_key": "master_key", "master_key_iv": "master_key_iv", "passcode": "passcode"}
    VAULT_FIELD_NAMES = {"hashed_passcode": "passcode hash", "master_key": "master key", "master_key_iv": "master key IV", "passcode": "passcode"}

    def _vault_records(self) -> List[Dict]:
        if not self.q("select 1 from sqlite_master where type='table' and name='vault_records'"):
            return []                                    # a case made before 1.3.1
        return self.q("select * from vault_records order by id")

    @staticmethod
    def _shown(value, raw_bytes: Optional[int] = None) -> Dict:
        """What a page may know about a secret without being given it."""
        if not value:
            return {"present": False}
        out = {"present": True, "length": len(value), "fingerprint": hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:12]}
        if raw_bytes:
            out["bytes"] = raw_bytes
        return out

    def vault(self, p):
        """The vault for the My Eyes Only page: records, items and the state of any search.  No hash, key or passcode
        is in this answer; a page asks for one value at a time with a POST (vault_reveal)."""
        from .. import vault as V
        summary = self._j(self.meta("vault")) or {}
        records = []
        for r in self._vault_records():
            done = self._j(r["search"]) or {}
            code = r["passcode"]
            pc = ({"state": "found", "kind": self._passcode_kind(code)} if code
                  else {"state": done.get("outcome") or "not searched"})
            # The order of candidates is public, so the place and the time at which a passcode was found would give it
            # away.  They are told only with the passcode itself (vault_reveal).
            told = ("of", "engine", "method", "utc") if code else ("tried", "of", "seconds", "engine", "method", "utc")
            pc.update({k: done[k] for k in told if done.get(k) is not None})
            records.append({"id": r["id"], "state": r["state"], "cost": r["cost"], "copies": r["copies"], "source": r["source"],
                            "locations": self._j(r["locations"]) or [], "hash": self._shown(r["hashed_passcode"]),
                            "master_key": self._shown(r["master_key"], 32), "master_key_iv": self._shown(r["master_key_iv"], 16),
                            "passcode": pc})
        items = []
        if self._has_col("a_memories", "snap_id") and self._has_col("a_memories", "is_private"):
            objects = self._memory_objects(private_only=True)
            deleted = "has_deleted" if self._has_col("a_memories", "has_deleted") else "0"
            cached = self._memory_file_links()["by_snap"]          # the item's picture or video, when the phone still holds it
            for m in self.q(f"select * from a_memories where is_private in (1, '1') and coalesce({deleted}, 0) in (0, '0')"):
                try:
                    cap = int(float(m.get("snap_capture_time") or m.get("capture_ts") or m.get("create_time") or 0)) or None
                    mt = int(m["media_type"]) if m.get("media_type") not in (None, "") else None
                except (TypeError, ValueError):
                    cap, mt = None, None
                items.append({"snap_id": m.get("snap_id"), "captured_ts": cap, "saved_ts": m.get("create_time"), "time_zone": m.get("time_zone_id"),
                              "type": self.MEMORY_TYPE.get(mt, ""), "format": m.get("format"), "width": m.get("width"), "height": m.get("height"),
                              "duration": m.get("duration"), "favorite": m.get("is_favorite") in (1, "1"),
                              "has_wrapped_key": m.get("has_encrypted_media_key") in (1, "1"), "has_clear_key": m.get("has_media_key") in (1, "1"),
                              "moved_from": m.get("copy_from_snap_id") or None, "objects": objects.get(m.get("snap_id"), []),
                              "files": cached.get(m.get("snap_id"), []), "no_limit": m.get("is_infinite_duration") in (1, "1"),
                              "source": m.get("_source")})
            items.sort(key=lambda x: -(x["captured_ts"] or 0))
        return {"set_up": bool(summary.get("set_up")), "summary": summary, "records": records, "items": items,
                "engines": V.engines(), "passphrase_rule": V.PASSPHRASE_RULE, "job": self.vault_job(p)}

    def _vault_row(self, body) -> Optional[Dict]:
        try:
            rid = int(body.get("id"))
        except (TypeError, ValueError):
            return None
        return next((r for r in self._vault_records() if r["id"] == rid), None)

    def _vault_write(self, rec_id: int, passcode: Optional[str], search: Optional[Dict], action: str, detail: Dict):
        """Keep a result in the case and log it.  The log names the record by a fingerprint of its hash, never a secret."""
        from ..case import Case, jdump as _dump
        case = Case(self.case_path)
        try:
            if search is not None:
                case.db.execute("update vault_records set passcode=coalesce(?, passcode), search=? where id=?",
                                (passcode, _dump(search), rec_id))
            case.custody(action, detail)
            case.commit()
        finally:
            case.close()

    @staticmethod
    def _passcode_kind(code: str) -> str:
        """The class of a passcode, for a list: never its length beyond what the class says."""
        return "a four-digit passcode" if len(code) == 4 and code.isdigit() else "a passphrase"

    def vault_reveal(self, body):
        """One secret of one vault record, for a field the examiner chose to show, copy or save."""
        rec, col = self._vault_row(body), self.VAULT_FIELDS.get(str(body.get("field")))
        if not rec or not col:
            return {"error": "unknown record or field"}
        if not rec[col]:
            return {"value": rec[col]}
        about = {"record": rec["id"], "state": rec["state"], "hash_fingerprint": self._shown(rec["hashed_passcode"]).get("fingerprint")}
        if body.get("purpose") == "export" and col == "hashed_passcode":
            self._vault_write(rec["id"], None, None, "vault-hash-exported",
                              {**about, "format": "bcrypt, as stored", "note": "the passcode hash left the tool at the examiner's request"})
        else:       # shown on the screen or copied: the log says which value and when, never the value
            self._vault_write(rec["id"], None, None, "vault-secret-shown",
                              {**about, "field": self.VAULT_FIELD_NAMES[col], "note": "shown or copied at the examiner's request; the value is not written to this log"})
        if col == "passcode":       # with the passcode itself: where in the list it stood, which says as much as the passcode
            done = self._j(rec["search"]) or {}
            return {"value": rec[col], "found_at": {k: done[k] for k in ("tried", "of", "seconds", "basis") if done.get(k) is not None}}
        return {"value": rec[col]}

    def _vault_hints(self) -> List[str]:
        """The account's own details, from which people often take a code: date of birth, phone numbers, names."""
        out: List[str] = []
        for u in self.q("select username, display_name, birthday, phone from users where is_owner=1"):
            out += [str(v) for v in u.values() if v]
        if self._has_col("a_account_fields", "value"):
            for r in self.q("select field, value from a_account_fields"):
                if re.search(r"birth|phone|mobile|year|user", str(r.get("field") or ""), re.I) and r.get("value"):
                    out.append(str(r["value"]))
        return out

    def vault_job(self, p=None):
        return {**getattr(self, "_vault_search", {"running": False}), "now": time.time()}

    def vault_stop(self, body=None):
        stop = getattr(self, "_vault_stop", None)
        if stop is not None:
            stop.set()
        return {"ok": True}

    @property
    def searching_vault(self) -> bool:
        return bool(getattr(self, "_vault_search", {}).get("running"))

    def stop_vault_search(self, wait_s: float = 20) -> bool:
        """End a running passcode search and wait until it has written its end to the custody log.  -> it has ended."""
        if not self.searching_vault:
            return True
        self.vault_stop()
        end = time.time() + wait_s
        while self.searching_vault and time.time() < end:
            time.sleep(0.05)
        return not self.searching_vault

    def vault_search(self, body):
        """Search for the passcode of one record in the background.  Without ``candidates`` (text, one per line) every
        four-digit code is tried: numbers from the account's own details first, then the usual choices, then the rest."""
        from .. import vault as V
        if getattr(self, "_vault_search", {}).get("running"):
            return {"error": "A search is already running."}
        rec = self._vault_row(body)
        if not rec or not rec["hashed_passcode"]:
            return {"error": "unknown record"}
        text = body.get("candidates")
        if isinstance(text, str) and text.strip():
            seen, cands = set(), []
            for line in text.replace("\r", "").split("\n")[:2_000_000]:
                if line and line not in seen and len(line) <= 256:
                    seen.add(line)
                    cands.append((line, "from the list the examiner gave"))
            method = "list given by the examiner"
        else:
            cands, method = V.four_digit_candidates(self._vault_hints()), "every four-digit code"
        engine = body.get("engine") if body.get("engine") in V.engines() else V.engines()[0]
        stop = self._vault_stop = threading.Event()
        job = self._vault_search = {"id": secrets.token_hex(4), "running": True, "record": rec["id"], "method": method, "engine": engine,
                                    "tried": 0, "of": len(cands), "started": time.time(), "finished": None, "outcome": None, "rate": None,
                                    "kind": None, "message": ""}

        def progress(tried, of):
            took = time.time() - job["started"]
            job.update(tried=tried, rate=round(tried / took, 1) if took > 0.2 else None)

        def work():
            res = {"found": None, "tried": 0, "of": len(cands), "cancelled": False, "seconds": 0.0, "engine": engine, "basis": None}
            try:
                res = V.search(rec["hashed_passcode"], cands, progress=progress, stop=stop, engine=engine)
                outcome = "found" if res["found"] else ("stopped" if res["cancelled"] else "not found")
                kept = {"outcome": outcome, "kind": V.describe(res), "tried": res["tried"], "of": res["of"], "seconds": res["seconds"],
                        "engine": res["engine"], "basis": res["basis"], "method": method,
                        "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                logged = {"record": rec["id"], "state": rec["state"], "hash_fingerprint": self._shown(rec["hashed_passcode"])["fingerprint"],
                          "method": method, "candidates": res["of"], "outcome": outcome, "engine": res["engine"],
                          "kind": self._passcode_kind(res["found"]) if res["found"] else kept["kind"]}
                if res["found"]:    # where and when it was found would give it away: the order of candidates is public
                    logged["note"] = ("computed on this computer from the stored hash; the passcode is not written to this log, "
                                      "nor is its place among the candidates or the time it took")
                else:
                    logged.update(tried=res["tried"], seconds=res["seconds"],
                                  note="computed on this computer from the stored hash")
                self._vault_write(rec["id"], res["found"], kept, "vault-passcode-search", logged)
                job.update(outcome=outcome, kind=logged["kind"], tried=None if res["found"] else res["tried"], message="")
            except Exception as e:                       # shown to the examiner
                job.update(outcome="error", message=f"{type(e).__name__}: {e}")
            finally:
                end = time.time()           # a found passcode leaves no duration behind either: it would place it in the list
                job.update(running=False, finished=end, **({"started": end, "rate": None} if job.get("outcome") == "found" else {}))
        threading.Thread(target=work, daemon=True, name="snapinsight-vault-search").start()
        return {"ok": True}

    def vault_check(self, body):
        """Is this the passcode?  For one the examiner was given (by the account holder, or from other evidence)."""
        from .. import vault as V
        rec, code = self._vault_row(body), body.get("passcode")
        if not rec or not rec["hashed_passcode"] or not isinstance(code, str) or not code or len(code) > 256:
            return {"error": "unknown record, or no passcode given"}
        engine = body.get("engine") if body.get("engine") in V.engines() else V.engines()[0]
        ok = V.check(code, rec["hashed_passcode"], engine=engine)
        about = {"record": rec["id"], "state": rec["state"], "hash_fingerprint": self._shown(rec["hashed_passcode"])["fingerprint"],
                 "outcome": "matches" if ok else "does not match", "engine": engine,
                 "note": "a passcode given to the examiner was compared with the stored hash; it is not written to this log"}
        if ok:
            self._vault_write(rec["id"], code, {"outcome": "found", "kind": self._passcode_kind(code), "of": 1, "engine": engine,
                                                "method": "given to the examiner and checked",
                                                "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
                              "vault-passcode-check", about)
        else:
            self._vault_write(rec["id"], None, None, "vault-passcode-check", about)
        return {"match": ok}

    # ------------------------------------------------------------ deleted content and the traces it leaves
    def traces(self, p):
        if getattr(self, "_traces", None) is not None:
            return self._traces
        sl = self.slim()
        names: Dict[str, str] = {}

        def conv_name(cid):
            if cid not in names:
                c = self.q("select conv_id, title, kind, participants from conversations where conv_id=?", (cid,))
                names[cid] = self.conv_title(c[0]) if c else None
            return names[cid]
        rec = self._sq("""select kind, count(*) n from mem.msg where recovery_status<>'live' group by 1 order by 2 desc""")
        origin = self._sq("select origin, confidence, count(*) n from mem.msg where recovery_status<>'live' group by 1,2 order by 3 desc")
        rec_conv = self._sq("""select conv_id, count(*) n, min(created_ts) first_ts, max(created_ts) last_ts from mem.msg
                              where recovery_status<>'live' group by 1 order by 2 desc limit 40""")
        for r in rec_conv:
            r["name"] = conv_name(r["conv_id"]) or (r["conv_id"] or "")[:8]
        # numbering gaps: server message numbers run per conversation in time order
        gaps = []
        pairs_ok = pairs_bad = 0
        cur = None   # one ordered pass over the narrow index instead of one query per conversation

        def close(c):
            if c and c["n"] > 1:
                missing = c["hi"] - c["lo"] + 1 - c["have"]
                if missing > 0:
                    gaps.append({"conv_id": c["id"], "name": conv_name(c["id"]) or c["id"][:8], "lowest": c["lo"], "highest": c["hi"],
                                 "stored": c["have"], "missing": missing, "before_first": c["lo"] - 1, "largest": c["big"]})
        for r in sl.execute("""select conv_id, server_message_id s, created_ts t, recovery_status st from mem.msg
                               where server_message_id>0 order by conv_id, server_message_id, (recovery_status<>'live')"""):
            if cur is None or cur["id"] != r["conv_id"]:
                close(cur)
                cur = {"id": r["conv_id"], "lo": r["s"], "hi": r["s"], "have": 1, "n": 1, "big": None, "prev": r}
                continue
            cur["n"] += 1
            prev = cur["prev"]
            if r["s"] != prev["s"]:
                cur["have"] += 1
                cur["hi"] = r["s"]
                if r["st"] == "live" and prev["st"] == "live":
                    if r["t"] >= prev["t"]:
                        pairs_ok += 1
                    else:
                        pairs_bad += 1
                miss = r["s"] - prev["s"] - 1
                if miss > 0 and (cur["big"] is None or miss > cur["big"]["missing"]):
                    cur["big"] = {"missing": miss, "after_no": prev["s"], "before_no": r["s"], "after_ts": prev["t"], "before_ts": r["t"]}
                cur["prev"] = r
        close(cur)
        gaps.sort(key=lambda g: -g["missing"])
        ids = [r[0] for r in sl.execute("""select m.id from mem.msg m where m.quoted_server_id>0 and not exists(
                                             select 1 from mem.msg x where x.conv_id=m.conv_id and x.server_message_id=m.quoted_server_id)""")]
        dangling = self.q(f"""select id, conv_id, sender_id, created_ts, kind, text, summary, quoted_server_id, recovery_status, source
                              from messages where id in ({','.join('?' * len(ids))}) order by created_ts desc""", ids) if ids else []
        for m in dangling:
            m["sender"] = self.who(m["sender_id"]); m["conversation"] = conv_name(m["conv_id"])
        notif = []
        if self._has("a_notifications"):
            try:
                notif = self.q("""select received_ts, type, title, body, conversation_id, arroyo_message_id, subject_user_id, _source
                                  from a_notifications where message_present_in_arroyo=0 order by received_ts desc""")
                for n in notif:
                    n["conversation"] = conv_name(n["conversation_id"]) if n.get("conversation_id") else None
                    n["subject"] = self.who(n["subject_user_id"]) if n.get("subject_user_id") else None
            except sqlite3.Error:
                notif = []
        ids = [r[0] for r in sl.execute("select id from mem.msg where kind='empty' or state not in ('COMMITTED') order by created_ts desc limit 200")]
        unread = self.q(f"""select id, conv_id, sender_id, created_ts, kind, state, recovery_status, source from messages
                            where id in ({','.join('?' * len(ids))}) order by created_ts desc""", ids) if ids else []
        for m in unread:
            m["sender"] = self.who(m["sender_id"]); m["conversation"] = conv_name(m["conv_id"])
        turn = {"total": 0, "known": 0, "only": [], "types": []}
        if self._has("a_turn_events"):
            try:
                turn["total"] = self.db().execute("select count(distinct conversation_id) from a_turn_events").fetchone()[0]
                turn["known"] = self.db().execute("""select count(distinct conversation_id) from a_turn_events
                                                     where conversation_id in (select conv_id from conversations)""").fetchone()[0]
                turn["types"] = self.q("""select turn_type t, count(*) n from a_turn_events
                                          where conversation_id not in (select conv_id from conversations) group by 1 order by 2 desc""")
                turn["only"] = self.q("""select conversation_id, group_concat(distinct turn_type) types, max(ts_ms) last_ms, min(_source) _source
                                         from a_turn_events where conversation_id not in (select conv_id from conversations)
                                         group by 1 order by 3 desc limit 300""")
                if self._has("a_sendto_timestamps"):   # a second, independent store that names the same conversations
                    st = {}
                    for r in self.q("""select conversation_id, kind, max(ts_ms) ms, min(_source) src from a_sendto_timestamps
                                       where conversation_id not in (select conv_id from conversations) group by 1, 2"""):
                        st.setdefault(r["conversation_id"], []).append({"kind": r["kind"], "ms": r["ms"], "source": r["src"]})
                    for x in turn["only"]:
                        x["sendto"] = st.get(x["conversation_id"], [])
                    turn["also_in_sendto"] = len(st)
                turn["with_messages"] = self.db().execute("""select count(distinct conversation_id) from a_turn_events
                                                             where conversation_id in (select distinct conv_id from messages)""").fetchone()[0]
            except sqlite3.Error:
                pass
        cat = {r["name"]: r["rows"] for r in self.q("select name, rows from artifact_catalog")}
        empty_convs = self.db().execute("select count(*) from conversations where message_count=0 and recovered_count=0").fetchone()[0]
        other = self.q("select status, count(*) n, count(distinct db) dbs from recovered group by 1")
        other_groups = recovered_groups.arrange(self.q("select db, tbl, status, count(*) n from recovered group by 1,2,3"))[1]
        self._traces = {
            "recovered": {"by_kind": rec, "by_origin": origin, "by_conversation": rec_conv,
                          "total": sum(r["n"] for r in rec)},
            "numbering": {"conversations": gaps[:200], "total_missing": sum(g["missing"] for g in gaps),
                          "conversations_with_gaps": len(gaps), "pairs_in_time_order": pairs_ok, "pairs_out_of_order": pairs_bad},
            "dangling_replies": dangling, "notifications": notif, "unreadable": unread, "turn": turn,
            "empty_conversations": empty_convs,
            "media": {"claims_without_file": cat.get("chat_media_claims_without_file", 0), "tombstones": cat.get("cache_tombstones", 0),
                      "referenced_only": self.db().execute("select count(*) from message_media where file_relpath is null").fetchone()[0]},
            "other_rows": other, "other_groups": other_groups, "calls_recovered": self.db().execute("select count(*) from calls where status<>'live'").fetchone()[0]
            if self._has("calls") else 0}
        return self._traces

    # ------------------------------------------------------------ calls
    def calls(self, p):
        if not self._has("calls"):
            return {"calls": [], "summary": [], "total": 0, "sync": []}
        where, args = ["1=1"], []
        for k in ("direction", "media", "result", "status"):
            if p.get(k):
                where.append(f"{k}=?"); args.append(p[k])
        if p.get("peer"):
            where.append("peer_id=?"); args.append(p["peer"])
        if p.get("from"):
            where.append("start_ts>=?"); args.append(int(p["from"]))
        if p.get("to"):
            where.append("start_ts<=?"); args.append(int(p["to"]))
        rows = self.q(f"select * from calls where {' and '.join(where)} order by start_ts desc", args)
        for r in rows:
            r["peer"] = self.who(r["peer_id"]) if r["peer_id"] else None
            r["raw"] = self._j(r["raw"])
            r["all_sources"] = self._j(r["all_sources"])
            if not r["peer"]:
                c = self.q("select conv_id, title, kind, participants from conversations where conv_id=?", (r["conv_id"],))
                r["conversation"] = self.conv_title(c[0]) if c else None
        summary = self.q("select direction, media, result, count(*) n, sum(duration_s) secs from calls group by 1,2,3 order by 4 desc")
        days = self.q("select date(start_ts/1000,'unixepoch') d, count(*) n from calls group by 1 order by 1")
        sync = self.q("select * from a_call_log_sync") if self._has("a_call_log_sync") else []
        tot = self.q("""select count(*) n, sum(status<>'live') recovered, sum(result='answered') answered,
                        sum(coalesce(duration_s,0)) secs, min(start_ts) first_ts, max(start_ts) last_ts,
                        count(distinct peer_id) people from calls""")[0]
        return {"calls": rows, "summary": summary, "days": days, "totals": tot, "sync": sync,
                "missed_notices": self.db().execute("select count(*) from messages where content_type in (12,13)").fetchone()[0]}

    def _sq(self, sql, args=()):
        return [dict(r) for r in self.slim().execute(sql, args)]

    # ------------------------------------------------------------ analytics
    def analytics(self, p):
        """Message volume by weekday/hour, month and type; optionally for one person."""
        zone = zone_rules(p.get("tz") or p.get("tzmin"))
        uid = p.get("uid")
        ck = (uid, tuple(zone))
        cache = self.__dict__.setdefault("_ancache", {})
        if ck in cache:
            return cache[ck]
        where, args = "created_ts>0", []
        if uid:
            convs = [c["conv_id"] for c in self.q("select conv_id, participants from conversations")
                     if uid in (self._j(c["participants"]) or []) and len(self._j(c["participants"]) or []) <= 2]
            marks = ",".join("?" * len(convs))
            where += f" and (sender_id=? or conv_id in ({marks}))" if convs else " and sender_id=?"
            args = [uid] + convs
        shift = f"({local_ms('created_ts', zone)} / 1000)"
        grid = self._sq(f"""select cast(strftime('%w', {shift}, 'unixepoch') as integer) dow,
                          cast(strftime('%H', {shift}, 'unixepoch') as integer) hour, count(*) n
                          from mem.msg where {where} group by 1,2""", args)
        months = self._sq(f"""select strftime('%Y-%m', {shift}, 'unixepoch') m, count(*) n, sum(recovery_status<>'live') rec,
                            sum(sender_id=?) by_owner from mem.msg where {where} group by 1 order by 1""", [self.owner] + args)
        days = self._sq(f"""select date({shift}, 'unixepoch') d, count(*) n, sum(recovery_status<>'live') rec
                          from mem.msg where {where} group by 1 order by 1""", args)
        kinds = self._sq(f"""select kind, count(*) n, sum(recovery_status<>'live') rec, sum(sender_id=?) by_owner
                           from mem.msg where {where} group by 1 order by 2 desc""", [self.owner] + args)
        tot = self._sq(f"""select count(*) n, sum(sender_id=?) by_owner, sum(recovery_status<>'live') rec, sum(is_saved=1) saved,
                         sum(kind='snap') snaps, sum(kind='text') texts, sum(media_count>0) with_media,
                         min(created_ts) first_ts, max(created_ts) last_ts, count(distinct date({shift}, 'unixepoch')) active_days
                         from mem.msg where {where}""", [self.owner] + args)[0]
        peak = max(days, key=lambda d: d["n"]) if days else None
        top = []
        if not uid:
            for c in self.q("""select conv_id, title, kind, participants, message_count, recovered_count, last_msg_ts
                               from conversations order by message_count + recovered_count desc limit 12"""):
                parts = [u for u in (self._j(c["participants"]) or []) if u != self.owner]
                st = self._sq("""select sum(sender_id=?) by_owner, count(*) n from mem.msg where conv_id=?""", (self.owner, c["conv_id"]))[0]
                top.append({"conv_id": c["conv_id"], "name": self.conv_title(c), "kind": c["kind"],
                            "peer": self.who(parts[0]) if len(parts) == 1 else None, "n": st["n"] or 0,
                            "by_owner": st["by_owner"] or 0, "recovered": c["recovered_count"]})
        cache[ck] = {"grid": grid, "months": months, "days": days, "kinds": kinds, "totals": tot, "peak": peak, "top": top}
        return cache[ck]

    # ------------------------------------------------------------ media recovery
    def media_recovery(self, p):
        """What happened to the media each message refers to."""
        per = self.q("""select m.conv_id, count(*) refs, sum(mm.file_relpath is not null) on_device,
                        sum(mm.file_relpath is null) missing, sum(m.recovery_status<>'live' and mm.file_relpath is not null) rec_with_media
                        from message_media mm join messages m on m.id=mm.message_id group by 1 order by 2 desc""")
        for c in per:
            x = self.q("select conv_id, title, kind, participants from conversations where conv_id=?", (c["conv_id"],))
            c["name"] = self.conv_title(x[0]) if x else (c["conv_id"] or "")[:8]
        tot = self.q("""select count(*) refs, sum(file_relpath is not null) on_device, sum(file_relpath is null) missing,
                        count(distinct message_id) messages from message_media""")[0]
        orphans = self.q("""select relpath, size, sha256, type, area, context, external_key, linked_kind, linked_id, message_id,
                            first_seen_ts, last_read_ts, deleted_ts, fragment, source from media_files
                            where message_id is null and context in ('chat_snap','snap','chat_media','chat_media_thumbnail')
                            order by first_seen_ts desc limit 300""")
        gone = self.db().execute("select rows from artifact_catalog where name='chat_media_claims_without_file'").fetchone()
        tomb = self.db().execute("select rows from artifact_catalog where name='cache_tombstones'").fetchone()
        dl = []
        if self._has("a_snap_download_status"):
            cols = self._cols("a_snap_download_status")
            col = next((c for c in ("download_status_name", "download_status", "status") if c in cols), None)
            if col:
                dl = self.q(f'select "{col}" s, count(*) n from a_snap_download_status group by 1 order by 2 desc')
        return {"totals": tot, "per_conversation": per, "orphans": orphans, "claims_without_file": gone[0] if gone else 0,
                "tombstones": tomb[0] if tomb else 0, "download_status": dl}

    # ------------------------------------------------------------ stories
    # The app's own names for what a story is (com.snap.modules.stories_rx.StoryType) and for a stored
    # Story.kind (defpackage/n731.java); used to say who a story was meant for.
    STORY_KIND_PLAIN = {"MY": "My Story", "MY_OVERRIDDEN_PRIVACY": "My Story (privacy overridden for this post)", "OUR": "Snap Map / Our Story (public)",
                        "BUSINESS": "Public profile story (public)", "SPOTLIGHT": "Spotlight (public)", "GROUP": "Private or custom story",
                        "FRIEND": "Friend's story"}

    def story_audience(self) -> Dict[str, Any]:
        """Who the owner's stories go to, and which private stories the owner was let into."""
        if getattr(self, "_aud", None) is not None:
            return self._aud
        out: Dict[str, Any] = {"my_story": None, "excluded": [], "postable": [], "private_in": [], "quick_add": None}
        if self._has("a_story_post_targets"):
            try:
                for r in self.q("select subtext, myStoryPrivacyOverride o, _source from a_story_post_targets where artifact='PostableStory' and subtext is not null"):
                    out["my_story"] = {"label": r["subtext"], "override": r["o"], "source": r["_source"]}
            except sqlite3.Error:
                pass
        if self._has("a_settings"):
            for r in self.q("select key, value, _source from a_settings where key in ('STORIES~MY_STORY_PRIVACY_CUSTOM_USER_BLACKLIST','SETTINGS~SEE_ME_IN_QUICK_ADD')"):
                if r["key"].endswith("BLACKLIST"):
                    try:
                        ids = [x.get("a") for x in json.loads(r["value"] or "[]") if isinstance(x, dict)]
                    except ValueError:
                        ids = []
                    out["excluded"] = [dict(self.who(u), source=r["_source"]) for u in ids if u]
                else:
                    out["quick_add"] = {"value": r["value"], "source": r["_source"]}
        cols = {c[1] for c in self.db().execute("pragma table_info(a_stories)")} if self._has("a_stories") else set()
        if {"kind_name", "is_postable", "mob_creator_user_id", "mob_display_name"} <= cols:   # a case without story tables has none of this
            priv = "mob_private_story" if "mob_private_story" in cols else "null"
            for r in self.q("""select kind_name, display_name, cached_story_snaps, latest_post_time_from_seq, _source from a_stories
                               where is_postable=1 or kind_name in ('MY','MY_OVERRIDDEN_PRIVACY','OUR','BUSINESS','SPOTLIGHT') order by kind"""):
                r["plain"] = self.STORY_KIND_PLAIN.get(r["kind_name"], r["kind_name"])
                out["postable"].append(r)
            for r in self.q(f"""select story_id, mob_display_name name, mob_creator_user_id creator, mob_created created, {priv} private_flag,
                                cached_story_snaps, first_post_time_from_seq, latest_post_time_from_seq, mob_member_user_ids members,
                                mob_group_story_type gtype, _source from a_stories where kind_name='GROUP' order by mob_created desc"""):
                r["creator_who"] = self.who(r["creator"]) if r.get("creator") else None
                r["by_owner"] = r.get("creator") == self.owner
                out["private_in"].append(r)
        self._aud = out
        return out

    # Settings shown on the Account page.  Each label is the app's own setting name put into plain words
    # (basis SCHEMA); nothing here is interpreted beyond that unless the note says so.
    ACCOUNT_SETTINGS = [
        ("Security", "IDENTITY~IS_SMS_TFA_ENABLED", "Two-factor sign-in by SMS", "bool", None),
        ("Security", "IDENTITY~IS_OTP_TFA_ENABLED", "Two-factor sign-in by authenticator app", "bool", None),
        ("Security", "IDENTITY~LOGIN_TIMESTAMP_MILLISECONDS", "Signed in on this device", "ms", None),
        ("Security", "IDENTITY~USER_ACTIVITY_INFO_LAST_ACTIVE_TIMESTAMP", "Last active", "ms", None),
        ("Privacy", "LOCATION~GHOST_MODE_STATE_CONFIG", "Ghost Mode (hide location on the Map)", "flag_time",
         "Stored as a flag and the time it was set; reading the flag as on/off is an interpretation."),
        ("Privacy", "LOCATION~LAST_PERSISTED_PREFERENCES_SOURCE", "Location settings last changed from", "text", None),
        ("Privacy", "SETTINGS~SEE_ME_IN_QUICK_ADD", "Shown to others in Quick Add", "bool", None),
        ("Privacy", "notificationPrivacy", "Notification privacy", "text", None),
        ("Privacy", "enableNotifications", "Notifications enabled", "text", None),
        ("Stories", "STORIES~STORY_TIMER_SELECTIONS", "How long My Story posts stay up", "json", None),
        ("Public profile and earnings", "SNAP_PRO~PROFILE_CREATION_ELIGIBLE", "Eligible to create a public profile", "bool", None),
        ("Public profile and earnings", "SNAP_PRO~IS_POPULAR_USER", "Marked as a popular user", "bool", None),
        ("Public profile and earnings", "SNAP_PRO~LAST_BUSINESS_PROFILE_SYNC_MS", "Public profile last synced", "ms", None),
        ("Public profile and earnings", "PAYOUTS~IS_USER_ELIGIBLE", "Eligible for payouts", "bool", None),
        ("Public profile and earnings", "PAYOUTS~CRYSTAL_EARNINGS", "Crystal earnings", "text", None),
        ("My Selfie and AI", "BLOOPS~BLOOPS_SELECTED_BODY_TYPE", "My Selfie (Cameos) body type", "text", None),
        ("My Selfie and AI", "BLOOPS~BLOOPS_ONE_PERSON_FRIEND_CAMEOS_NOTIFICATION_TIMESTAMP_MS", "Friend Cameos notice shown", "ms", None),
        ("My Selfie and AI", "DREAMS~MEMORIES_SCREEN_LAST_SEEN_TIMESTAMP", "AI Snaps (Dreams) screen last seen", "ms", None),
        ("Friends", "FRIENDING~SUGGESTED_FRIENDS_TAKEOVER_DISMISS_WITHOUT_ADD_COUNT", "Friend suggestions dismissed without adding", "text", None),
        ("Friends", "IDENTITY~PENDING_FRIEND_REQUEST_USER_IDS", "Pending friend requests (user IDs)", "text", None),
        ("Sharing", "SHARING~LAST_SELECTED_OFF_PLATFORM_DESTINATION", "Last place content was shared outside Snapchat", "text", None),
        ("Sharing", "SHARING~LAST_SELECTED_OFF_PLATFORM_DESTINATION_TIMESTAMP", "…at", "ms", None),
    ]
    ACCOUNT_LABELS = {"display_name": "Display name", "username": "Username", "user_id": "User ID", "date_of_birth": "Date of birth",
                      "birthday": "Birthday in the friends database", "email": "Email", "phone": "Phone",
                      "country_code": "Country", "bitmoji_avatar_id": "Bitmoji avatar ID", "login_username_typed": "Username typed at sign-in",
                      "last_login_ms": "Last sign-in (messaging core)", "first_login_on_device_ms": "First sign-in on this device",
                      "app_installed_ms": "App installed", "client_id_created_ms": "Client ID created", "account_record_time_ms": "Time in the account record",
                      "device_client_id": "Device client ID", "instance_uuid": "App instance ID", "advertising_id": "Advertising ID",
                      "one_tap_saved_logins": "Saved one-tap sign-ins"}

    def account(self, p):
        """The owner's account as the device records it: identity, security and privacy settings, each with its source."""
        if getattr(self, "_acct", None) is not None:
            return self._acct
        ident = []
        if self._has("a_account_summary"):
            for r in self.q("select key, value, source, basis from a_account_summary"):
                k = r["key"]
                if k.startswith("credential_present:"):
                    ident.append({"key": k, "label": "Credential present: " + k.split(":", 1)[1], "value": r["value"], "source": r["source"], "basis": r["basis"], "kind": "text"})
                    continue
                ident.append({"key": k, "label": self.ACCOUNT_LABELS.get(k, k.replace("_", " ")), "value": r["value"], "source": r["source"],
                              "basis": r["basis"], "kind": "ms" if k.endswith("_ms") else "text"})
        order = list(self.ACCOUNT_LABELS)
        ident.sort(key=lambda x: order.index(x["key"]) if x["key"] in order else 99)
        have = {}
        if self._has("a_settings"):
            keys = [k for _a, k, _l, _t, _n in self.ACCOUNT_SETTINGS]
            for r in self.q(f"select key, value, _source from a_settings where key in ({','.join('?' * len(keys))})", keys):
                have.setdefault(r["key"], r)
        settings = []
        for area, key, label, kind, note in self.ACCOUNT_SETTINGS:
            r = have.get(key)
            if not r or r["value"] in (None, ""):
                continue
            val, extra = r["value"], None
            if kind in ("json", "flag_time"):
                try:
                    j = json.loads(val)
                except ValueError:
                    j = None
                if kind == "flag_time" and isinstance(j, dict):
                    val, extra = ("On" if j.get("a") else "Off"), j.get("b")
                elif j is not None:
                    flat = [x for x in re.findall(r'"b":"?([A-Z_]{3,})"?|"a":"([A-Z_]{3,})"', val)]
                    val = ", ".join(sorted({a or b for a, b in flat})) or val
            settings.append({"area": area, "key": key, "label": label, "value": val, "time_ms": extra, "kind": kind, "note": note,
                             "source": r["_source"], "basis": "INFER" if kind == "flag_time" else "SCHEMA"})
        bloops = 0
        try:
            bloops = self.db().execute("select count(*) from media_files where area like 'Bloops%'").fetchone()[0]
        except sqlite3.Error:
            pass
        plus = None
        if self.owner:
            try:
                r = self.q("select raw, source from user_facts where user_id=? and field='isPlusSubscriber'", (self.owner,))
                plus = {"value": r[0]["raw"], "source": r[0]["source"]} if r else None
            except sqlite3.Error:
                pass
        core = []
        if self._has("a_core_user_store"):
            try:
                core = self.q("""select property_no, "group" grp, value_column, value, meaning_guess, _source from a_core_user_store
                                 where value_column<>'blobVal' order by cast(property_no as integer)""")
            except sqlite3.Error:
                core = []
        self._acct = {"owner": self.who(self.owner) if self.owner else None, "identity": ident, "settings": settings,
                      "audience": self.story_audience(), "bloops_files": bloops, "plus": plus, "core": core,
                      "not_on_device": ["The list of devices signed in to the account, with their IP addresses and places (Settings › Session management) is kept by Snapchat, not on the phone.",
                                        "The individual notification switches (Settings › Notifications) are not stored under readable names on the phone.",
                                        "Friends' birthdays are stored as day and month only; a birth year is stored for the account owner alone."]}
        return self._acct

    def stories(self, p):
        out: Dict[str, Any] = {"kinds": [], "stories": [], "snaps": [], "views": [], "total": 0}
        if not self._has("a_stories"):
            return out
        cols = self._cols("a_stories")
        need = {"kind_name", "display_name", "user_id", "cached_story_snaps", "latest_post_time_from_seq"}
        if not need <= cols:          # a stories table from an older or partial parse: show nothing rather than fail
            out["note"] = "The stories table of this case lacks columns this page needs: " + ", ".join(sorted(need - cols))
            return out
        out["kinds"] = self.q("select kind_name k, count(*) n, sum(cached_story_snaps>0) with_snaps from a_stories group by 1 order by 2 desc")
        where, args = ["1=1"], []
        if p.get("kind"):
            where.append("kind_name=?"); args.append(p["kind"])
        if p.get("user"):
            where.append("user_id=?"); args.append(p["user"])
        if p.get("q"):
            where.append("(display_name like ? or friend_username like ? or friend_display_name like ?)"); args += [f"%{p['q']}%"] * 3
        if p.get("cached") == "1":
            where.append("cached_story_snaps>0")
        if p.get("fof") in ("1", "0"):          # stories the app showed because their owner is a friend of a friend
            where.append("coalesce(is_friend_of_friend,0)=?"); args.append(int(p["fof"]))
        for k, sign in (("from", ">="), ("to", "<=")):      # moments; the column holds UTC as text (2024-05-01T18:29:59+00:00)
            if p.get(k):
                where.append(f"latest_post_time_from_seq{sign}strftime('%Y-%m-%dT%H:%M:%S+00:00', ?, 'unixepoch')")
                args.append(int(p[k]) // 1000)
        w = " and ".join(where)
        off, lim = int(p.get("offset") or 0), min(int(p.get("limit") or 300), 5000)
        try:
            out["fof"] = {str(r["v"]): r["n"] for r in self.q("select coalesce(is_friend_of_friend,0) v, count(*) n from a_stories group by 1")}
        except sqlite3.Error:
            out["fof"] = {}
        out["total"] = self.db().execute(f"select count(*) from a_stories where {w}", args).fetchone()[0]
        want = ["story_id", "kind_name", "display_name", "user_id", "friend_username", "friend_display_name", "is_owner",
                "is_friend_of_friend", "cached_story_snaps", "first_post_time_from_seq", "latest_post_time_from_seq",
                "mob_creator_user_id", "mob_display_name", "_source"]      # mob_* only exist when the phone has custom stories
        sel = ", ".join(c if c in cols else f"null as {c}" for c in want)
        out["stories"] = self.q(f"""select {sel} from a_stories where {w}
                                    order by (cached_story_snaps>0) desc, latest_post_time_from_seq desc limit ? offset ?""", args + [lim, off])
        for st in out["stories"]:
            st["who"] = self.who(st["user_id"]) if st.get("user_id") else None
        out["audience"] = self.story_audience()
        if self._has("a_story_snaps"):
            try:
                have = self._cols("a_story_snaps")
                more = [c for c in ("when", "caption", "snap_media_type_name", "display_seconds", "expiration_timestamp", "friend_view_count",
                                    "friend_screenshot_count", "viewed") if c in have]
                out["snaps"] = self.q("select story_display_name, story_kind_name, poster_user_id, poster_display_name, is_mine, "
                                      "snap_id, media_id, _source" + "".join(f', "{c}"' for c in more) + " from a_story_snaps"
                                      + (' order by "when" desc' if "when" in have else ""))
            except sqlite3.Error:
                pass
        if self._has("a_discover_views"):
            try:
                out["views"] = self.q("""select view_start_ms, view_duration_ms, fully_viewed, creator_display_name, title, type_name,
                                         creator_user_id, _source from a_discover_views order by view_start_ms desc""")
            except sqlite3.Error:
                pass
        return out

    def calendar(self, p):
        """Counts for every day that has anything, in the time zone the viewer chose, with its clock changes."""
        zone = zone_rules(p.get("tz") or p.get("tzmin"))
        key = ("cal", tuple(zone), p.get("person") or "", p.get("conv") or "")
        cache = self.__dict__.setdefault("_cal", {})
        if key in cache:
            return cache[key]
        import time as _t
        now = int((_t.time() + 86400) * 1000)
        day = lambda col: f"strftime('%Y-%m-%d', {local_ms(col, zone)} / 1000, 'unixepoch')"
        days: Dict[str, Dict[str, int]] = {}

        def add(rows, field):
            for r in rows:
                if r[0]:
                    days.setdefault(r[0], {})[field] = (days.get(r[0], {}).get(field, 0)) + (r[1] or 0)
        sl = self.slim()
        w, a = ["created_ts between 946684800000 and ?"], [now]
        if p.get("person"):
            w.append("sender_id=?"); a.append(p["person"])
        if p.get("conv"):
            w.append("conv_id=?"); a.append(p["conv"])
        for r in sl.execute(f"""select {day('created_ts')} d, count(*) n, sum(recovery_status<>'live') rec, sum(kind='snap') snaps,
                                sum(kind='text') texts, sum(media_count>0) media from mem.msg where {' and '.join(w)} group by 1""", a):
            if r[0]:
                days[r[0]] = {"messages": r[1], "recovered": r[2] or 0, "snaps": r[3] or 0, "texts": r[4] or 0, "with_media": r[5] or 0}
        if self._has("calls") and not p.get("conv"):
            cw, ca = ["start_ts between 946684800000 and ?"], [now]
            if p.get("person"):
                cw.append("peer_id=?"); ca.append(p["person"])
            add(self.db().execute(f"select {day('start_ts')} d, count(*) from calls where {' and '.join(cw)} group by 1", ca), "calls")
        if not p.get("person") and not p.get("conv"):
            add(self.db().execute(f"select {day('ts')} d, count(*) from events where ts between 946684800000 and ? group by 1", (now,)), "events")
            try:
                add(self.db().execute(f"select {day('ts')} d, count(*) from locations where ts between 946684800000 and ? group by 1", (now,)), "places")
            except sqlite3.Error:
                pass
        keys = sorted(days)
        out = {"days": days, "first": keys[0] if keys else None, "last": keys[-1] if keys else None,
               "max": max((sum(v.get(k, 0) for k in ("messages", "calls")) for v in days.values()), default=0)}
        cache[key] = out
        return out

    def provenance(self, p):
        return self.prov.resolve(p.get("src") or "")

    def index(self, p):
        """Small lookup list for the command palette."""
        people = self.q("""select user_id id, username, display_name name, friend_status status, avatar_relpath avatar from users
                           where friend_status not in ('Suggested','Known user (no friend link)')
                           order by is_owner desc, (friend_status='Friend (mutual)') desc limit 4000""") \
            if "avatar_relpath" in {r[1] for r in self.db().execute("pragma table_info(users)")} else []
        convs = []
        for c in self.q("""select conv_id, title, kind, participants, message_count + recovered_count n, last_msg_ts
                           from conversations where message_count + recovered_count > 0 order by last_msg_ts desc"""):
            convs.append({"id": c["conv_id"], "name": self.conv_title(c), "kind": c["kind"], "n": c["n"]})
        arts = self.q("select name, title, category, rows from artifact_catalog order by title")
        return {"people": people, "conversations": convs, "artifacts": arts}

    def media(self, p):
        where, args = ["1=1"], []
        if p.get("linked") == "1":
            where.append("message_id is not null")
        if p.get("area"):
            where.append("area=?")
            args.append(p["area"])
        if p.get("hide_app") == "1":        # lens icons and archives, and the app's own interface graphics
            where.append("coalesce(area,'') <> 'UI resources' and coalesce(context,'') not in ('lens_icon', 'lens_content_archive')")
        if p.get("type"):
            where.append("type=?")
            args.append(p["type"])
        if p.get("context"):
            where.append("context=?")
            args.append(p["context"])
        if p.get("q"):
            where.append("(relpath like ? or external_key like ? or linked_id like ?)")
            args += [f"%{p['q']}%"] * 3
        if p.get("from"):
            where.append("coalesce(first_seen_ts, 0)>=?"); args.append(int(p["from"]))
        if p.get("to"):
            where.append("coalesce(first_seen_ts, 0)<=?"); args.append(int(p["to"]))
        if p.get("conv"):
            where.append("message_id in (select id from messages where conv_id=?)"); args.append(p["conv"])
        if p.get("sender"):
            where.append("message_id in (select id from messages where sender_id=?)"); args.append(p["sender"])
        if p.get("shared") == "1":       # sent to more than one conversation
            many = list(self._broadcast())
            where.append("message_id in (select message_id from message_media where media_id in (%s))" % ",".join("?" * len(many)) if many else "0")
            args += many
        off = int(p.get("offset") or 0)
        lim = min(int(p.get("limit") or 240), 5000)
        total = self.db().execute(f"select count(*) from media_files where {' and '.join(where)}", args).fetchone()[0]
        rows = self._media_rows(where, args, lim, off)
        facets = {"area": self.q("select area v, count(*) n from media_files group by 1 order by 2 desc"),
                  "type": self.q("select type v, count(*) n from media_files group by 1 order by 2 desc"),
                  "context": self.q("select context v, count(*) n from media_files where context is not null group by 1 order by 2 desc")}
        return {"total": total, "items": rows, "facets": facets}

    def _media_rows(self, where, args, lim, off):
        w = " and ".join(where).replace("relpath", "m.relpath").replace("external_key", "m.external_key") \
            .replace("linked_id", "m.linked_id").replace("message_id is", "m.message_id is") \
            .replace("area=", "m.area=").replace("type=", "m.type=").replace("context=", "m.context=")
        rows = self.q(f"""select m.relpath, m.size, m.sha256, m.type, m.area, m.context, m.external_key, m.linked_kind,
                          m.linked_id, m.message_id, m.first_seen_ts, m.last_read_ts, m.deleted_ts, m.fragment,
                          mm.conv_id, mm.sender_id, mm.created_ts msg_ts, mm.kind msg_kind, mm.recovery_status
                          from media_files m left join messages mm on mm.id=m.message_id
                          where {w} order by coalesce(mm.created_ts, m.first_seen_ts, 0) desc limit ? offset ?""",
                       args + [lim, off])
        bc = self._broadcast()
        mids: Dict[int, List[str]] = {}
        ids = [r["message_id"] for r in rows if r["message_id"]]
        for i in range(0, len(ids), 900):
            ch = ids[i:i + 900]
            for x in self.db().execute(f"select message_id, media_id from message_media where message_id in ({','.join('?' * len(ch))})", ch):
                mids.setdefault(x[0], []).append(x[1])
        for r in rows:
            if r["sender_id"]:
                r["sender"] = self.who(r["sender_id"])
            n = max((bc.get(m, 1) for m in mids.get(r["message_id"], [])), default=0)
            if n > 1:
                r["shared_in"] = n
        return rows

    # Event categories that record the app's own bookkeeping rather than what a person did (telemetry queues, the
    # turn log, cache clean-up, feature flags, preferences, web views, start-up journal, uploads, permissions).
    INTERNAL_CATEGORIES = {"rtus", "turn_db", "Cache deletions", "feature", "prefs", "app_webview", "startupjournal", "upload",
                           "permissions", "files", "blizzard_queue", "main", "androidx"}

    def timeline(self, p):
        frm = int(p.get("from") or 0)
        to = int(p.get("to") or 9e15)
        if p.get("future") != "1":
            # values after "now" are schedules / expiry times, not activity
            import time as _t
            to = min(to, int((_t.time() + 86400) * 1000))
        kinds = [k for k in (p.get("kinds") or "").split(",") if k]
        if kinds == ["activity"]:     # messages and what a person did; the app's own bookkeeping is left to "All sources"
            kinds = ["message"] + [r["category"] for r in self.q("select distinct category from events")
                                   if (r["category"] or "") not in self.INTERNAL_CATEGORIES]
        lim = min(int(p.get("limit") or 500), 50000)
        rows = self._timeline_rows(p, kinds, frm, to, lim)
        if len(rows) > lim or (rows and len(rows) == lim):      # the next portion begins before the last moment of this one,
            last = rows[lim - 1]["ts"]                          # so everything of that moment belongs to this one
            rows = [r for r in rows[:lim] if r["ts"] != last] + self._timeline_rows(p, kinds, last, last, -1)
        if getattr(self, "_event_counts", None) is None:        # the same for every portion
            self._event_counts = (self.q("select category, count(*) n from events group by 1 order by 2 desc"),
                                  self.db().execute("select count(*) from events where ts > ?", (int((time.time() + 86400) * 1000),)).fetchone()[0])
        cats, fut = self._event_counts
        return {"items": rows, "categories": cats, "future_count": fut}

    def _timeline_rows(self, p, kinds, frm, to, lim):
        """Messages and events between two moments, newest first; at most `lim` of each (-1: all)."""
        rows = []
        mw, ma = ["created_ts between ? and ?"], [frm, to]
        if p.get("person"):
            mw.append("sender_id=?"); ma.append(p["person"])
        if p.get("conv"):
            mw.append("conv_id=?"); ma.append(p["conv"])
        if p.get("q"):
            mw.append("(text like ? or summary like ?)"); ma += [f"%{p['q']}%"] * 2
        if p.get("recovered") == "1":
            mw.append("recovery_status<>'live'")
        if not kinds or "message" in kinds:
            for r in self.q(f"""select id, created_ts ts, kind, text, summary, sender_id, conv_id, recovery_status
                               from messages where {' and '.join(mw)} order by created_ts desc limit ?""", ma + [lim]):
                s = self.who(r["sender_id"])
                rows.append({"ts": r["ts"], "kind": "message", "category": "Messages",
                             "title": f"{s['name']} · {r['kind']}", "detail": r["text"] or r["summary"] or "",
                             "ref": f"msg:{r['id']}", "conv_id": r["conv_id"], "recovered": r["recovery_status"] != "live"})
        ek = [k for k in kinds if k != "message"]
        sql = "select ts, kind, category, title, detail, conv_id, ref, source from events where ts between ? and ?"
        args: List[Any] = [frm, to]
        if kinds:
            sql += f" and category in ({','.join('?' * len(ek))})" if ek else " and 0"
            args += ek
        rows += self.q(sql + " order by ts desc limit ?", args + [lim])
        rows.sort(key=lambda r: -(r["ts"] or 0))
        return rows

    def _places(self):
        """Every coordinate of the case and the places they group into (cached; the case does not change)."""
        if getattr(self, "_places_cache", None) is None:
            from .. import gazetteer, places
            cols = self._cols("locations")
            sel = "*" if "place" in cols else "*, null as place"
            items = self.q(f"select {sel} from locations order by ts desc")
            pl = places.cluster(items, gazetteer=gazetteer.default())
            self._places_cache = (items, pl)
            self._together_cache = places.together(items, pl)
            rows = []                               # snaps carrying a venue filter or place sticker
            for r in self.q("""select id, sender_id, created_ts, conv_id, recovery_status, source, details from messages
                               where details like '%place_stickers%'"""):
                d = self._j(r.pop("details")) or {}
                rows.append(dict(r, place_stickers=d.get("place_stickers") or []))
            visits = places.venue_visits(rows, self.owner)
            gz = gazetteer.default()
            for v in visits:
                hit = gz.find_in_text(v["name"]) if gz else None
                if hit:
                    v.update(area=hit["label"], lat=hit["lat"], lon=hit["lon"], area_basis="INFER")
            self._venue_cache = visits
            self._together_cache = sorted(self._together_cache + [dict(g, via="venue label") for g in places.venue_together(visits)],
                                          key=lambda g: g["start"], reverse=True)
        return self._places_cache

    def locations(self, p):
        items, pl = self._places()
        tog = []
        for g in self._together_cache:
            g = dict(g)
            g["people"] = [dict(x, person=None if x["who"] == "owner" else self.who(x["who"])) for x in g["people"]]
            tog.append(g)
        venues: Dict[str, Dict] = {}
        for v in self._venue_cache:
            g = venues.setdefault(v.get("place_ref") or v["name"], {"name": v["name"], "area": v.get("area"), "snaps": 0, "visits": 0,
                                                                     "people": {}, "first": v["ts"], "last": v["ts"], "message_ids": []})
            g["snaps"] += v.get("sent_to", 1)
            g["visits"] += 1
            g["people"][v["who"]] = g["people"].get(v["who"], 0) + 1
            g["first"], g["last"] = min(g["first"] or v["ts"], v["ts"] or g["first"]), max(g["last"] or 0, v["ts"] or 0)
            g["message_ids"] += v.get("message_ids") or [v["message_id"]]
        venue_list = sorted(venues.values(), key=lambda g: g["last"] or 0, reverse=True)
        for g in venue_list:
            g["people"] = [{"who": w, "snaps": n, "person": None if w == "owner" else self.who(w)} for w, n in sorted(g["people"].items(), key=lambda x: -x[1])]
        return {"items": items[:20000], "total": len(items), "places": pl, "together": tog, "venues": venue_list,
                "kinds": self.q("select kind, count(*) n from locations group by 1")}

    def links(self, p):
        """Every web link sent in a chat: the link, its site, who sent it, where and when. Snapchat fetches the preview
        card (title, picture) when the chat is shown; the phone keeps only the link, so no preview is stored here."""
        from urllib.parse import urlsplit
        out, domains = [], {}
        titles = {c["conv_id"]: self.conv_title(c) for c in self.q("select * from conversations")}
        for r in self.q("""select id, conv_id, sender_id, created_ts, text, recovery_status, origin, source, details from messages
                           where details like '%"links"%' order by created_ts desc"""):
            d = self._j(r["details"]) or {}
            for url in d.get("links") or []:
                try:
                    host = (urlsplit(url).hostname or "").lower()
                except ValueError:
                    host = ""
                host = host[4:] if host.startswith("www.") else host
                domains[host] = domains.get(host, 0) + 1
                out.append({"url": url, "domain": host, "text": r["text"] or "", "sender": self.who(r["sender_id"]),
                            "conv_id": r["conv_id"], "conversation": titles.get(r["conv_id"]),
                            "message_id": r["id"], "ts": r["created_ts"], "recovery_status": r["recovery_status"],
                            "origin": r["origin"], "source": r["source"]})
        return {"links": out, "domains": [{"domain": k, "n": v} for k, v in sorted(domains.items(), key=lambda x: (-x[1], x[0]))],
                "note": "Snapchat fetches a link's preview card (title, picture) when the chat is open; the phone keeps only the link itself."}

    def map_sharing(self, p=None):
        """The owner's Snap Map sharing settings over time (snapinsight/mapshare.py), names resolved."""
        if getattr(self, "_mapshare_cache", None) is None:
            from .. import mapshare
            rows = self.q("select * from a_location_settings") if self._has("a_location_settings") else []
            s = mapshare.summarise(rows)
            for v in s["versions"]:
                v["allowed_who"] = [self.who(u) for u in v["allowed"]]
                v["blocked_who"] = [self.who(u) for u in v["blocked"]]
            for b in s["map_best_friends"]:
                b["who"] = self.who(b["id"])
            s["not_stored"] = ("Where friends are on Snap Map, their battery, Bitmoji action or music, and whether they share "
                               "their location with the owner are sent by Snapchat's servers to the open map and kept in memory "
                               "(Snap Maps SDK: ClusterMember.batteryLevel, NowPlayingInfo, TravelStatus). They are not on the phone.")
            self._mapshare_cache = s
        return self._mapshare_cache

    def locations_export(self, p):
        from .. import places
        items, pl = self._places()
        fmt = (p.get("fmt") or "kml").lower()
        name = "places_" + re.sub(r"[^A-Za-z0-9_-]+", "_", os.path.basename(self.case_dir) or "case")
        if p.get("who"):                     # one person's positions, oldest first, joined into a path in the KML
            who = "owner" if p["who"] in ("owner", self.owner) else p["who"]
            items = places.movements(items, pl, who)
            label = "owner" if who == "owner" else (self.who(who) or {}).get("name") or who[:8]
            name = "path_" + re.sub(r"[^A-Za-z0-9_-]+", "_", label)
            if fmt == "kml":
                return {"filename": name + ".kml", "mime": "application/vnd.google-earth.kml+xml",
                        "text": places.to_kml(items, pl, title=f"SnapInsight · where {label} was", track=True)}
        if fmt == "geojson":
            return {"filename": name + ".geojson", "mime": "application/geo+json", "text": places.to_geojson(items, pl)}
        if fmt == "csv":
            return {"filename": name + ".csv", "mime": "text/csv", "text": places.to_csv(items, pl)}
        return {"filename": name + ".kml", "mime": "application/vnd.google-earth.kml+xml",
                "text": places.to_kml(items, pl, title="SnapInsight · " + (os.path.basename(self.case_dir) or "case"))}

    def recovered(self, p):
        rows, total = [], 0
        if p.get("table") and p.get("db"):
            where, args = "db=? and tbl=?", [p["db"], p["table"]]
            if p.get("status"):
                where += " and status=?"
                args.append(p["status"])
            off, lim = int(p.get("offset") or 0), min(int(p.get("limit") or 300), 5000)
            if sensitive.TABLE.search(p["table"]) and p.get("q"):
                # every value of this table is a credential: a search over it would tell whether a guessed value is there
                rows, total = [], 0
            else:
                if p.get("q"):
                    where += " and (preview like ? or data like ?)"
                    args += [f"%{p['q']}%"] * 2
                total = self.db().execute(f"select count(*) from recovered where {where}", args).fetchone()[0]
                rows = self.q(f"""select id, db, tbl, status, origin, location, confidence, rowid_, preview, data from recovered
                                  where {where} order by status, origin, id limit ? offset ?""", args + [lim, off])
            for r in rows:      # a case from an earlier version may hold credentials in these rows: they are masked as they are read
                r["preview"] = self._recovered_preview(r["tbl"], r.pop("data"), r["preview"])
        summary, groups = recovered_groups.arrange(self.q("select db, tbl, status, count(*) n from recovered group by 1,2,3"))
        msgs = self.q("""select origin, recovery_status, kind, count(*) n from messages
                         where recovery_status<>'live' group by 1,2,3 order by 4 desc""")
        left = self.q("select value from meta where key='recovery_left_out'")
        left = (self._j(left[0]["value"]) if left else None) or {}
        return {"rows": rows, "total": total if rows or p.get("table") else 0, "summary": summary, "groups": groups, "messages": msgs,
                "left_out": {"tables": left.get("tables") or [], "deep": bool(left.get("deep")), "known": bool(left)}}

    def _recovered_preview(self, table, data, stored):
        """The one-line preview of a recovered row, with credentials masked whatever the case stored."""
        vals = self._j(data)
        if not isinstance(vals, dict):
            return stored
        kept = sensitive.scrub(table, vals)
        if kept == vals:
            return stored
        return "; ".join(f"{k}={str(v)[:60]}" for k, v in kept.items() if v not in (None, "", 0))[:400]

    def recovered_row(self, p):
        r = self.q("select * from recovered where id=?", (int(p["id"]),))
        if r:
            vals = self._j(r[0]["data"])
            r[0]["preview"] = self._recovered_preview(r[0]["tbl"], r[0]["data"], r[0]["preview"])
            r[0]["data"] = sensitive.scrub(r[0]["tbl"], vals) if isinstance(vals, dict) else vals
        return r[0] if r else {}

    def artifacts(self, p):
        return {"items": self.q("select * from artifact_catalog order by category, title")}

    def artifact(self, p):
        name = re.sub(r"[^a-z0-9_]", "", p.get("name", ""))
        cat = self.q("select * from artifact_catalog where name=?", (name,))
        if not cat:
            return {"error": "unknown artifact"}
        cat = cat[0]
        cols = self._j(cat["columns"]) or []
        if "_source" in cols:  # provenance last: data first, then where it came from
            cols = [c for c in cols if c != "_source"] + ["_source"]
        where, args = "", []
        if p.get("q"):
            where = " where " + " or ".join(f'cast("{_qi(c)}" as text) like ?' for c in cols)
            args = [f"%{p['q']}%"] * len(cols)
        sort = p.get("sort") if p.get("sort") in cols else cat.get("sort_col")
        order = f' order by "{_qi(sort)}" {"asc" if p.get("dir") == "asc" else "desc"}' if sort in cols else ""
        off, lim = int(p.get("offset") or 0), min(int(p.get("limit") or 200), 2000)
        total = self.db().execute(f'select count(*) from "a_{name}"{where}', args).fetchone()[0]
        rows = self.q(f'select * from "a_{name}"{where}{order} limit ? offset ?', args + [lim, off])
        return {"catalog": cat, "columns": cols, "rows": rows, "total": total}

    def evidence(self, p):
        files = self.q("""select relpath, size, sha256, md5, magic, category, parsed_by from evidence_files
                          order by relpath""") if p.get("files") == "1" else []
        cust = self.q("select * from custody order by seq")
        chain_ok = True
        prev = "0" * 64
        for c in cust:
            h = hashlib.sha256(f"{c['prev_hash']}|{c['ts']}|{c['action']}|{c['detail']}".encode()).hexdigest()
            c["ok"] = (c["prev_hash"] == prev and h == c["hash"])
            chain_ok &= c["ok"]
            prev = c["hash"]
        cov = self.q("""select category, count(*) files, sum(size) bytes, sum(parsed_by is not null) parsed
                        from evidence_files group by 1 order by 3 desc""")
        from ..case import anchor_status_of, CUSTODY_ANCHOR, import_history_of
        from ..crosscheck import results_of
        anchor = anchor_status_of(self.db(), os.path.join(os.path.dirname(os.path.abspath(self.case_path)), CUSTODY_ANCHOR))
        last_verify = next((c for c in reversed(cust) if c["action"] == "verify"), None)
        return {"files": files, "custody": cust, "chain_ok": chain_ok, "coverage": cov, "anchor": anchor,
                "last_verify": {"ts": last_verify["ts"], "detail": self._j(last_verify["detail"])} if last_verify else None,
                "history": import_history_of(self.db()), "decoding": results_of(lambda k: self._j(self.meta(k))),
                "seal": self.meta("evidence_seal_sha256"), "root": self.root,
                "stages": self._j(self.meta("stage_results")), "log": self._j(self.meta("ingest_log"))}

    def verify_file(self, p):
        rel = p.get("rel")
        r = self.q("select sha256 from evidence_files where relpath=?", (rel,))
        full = self._safe(rel)
        if not r or not full:
            return {"error": "not in evidence"}
        h = hashlib.sha256()
        with open(full, "rb") as fh:
            for ch in iter(lambda: fh.read(1 << 20), b""):
                h.update(ch)
        return {"relpath": rel, "expected": r[0]["sha256"], "actual": h.hexdigest(),
                "match": h.hexdigest() == r[0]["sha256"]}

    def search(self, p):
        q = (p.get("q") or "").strip()
        if len(q) < 2:
            return {"messages": [], "people": [], "artifacts": []}
        like = f"%{q}%"
        msgs = self.q("""select id, conv_id, sender_id, created_ts, kind, text, summary, recovery_status from messages
                         where text like ? or summary like ? order by created_ts desc limit 200""", (like, like))
        for m in msgs:
            m["sender"] = self.who(m["sender_id"])
        people = self.q("""select user_id, username, display_name, friend_status from users
                           where username like ? or display_name like ? or user_id like ? limit 50""", (like,) * 3)
        people_total = self.db().execute("""select count(*) from users where username like ? or display_name like ?
                                            or user_id like ?""", (like,) * 3).fetchone()[0]
        hits = []
        for a in self.q("select name, title, columns from artifact_catalog"):
            cols = self._j(a["columns"]) or []
            try:
                n = self.db().execute(f'select count(*) from "a_{a["name"]}" where ' +
                                      " or ".join(f'cast("{_qi(c)}" as text) like ?' for c in cols),
                                      [like] * len(cols)).fetchone()[0]
            except sqlite3.Error:
                n = 0
            if n:
                hits.append({"name": a["name"], "title": a["title"], "n": n})
        total = self.db().execute("select count(*) from messages where text like ? or summary like ?", (like, like)).fetchone()[0]
        return {"messages": msgs, "people": people, "artifacts": hits, "people_total": people_total, "messages_total": total}

    # ------------------------------------------------------------- annotations
    def session(self, p):
        return {"token": self.token}

    def tags(self, p):
        a = sqlite3.connect(self.ann_path)
        a.row_factory = sqlite3.Row
        rows = [dict(r) for r in a.execute("select * from tags order by created_utc desc")]
        a.close()
        for t in rows:
            if t["target_type"] == "person":
                t["person"] = self.who(t["target_id"])
            if t["target_type"] == "message":
                m = self.q("""select id, conv_id, sender_id, created_ts, kind, text, summary, recovery_status, source
                              from messages where id=?""", (int(t["target_id"]),))
                if m:
                    m = m[0]
                    m["sender"] = self.who(m["sender_id"])
                    t["message"] = m
        return {"tags": rows}

    def save_tag(self, body):
        tt, tid = str(body.get("target_type", "message")), str(body.get("target_id", ""))
        if not tid:
            return {"error": "target_id required"}
        now = __import__("datetime").datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
        a = sqlite3.connect(self.ann_path)
        if body.get("delete"):
            a.execute("delete from tags where target_type=? and target_id=?", (tt, tid))
        else:
            a.execute("""insert into tags(target_type,target_id,label,note,created_utc,updated_utc) values(?,?,?,?,?,?)
                         on conflict(target_type,target_id) do update set label=excluded.label, note=excluded.note,
                         updated_utc=excluded.updated_utc""",
                      (tt, tid, str(body.get("label") or "Evidence")[:80], str(body.get("note") or "")[:4000], now, now))
        a.commit()
        a.close()
        return {"ok": True}

    def tag_of(self, tt, tid):
        a = sqlite3.connect(self.ann_path)
        r = a.execute("select label, note, updated_utc from tags where target_type=? and target_id=?", (tt, str(tid))).fetchone()
        a.close()
        return {"label": r[0], "note": r[1], "updated_utc": r[2]} if r else None

    # ------------------------------------------------------------- files
    def _safe(self, rel: Optional[str]) -> Optional[str]:
        if not rel or not self.root:
            return None
        ok = self.db().execute("select 1 from evidence_files where relpath=?", (rel,)).fetchone()
        if not ok:
            return None
        full = os.path.normpath(os.path.join(self.root, *rel.split("/")))
        base = os.path.realpath(self.root)
        if not os.path.realpath(full).startswith(base.rstrip(os.sep) + os.sep):
            return None                       # outside the evidence folder, by name or through a symlink
        return full if os.path.isfile(full) else None


def _qi(name) -> str:
    """An identifier for use inside double quotes: embedded quotes doubled."""
    return str(name).replace('"', '""')


ROUTES = {"/api/overview": "overview", "/api/conversations": "conversations", "/api/messages": "messages",
          "/api/message": "message", "/api/people": "people", "/api/person": "person", "/api/media": "media",
          "/api/timeline": "timeline", "/api/locations": "locations", "/api/locations_export": "locations_export", "/api/map_sharing": "map_sharing", "/api/links": "links", "/api/memory_sends": "memory_sends", "/api/memories": "memories", "/api/device_history": "device_history", "/api/recovered": "recovered",
          "/api/recovered_row": "recovered_row", "/api/artifacts": "artifacts", "/api/artifact": "artifact",
          "/api/evidence": "evidence", "/api/verify_file": "verify_file", "/api/search": "search",
          "/api/session": "session", "/api/tags": "tags", "/api/provenance": "provenance",
          "/api/person_xrefs": "person_xrefs", "/api/index": "index", "/api/groups": "groups", "/api/msglist": "msglist",
          "/api/analytics": "analytics", "/api/calls": "calls", "/api/traces": "traces", "/api/account": "account", "/api/calendar": "calendar", "/api/media_usage": "media_usage", "/api/ai_bitmoji": "ai_bitmoji", "/api/export_status": "export_status",
          "/api/vault": "vault", "/api/memory_files": "memory_files", "/api/vault_job": "vault_job", "/api/remote": "remote_status", "/api/remote_job": "remote_job", "/api/remote_media": "remote_media", "/api/media_recovery": "media_recovery", "/api/stories": "stories"}


CSP = ("default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
       "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")


def _serial(fn):
    """Run a cached summary once: a request that arrives while the warm-up is computing the same
    thing waits for that result instead of computing it a second time."""
    def run(self, p):
        with self._heavy:
            return fn(self, p)
    run.__name__, run.__doc__ = fn.__name__, fn.__doc__
    return run


Api.overview = _serial(Api.overview)
Api.traces = _serial(Api.traces)
Api.analytics = _serial(Api.analytics)


THUMB_FORMATS = ("JPEG", "PNG", "WEBP", "GIF")   # what Snapchat caches; no other image decoder ever sees evidence
THUMB_MAX_PIXELS = 50_000_000                     # a larger picture is shown as it is, not decoded for a thumbnail


def make_thumb(src: str, dst: str, size: int = 360) -> bool:
    """Write a small copy of a picture (JPEG, or PNG when it has transparency); False when Pillow is missing or the
    file is not one of the formats Snapchat stores (the caller then serves the file itself)."""
    try:
        from PIL import Image
    except ImportError:
        return False
    try:
        with Image.open(src, formats=THUMB_FORMATS) as im:
            if im.width * im.height > THUMB_MAX_PIXELS:
                return False
            if im.format == "JPEG":
                im.draft("RGB", (size, size))      # decode at reduced scale: much faster
            clear = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
            im.thumbnail((size, size))
            tmp = dst + ".part"
            if clear:                                  # an overlay or sticker keeps its transparency
                im.convert("RGBA").save(tmp, "PNG")
            else:
                im.convert("RGB").save(tmp, "JPEG", quality=78)
        os.replace(tmp, dst)
        return True
    except Exception:
        try:
            os.remove(dst + ".part")
        except OSError:
            pass
        return False


def attachment_header(name: str) -> str:
    """Content-Disposition for a download whose name comes from the evidence: a quoted ASCII fallback in which
    quotes, control characters and anything outside printable ASCII become "_", plus the real name in RFC 5987
    form for browsers that read it. The value can never end the header or carry another one."""
    fallback = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name) or "download"
    value = f'attachment; filename="{fallback}"'
    if fallback != name:
        value += "; filename*=UTF-8''" + urllib.parse.quote(name, safe="")
    return value


def dispatch(api: Api, method: str, path: str, params: Dict[str, str], body: Optional[bytes] = None,
             token: Optional[str] = None, range_header: Optional[str] = None, check_token: bool = True):
    """One request in, one response out: ``(status, content_type, payload, extra_headers)``.

    ``payload`` is bytes, or ``("file", absolute_path)`` for evidence media so the caller can
    stream it.  Used by the built-in HTTP server and by the desktop app, which calls it
    in-process through a private URL scheme (no socket is opened)."""
    try:
        if method == "POST":
            if check_token and token != api.token:
                return 403, "application/json", b'{"error":"bad token"}', {}
            data = json.loads(body or b"{}")
            if path == "/api/tag":
                return 200, "application/json", json.dumps(api.save_tag(data)).encode(), {}
            if path == "/api/remote_fetch":
                return 200, "application/json", json.dumps(api.remote_fetch(data)).encode(), {}
            if path == "/api/remote_stop":
                return 200, "application/json", json.dumps(api.remote_stop(data)).encode(), {}
            if path in ("/api/vault_reveal", "/api/vault_search", "/api/vault_stop", "/api/vault_check"):
                return 200, "application/json", json.dumps(getattr(api, path[5:])(data), default=_jd).encode(), {}
            if path == "/api/export_package":
                return 200, "application/json", json.dumps(api.export_package(data), default=_jd).encode(), {}
            return 404, "application/json", b'{"error":"unknown"}', {}
        if path in ROUTES:
            data = getattr(api, ROUTES[path])(params)
            return 200, "application/json", json.dumps(data, default=_jd).encode("utf-8"), {}
        if path == "/file":
            rel = params.get("rel")
            full = api._safe(rel)
            if not full:
                return 404, "text/plain", b"not in evidence", {}
            r = api.db().execute("select magic from evidence_files where relpath=?", (rel,)).fetchone()
            ctype = MIME.get(r[0] if r else "", "application/octet-stream")
            extra = {"Accept-Ranges": "bytes"}
            if params.get("dl") == "1" or ctype == "application/octet-stream":
                extra["Content-Disposition"] = attachment_header(os.path.basename(full) + ".bin")
            if range_header and ctype.startswith("video"):
                m = re.match(r"bytes=(\d+)-(\d*)", range_header)
                if m:
                    size = os.path.getsize(full)
                    a = int(m.group(1))
                    b = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
                    with open(full, "rb") as fh:
                        fh.seek(a)
                        chunk = fh.read(max(0, b - a + 1))
                    extra["Content-Range"] = f"bytes {a}-{b}/{size}"
                    return 206, ctype, chunk, extra
            return 200, ctype, ("file", full), extra
        if path == "/person_report":
            from ..report import person_report
            uid = params.get("id") or ""
            if not re.fullmatch(r"[0-9a-fA-F-]{16,40}", uid):
                return 404, "text/plain", b"unknown person", {}
            html = person_report(api.case_path, uid).encode("utf-8")
            return 200, "text/html; charset=utf-8", html, {"Content-Disposition": f'attachment; filename="person_{uid[:8]}_report.html"'}
        if path == "/selfie_part":       # one image cut from a Cameos selfie file, by the offsets the parser found
            rel = params.get("rel") or ""
            full = api._safe(rel) if rel.startswith("files/bloops/photos/") else None
            if not full:
                return 404, "text/plain", b"", {}
            data = open(full, "rb").read()
            part = next((x for x in Api._selfie_parts(data) if x["kind"] == params.get("kind")), None)
            if not part:
                return 404, "text/plain", b"", {}
            return 200, "image/jpeg" if part["kind"] == "jpeg" else "image/png", data[part["offset"]:part["offset"] + part["length"]], {}
        if path == "/remote":   # media the examiner fetched from Snapchat's servers, kept next to the case
            full = api.remote.safe_file(params.get("rel"))
            if not full:
                return 404, "text/plain", b"not a recovered file", {}
            ext = full.rsplit(".", 1)[-1].lower()
            ctype = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif", "mp4": "video/mp4",
                     "ogg": "audio/ogg", "mp3": "audio/mpeg", "aac": "audio/aac", "amr": "audio/amr", "webm": "audio/webm"}.get(ext, "application/octet-stream")
            extra = {"Accept-Ranges": "bytes"}
            if params.get("dl") == "1" or ctype == "application/octet-stream":
                extra["Content-Disposition"] = attachment_header(os.path.basename(full))
            return 200, ctype, ("file", full), extra
        if path == "/thumb":
            rel, server = params.get("rel"), params.get("src") == "server"
            full = api.remote.safe_file(rel) if server else api._safe(rel)
            if not full:
                return 404, "text/plain", b"", {}
            key = hashlib.sha1((("server:" if server else "") + rel).encode()).hexdigest()
            tp = os.path.join(api.thumb_dir, key + ".jpg")
            if not os.path.exists(tp) and not make_thumb(full, tp):
                return dispatch(api, "GET", "/remote" if server else "/file", {"rel": rel})
            with open(tp, "rb") as fh:
                data = fh.read()
            return 200, "image/png" if data.startswith(b"\x89PNG") else "image/jpeg", data, {}
        if path.startswith("/api/"):                     # an address no page asks for with GET: never the app shell
            return 404, "application/json", b'{"error":"unknown"}', {}
        # static front-end
        rel = "/index.html" if path in ("/", "") else path
        full = os.path.normpath(os.path.join(STATIC, rel.lstrip("/")))
        if not full.startswith(os.path.normpath(STATIC)) or not os.path.isfile(full):
            full = os.path.join(STATIC, "index.html")
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if full.endswith(".js"):
            ctype = "text/javascript"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as fh:
            return 200, ctype, fh.read(), {}
    except Exception as e:  # report, never crash the caller
        import traceback
        return 500, "application/json", json.dumps({"error": str(e), "trace": traceback.format_exc()}).encode(), {}


def make_handler(api: Api):
    class H(BaseHTTPRequestHandler):
        server_version = f"SnapInsight/{__version__}"

        def log_message(self, fmt, *a):
            pass

        def _send(self, code, payload, ctype: str, extra: Optional[Dict] = None):
            if isinstance(payload, tuple):   # ("file", path)
                with open(payload[1], "rb") as fh:
                    payload = fh.read()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Frame-Options", "DENY")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)

        def _addressed_to_us(self) -> bool:
            """Only requests addressed to this server by name and port are answered. A web page elsewhere can point
            its own domain at 127.0.0.1 (DNS rebinding); the browser then sends that page's host name here, so the
            Host header decides. A write must also come from one of our own pages (Origin), whatever its token."""
            port = self.server.server_address[1]
            names = {"127.0.0.1", "localhost", "::1", str(self.server.server_address[0]).lower()}

            def ours(netloc: str) -> bool:
                try:
                    u = urllib.parse.urlsplit("//" + (netloc or ""))
                    return (u.hostname or "").lower() in names and (u.port or 80) == port
                except ValueError:
                    return False
            if not ours(self.headers.get("Host", "")):
                return False
            origin = self.headers.get("Origin")
            if self.command == "POST" and origin is not None:
                o = urllib.parse.urlsplit(origin)
                return o.scheme == "http" and ours(o.netloc)
            return True

        def _authenticated(self) -> bool:
            """The launch secret, as the cookie the launch URL sets or as the X-SI-Token header."""
            want = api.token.encode()
            got = [self.headers.get("X-SI-Token") or ""]
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "si":
                    got.append(v)
            return any(hmac.compare_digest(g.encode("utf-8", "replace"), want) for g in got if g)

        def _deny(self):
            self._send(403, b"forbidden: open the address SnapInsight printed when it started", "text/plain; charset=utf-8")

        def _refuse(self):
            self._send(403, b"refused: this server answers only requests addressed to it", "text/plain; charset=utf-8")

        def do_GET(self):
            if not self._addressed_to_us():
                return self._refuse()
            u = urllib.parse.urlparse(self.path)
            p = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            k = p.get("k")
            if k is not None and u.path == "/" and hmac.compare_digest(k.encode("utf-8", "replace"), api.token.encode()):
                return self._send(302, b"", "text/plain", {"Location": "/",
                                                            "Set-Cookie": f"si={api.token}; HttpOnly; SameSite=Strict; Path=/"})
            if not self._authenticated():
                return self._deny()
            code, ctype, payload, extra = dispatch(api, "GET", u.path, p, range_header=self.headers.get("Range"))
            self._send(code, payload, ctype, extra)

        def do_POST(self):
            if not self._addressed_to_us():
                return self._refuse()
            if not self._authenticated():
                try:                      # take a small body off the wire so the refusal reaches the client
                    self.rfile.read(max(0, min(int(self.headers.get("Content-Length") or 0), 1 << 16)))
                except ValueError:
                    pass
                return self._deny()
            u = urllib.parse.urlparse(self.path)
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if not 0 <= n <= 1 << 20:
                self.close_connection = True
                return self._send(400, b"bad Content-Length", "text/plain; charset=utf-8")
            body = self.rfile.read(n)
            code, ctype, payload, extra = dispatch(api, "POST", u.path, {}, body=body, token=self.headers.get("X-SI-Token"))
            self._send(code, payload, ctype, extra)

    return H


def _jd(o):
    if isinstance(o, (bytes, bytearray, memoryview)):
        return "hex:" + bytes(o)[:512].hex()
    return str(o)


def serve(case_path: str, host="127.0.0.1", port=8765, open_browser=True):
    api = Api(case_path, warm=True)
    api.token = secrets.token_urlsafe(32)      # the launch secret: only the printed/opened URL carries it
    httpd = ThreadingHTTPServer((host, port), make_handler(api))
    url = f"http://{host}:{port}/?k={api.token}"
    print(f"SnapInsight {__version__} — serving case {case_path}\n  {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
