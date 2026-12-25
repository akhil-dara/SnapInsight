"""Voice and video calls.

Snapchat keeps a call log in a small SQLite database written by its "talk"
module (two copies exist, one per UI-runtime cache folder)::

    files/valdi_cache/sqlite/<user id>/CallLog.db
    files/composer_cache/sqlite/<user id>/CallLog.db

    CallLog(callId BLOB PK, conversationId BLOB, startTime INTEGER, viewed INTEGER, payload BLOB)

The app deletes entries after a time-to-live (``callLogEntryTtlDays`` in the
module's config), so the live table is often empty while the write-ahead log
still holds earlier pages.  This stage therefore reads the live rows *and*
carves every WAL generation.

Payload = protobuf ``snapchat.calling.CallLogEntry``.  Field NAMES are read
from the app's own module (assets/talk_call_log.valdimodule, zstd): callId,
conversationId, startTime, leaveTime, direction {incoming, outgoing},
media {audio, video}, result {success, missed}.  Field NUMBERS are tied to
the names by the data:

  1  startTime (ms)   == the startTime column                                DATA
  2  leaveTime (ms)   >= startTime on every copy                             DATA
  3  callId           == the callId column                                   DATA
  7  conversationId   == the conversationId column                           DATA
  6  result           1 = success, 2 = missed: every call longer than 60 s
                      has 1, every 2 lasted <= 60 s (ringing only)           DATA
  4  direction        1 = incoming, 2 = outgoing: all zero-length calls (the
                      owner never joined) have 1; every 2 has a ring time    DATA
  5  media            1 = audio, 2 = video: order of the app's enum; video
                      is rare, so this one is an inference                   INFER

Fields 1, 3 and 7 are compared with their columns again on every case (crosscheck.py).

Missed-call status messages (arroyo content types "missed audio/video call")
are ordinary messages and are handled by the messaging stage.
"""
from __future__ import annotations

import uuid
from collections import Counter
from typing import Dict, List, Optional

from .. import crosscheck, proto
from ..case import jdump
from ..sqlite_forensics import RecordCarver, open_copy

DIRECTION = {1: "incoming", 2: "outgoing"}
MEDIA = {1: "audio", 2: "video"}
RESULT = {1: "answered", 2: "missed"}
BASIS = {"direction": "DATA", "result": "DATA", "media": "INFER", "times": "DATA"}


def _uuid(b) -> Optional[str]:
    if isinstance(b, (bytes, bytearray, memoryview)) and len(bytes(b)) == 16:
        return str(uuid.UUID(bytes=bytes(b)))
    return None


def decode_payload(blob) -> Dict:
    """snapchat.calling.CallLogEntry -> plain dict (unknown fields are kept)."""
    out: Dict = {}
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        return out
    t = proto.decode(bytes(blob)) or []
    out["start_ts"] = proto.get_int(t, (1,))
    out["end_ts"] = proto.get_int(t, (2,))
    out["call_id"] = proto.get_uuid(t, (3, 1))
    out["conv_id"] = proto.get_uuid(t, (7, 1))
    for num, key, names in ((4, "direction", DIRECTION), (5, "media", MEDIA), (6, "result", RESULT)):
        v = proto.get_int(t, (num,))
        out[key + "_raw"] = v
        out[key] = names.get(v, f"unknown ({v})" if v is not None else None)
    other = {str(f.num): (f.value if f.wt == 0 else bytes(f.raw)[:24].hex()) for f in t if f.num not in (1, 2, 3, 4, 5, 6, 7)}
    if other:
        out["other_fields"] = other
    return out


def parse(ctx) -> Dict:
    case = ctx.case
    st = Counter()
    case.db.execute("delete from calls")
    case.db.execute("delete from events where kind='call'")
    owner = ctx.owner_id
    peers: Dict[str, List[str]] = {}
    for cid, parts in case.db.execute("select conv_id, participants from conversations"):
        try:
            import json
            peers[cid] = [u for u in json.loads(parts or "[]") if u != owner]
        except ValueError:
            peers[cid] = []
    calls: Dict[str, Dict] = {}
    sync_rows = []
    check = crosscheck.Calls()
    dbs = [r for r in ctx.files if r.endswith("/CallLog.db") and ctx.files[r].get("magic") == "sqlite"]
    for rel in sorted(dbs):
        full = ctx.path(rel)
        try:
            with open_copy(full) as con:
                cols = [c[1] for c in con.execute("pragma table_info(CallLog)")]
                if not cols:
                    continue
                found = []
                for r in con.execute("select rowid as _rid, * from CallLog"):
                    r = dict(r)
                    found.append((r, "live", "live", f"{rel}:CallLog:rowid={r['_rid']}", "high"))
                if ctx.options.get("recover", True):
                    carver = RecordCarver(full)
                    for c in carver.carve(con, tables=["CallLog"]):
                        if c.table != "CallLog":
                            continue
                        found.append((dict(zip(carver.tables["CallLog"].columns, c.values)), c.status, c.origin,
                                      f"{rel}:{c.location}", RecordCarver.confidence(c.origin)))
                try:
                    for r in con.execute("select pk, lastSyncTime, length(syncToken) n from CallLogSyncToken"):
                        sync_rows.append({"database": rel, "last_sync_ts": r["lastSyncTime"], "sync_token_bytes": r["n"],
                                          "_source": f"{rel}:CallLogSyncToken:rowid={r['pk']}"})
                except Exception:
                    pass
            case.db.execute("update evidence_files set parsed_by='calls' where relpath=?", (rel,))
        except Exception as e:
            ctx.log(f"calls: {rel}: {e}")
            st["failed_db"] += 1
            continue
        for row, status, origin, source, conf in found:
            p = decode_payload(row.get("payload"))
            if p:
                check.add({**row, "callId": _uuid(row.get("callId")), "conversationId": _uuid(row.get("conversationId"))}, p, owner, source)
            cid = _uuid(row.get("callId")) or p.get("call_id")
            if not cid:
                st["rejected_no_call_id"] += 1
                continue
            start = row.get("startTime") if isinstance(row.get("startTime"), int) else p.get("start_ts")
            if not isinstance(start, int) or not (946684800000 <= start <= 4102444800000):
                st["rejected_bad_time"] += 1   # carved garbage never reaches the case
                continue
            conv = _uuid(row.get("conversationId")) or p.get("conv_id")
            end = p.get("end_ts") if isinstance(p.get("end_ts"), int) and p.get("end_ts") >= start else None
            rec = {"call_id": cid, "conv_id": conv, "start_ts": start, "end_ts": end,
                   "duration_s": round((end - start) / 1000) if end else None,
                   "direction": p.get("direction"), "media": p.get("media"), "result": p.get("result"),
                   "viewed": row.get("viewed") if isinstance(row.get("viewed"), int) else None,
                   "status": "live" if status == "live" else "deleted", "origin": origin, "confidence": conf,
                   "source": source, "copies": 1, "all_sources": [source],
                   "consistent": int(p.get("start_ts") == start and (not p.get("call_id") or p.get("call_id") == cid)),
                   "raw": {k: v for k, v in p.items() if k.endswith("_raw") or k == "other_fields"}}
            cur = calls.get(cid)
            if cur is None:
                calls[cid] = rec
            else:
                cur["copies"] += 1
                cur["all_sources"].append(source)
                if rec["status"] == "live" and cur["status"] != "live":   # a live row outranks a recovered copy
                    rec["copies"], rec["all_sources"] = cur["copies"], cur["all_sources"]
                    calls[cid] = rec
    names = {u: (dn or un or u[:8]) for u, un, dn in case.db.execute("select user_id, username, display_name from users")}
    rows = []
    for c in sorted(calls.values(), key=lambda x: x["start_ts"]):
        others = peers.get(c["conv_id"] or "", [])
        peer = others[0] if len(others) == 1 else None
        c["peer_id"] = peer
        c["group"] = 1 if len(others) > 1 else 0
        who = names.get(peer, peer[:8] if peer else None) if peer else ("group conversation" if c["group"] else "unknown conversation")
        case.db.execute("""insert into calls(call_id,conv_id,peer_id,is_group,start_ts,end_ts,duration_s,direction,media,result,
                           viewed,status,origin,confidence,copies,consistent,raw,all_sources,source)
                           values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (c["call_id"], c["conv_id"], peer, c["group"], c["start_ts"], c["end_ts"], c["duration_s"], c["direction"],
                         c["media"], c["result"], c["viewed"], c["status"], c["origin"], c["confidence"], c["copies"],
                         c["consistent"], jdump(c["raw"]), jdump(c["all_sources"]), c["source"]))
        title = f"{(c['result'] or 'call').capitalize()} {c['direction'] or ''} {c['media'] or ''} call".replace("  ", " ")
        detail = f"with {who}" + (f" · {c['duration_s']} s" if c["duration_s"] is not None else "") + \
                 (" · recovered from the call log's write-ahead file" if c["status"] != "live" else "")
        case.db.execute("insert into events(ts,kind,category,title,detail,actor,conv_id,ref,source) values(?,?,?,?,?,?,?,?,?)",
                        (c["start_ts"], "call", "Calls", title, detail, peer, c["conv_id"], "call:" + c["call_id"], c["source"]))
        st[c["status"]] += 1
        st[f"{c['direction']}/{c['result']}"] += 1
        rows.append({k: c[k] for k in ("call_id", "conv_id", "peer_id", "start_ts", "end_ts", "duration_s", "direction", "media",
                                       "result", "viewed", "status", "origin", "copies")} | {"_source": c["source"]})
    case.add_artifact("calls", "Calls", "Calls", rows,
                      "Voice and video calls from the app's call log, including entries the app had already deleted.",
                      "files/*/sqlite/*/CallLog.db (+ -wal)", "DATA", sort_col="start_ts")
    case.add_artifact("call_log_sync", "Call log sync state", "Calls", sync_rows,
                      "When each copy of the call log last synchronised with Snapchat's servers.",
                      "files/*/sqlite/*/CallLog.db:CallLogSyncToken", "SCHEMA")
    case.set_meta(crosscheck.KEY + check.id, check.result())
    if check.records:
        ctx.log(check.sentence())
    case.commit()
    st["databases"] = len(dbs)
    ctx.log(f"calls: {dict(st)}")
    return dict(st)
