"""Memories (databases/memories.db) and on-device memories media.

Records come from memories_snap joined to memories_entry (is_private = My Eyes
Only entry) and memories_media.  Coordinates are written by the location stage.

My Eyes Only (see snapinsight/vault.py): every copy of the vault's record is kept with where it stands; each item's
wrapped key is unwrapped with the master key and compared with the key the app kept in the clear; and the address,
key and IV of every stored object (media, thumbnail, overlay) are kept so the examiner can fetch it from the servers.
Keys never enter an artifact list: they live in two tables of the case that the views show masked.

Cached files.  Files under files/file_manager/memories_*/ are named <32 uppercase hex>.<variant>.0.  That id is not
derived from any identifier in memories.db (tested: snap _id, media_id, entry id, external_id, memories_media._id and
the object id of the download address, raw / upper / without dashes, as MD5, SHA-1 and SHA-256), so the name cannot
tie a file to its record.  What the record stores can: memories_media.size is the size of the encrypted object on the
server, which is the file's size rounded up to the cipher's 16-byte block (AES-CBC with PKCS#7 padding always adds 1
to 16 bytes); the record also says whether it is a picture or a video, and the picture size.  A media file that fits
exactly one stored object is linked to it, marked INFER, with the reason.  A file that fits several, or none, is
listed with that count and not linked.  A copy fetched from the servers that has the same SHA-256 makes a link DATA
(the views work that out when they are opened, since fetching happens after the import).
"""
from __future__ import annotations

import base64
import os
import struct
import urllib.parse
from collections import Counter
from typing import Dict, List, Optional, Tuple

from .. import vault
from ..case import jdump
from ..sqlite_forensics import open_copy
from . import skip_note


def picture(path: str) -> Tuple[Optional[str], Optional[int], Optional[int]]:
    """-> ("image" | "video" | None, width, height) from the first bytes of a cached file.  Sizes only for JPEG and PNG."""
    try:
        with open(path, "rb") as fh:
            b = fh.read(1 << 16)
    except OSError:
        return None, None, None
    if b[:3] == b"\xff\xd8\xff":
        i = 2
        while i + 9 <= len(b):
            if b[i] != 0xFF:
                i += 1
                continue
            m = b[i + 1]
            if m in (0xC0, 0xC1, 0xC2):                       # start of frame: precision, height, width
                h, w = struct.unpack(">HH", b[i + 5:i + 9])
                return "image", w or None, h or None
            if m in (0xD8, 0x01, 0xFF) or 0xD0 <= m <= 0xD7:  # markers without a length
                i += 2 if m != 0xFF else 1
                continue
            i += 2 + struct.unpack(">H", b[i + 2:i + 4])[0]
        return "image", None, None
    if b[:8] == b"\x89PNG\r\n\x1a\n" and len(b) >= 24:
        w, h = struct.unpack(">II", b[16:24])
        return "image", w or None, h or None
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image", None, None
    if b[4:8] == b"ftyp":
        return "video", None, None
    return None, None, None


def _link_cached(ctx, stored: List[Dict], st: Counter) -> Dict[str, Dict]:
    """Tie each cached Memories media file to the stored object it fits (see the module docstring)."""
    case = ctx.case
    case.db.execute("delete from memory_files")
    case.db.execute("update media_files set linked_kind=null, linked_id=null where linked_kind='memory'")
    by_size: Dict[int, List[Dict]] = {}
    for o in stored:
        if o.get("size"):
            by_size.setdefault(int(o["size"]), []).append(o)
    out = {}
    for rel, f in sorted(ctx.files.items()):
        if not rel.startswith("files/file_manager/memories_"):
            continue
        role = rel.split("/")[2].replace("memories_", "")
        size = f["size"] or 0
        kind, w, h = picture(ctx.path(rel)) if ctx.path(rel) else (None, None, None)
        row = {"relpath": rel, "role": role, "size": size, "kind": kind, "width": w, "height": h, "snap_id": None, "object_id": None,
               "basis": None, "how": None, "candidates": None, "could_be": None, "source": rel}
        if role == "media":
            on_server = (size // 16 + 1) * 16              # PKCS#7 always pads: 1 to 16 bytes
            fits = by_size.get(on_server, []) + by_size.get(size, [])
            same_kind = [o for o in fits if not kind or not o["kind"] or o["kind"] == kind]
            same_size = [o for o in same_kind if not (w and h and o["width"] and o["height"]) or {o["width"], o["height"]} == {w, h}]
            objects = {o["media_id"] for o in same_size}
            row["candidates"] = len(objects)
            if len(objects) == 1:
                o = sorted(same_size, key=lambda o: (bool(o["deleted"]), o["snap_id"]))[0]      # the row in use before a kept original
                row.update(snap_id=o["snap_id"], object_id=o["object_id"], basis="INFER",
                           how=(f"The only stored Memories object this file fits: {int(o['size']):,} bytes on the server "
                                f"(this file is {size:,} bytes; the cipher pads it to its 16-byte block)"
                                + (f", a {'picture' if kind == 'image' else 'video'}" if kind else "")
                                + (f" of {w}×{h}" if w and h and o["width"] else "") + "."))
                case.db.execute("update media_files set linked_kind='memory', linked_id=? where relpath=?", (o["snap_id"], rel))
                st["files_linked"] += 1
            elif objects:
                row.update(could_be=jdump(sorted({o["snap_id"] for o in same_size})),
                           how=f"{len(objects)} stored Memories objects have this size on the server, the same kind and the same picture size. "
                               "The file is one of them; it is not linked to any.")
                st["files_fitting_several"] += 1
            else:
                row["how"] = ("A stored Memories object has this size on the server, with another picture size or kind: not a fit."
                              if fits else "No stored Memories object has the size of this file.")
                st["files_fitting_none"] += 1
        case.db.execute("insert or replace into memory_files(relpath, role, size, kind, width, height, snap_id, object_id, basis, how, "
                        "candidates, could_be, source) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        tuple(row[k] for k in ("relpath", "role", "size", "kind", "width", "height", "snap_id", "object_id", "basis", "how",
                                               "candidates", "could_be", "source")))
        out[rel] = row
    return out


def _object_id(url: Optional[str]) -> Optional[str]:
    """The name of the stored object in an address the evidence holds; None for anything that is not such an address."""
    u = urllib.parse.urlsplit(url or "")
    parts = u.path.split("/")
    return parts[-1] if u.scheme == "https" and u.hostname and len(parts) == 3 and parts[-1] else None


def _vault(ctx, con, db_path: str, st: Counter) -> Dict:
    """Vault records into the case; the wrapped key of every item unwrapped and compared with the clear column."""
    case = ctx.case
    kept = {r[0]: (r[1], r[2]) for r in case.db.execute("select hashed_passcode, passcode, search from vault_records")}
    case.db.execute("delete from vault_records")
    # the preferences files the intake recorded, like every other stage: a link in the folder is not among them
    prefs = [p for p in (ctx.path(r) for r in ctx.glob("shared_prefs/") if r.endswith(".xml") and r.count("/") == 1) if p]
    records = vault.find_records(db_path, prefs_files=prefs)
    for r in records:
        fix = lambda where: where if where.startswith("shared_prefs/") else "databases/" + where
        passcode, search = kept.get(r["hashed_passcode"], (None, None))     # a search already made is not thrown away
        case.db.execute("insert into vault_records(state, hashed_passcode, master_key, master_key_iv, cost, copies, source, locations, "
                        "passcode, search) values(?,?,?,?,?,?,?,?,?,?)",
                        (r["state"], r["hashed_passcode"], r["master_key"], r["master_key_iv"], vault.cost_of(r["hashed_passcode"]),
                         r["copies"], fix(r["source"]), jdump([fix(x) for x in r["locations"]]), passcode, search))
    keys = [(r["state"], r["master_key"], r["master_key_iv"]) for r in records if r["master_key"] and r["master_key_iv"]]
    out = {"set_up": any(r["state"] == "live" for r in records), "records": len(records), "items": 0, "originals_marked_deleted": 0,
           "wrapped": 0, "unwrapped": 0, "agree": 0, "differ": 0, "no_clear_copy": 0, "not_unwrapped": 0, "differing": [],
           "key_record": None}
    st["vault_records"] = len(records)
    return {"out": out, "keys": keys}


def _item_key(keys: List, row: Dict, out: Dict, source: str):
    """-> (key b64, iv b64, basis) for one saved snap, counting what the comparison shows."""
    clear = (row.get("media_key") or "").strip() or None, (row.get("media_iv") or "").strip() or None
    wrapped = (row.get("encrypted_media_key") or "").strip() or None, (row.get("encrypted_media_iv") or "").strip() or None
    got = None
    if wrapped[0] and wrapped[1]:
        out["wrapped"] += 1
        for state, mk, miv in keys:
            pair = vault.item_key(mk, miv, wrapped[0], wrapped[1])
            if pair:
                got = base64.b64encode(pair[0]).decode(), base64.b64encode(pair[1]).decode()
                out["key_record"] = out["key_record"] or state
                break
        if not got:
            out["not_unwrapped"] += 1
        else:
            out["unwrapped"] += 1
            if not (clear[0] and clear[1]):
                out["no_clear_copy"] += 1
            elif got == clear:
                out["agree"] += 1
            else:
                out["differ"] += 1
                if len(out["differing"]) < 50:
                    out["differing"].append(source)
    if clear[0] and clear[1]:
        return clear[0], clear[1], "media_key column"
    if got:
        return got[0], got[1], "unwrapped with the vault's master key"
    return None, None, None


def parse(ctx) -> Dict:
    case, st = ctx.case, Counter()
    case.db.execute("delete from events where kind='memory_captured'")
    p = ctx.path("databases/memories.db")
    if not p:
        return {"skipped": "memories.db missing"}
    with open_copy(p) as con:
        cols = {r[1] for r in con.execute("pragma table_info(memories_snap)")}
        want = [c for c in ("media_type", "create_time", "snap_capture_time", "framing_create_time", "time_zone_id", "width",
                            "height", "duration", "has_location", "latitude", "longitude", "front_facing", "snap_source_type",
                            "snap_source_attribution", "camera_roll_id", "device_id", "device_firmware_info",
                            "snap_create_user_agent", "has_deleted", "is_favorite", "capture_mode", "has_overlay_image",
                            "multi_snap_group_id", "external_id", "copy_from_snap_id", "snap_status", "content_score",
                            "is_infinite_duration") if c in cols]
        secret = [c for c in ("media_key", "media_iv", "encrypted_media_key", "encrypted_media_iv", "thumbnail_download_url",
                              "overlay_download_url") if c in cols]
        mcols = {r[1] for r in con.execute("pragma table_info(memories_media)")}
        v = _vault(ctx, con, p, st)
        case.db.execute("delete from memory_media")
        sql = ("select s.rowid as _rid, s._id as snap_id, s.media_id, s.memories_entry_id, "
               + ", ".join("s." + c for c in want)
               + "".join(f", s.{c} as _{c}" for c in secret)
               + (", mm.download_url as _download_url" if "download_url" in mcols else "")
               + ", (s.media_key is not null and s.media_key<>'') as has_media_key, "
                 "(s.encrypted_media_key is not null and s.encrypted_media_key<>'') as has_encrypted_media_key, "
                 "e.is_private, e.title as entry_title, e.source as entry_source, e.status as entry_status, "
                 "e.create_time as entry_create_time, mm.format, mm.size as remote_size, "
                 "(mm.download_url is not null) as has_download_url "
                 "from memories_snap s left join memories_entry e on e._id=s.memories_entry_id "
                 "left join memories_media mm on mm._id=s.media_id")
        rows, stored = [], []
        for r in con.execute(sql):
            r = dict(r)
            r["capture_ts"] = r.get("snap_capture_time") or r.get("create_time")
            r["device"] = r.get("snap_create_user_agent") or r.get("device_firmware_info")
            r["is_private"] = 1 if r.get("is_private") else 0
            r["_source"] = f"databases/memories.db:memories_snap:rowid={r.pop('_rid')}"
            hidden = {k[1:]: r.pop(k) for k in [k for k in r if k.startswith("_") and k != "_source"]}
            key, iv, basis = _item_key(v["keys"], hidden, v["out"], r["_source"])
            stored.append({"snap_id": r["snap_id"], "media_id": r.get("media_id"), "object_id": _object_id(hidden.get("download_url")),
                           "size": r.get("remote_size"), "kind": {0: "image", 1: "video", 2: "video"}.get(r.get("media_type")),
                           "width": r.get("width"), "height": r.get("height"), "deleted": r.get("has_deleted")})
            if r["is_private"]:
                v["out"]["originals_marked_deleted" if r.get("has_deleted") else "items"] += 1
            if key:
                for role, url in (("media", hidden.get("download_url")), ("thumbnail", hidden.get("thumbnail_download_url")),
                                  ("overlay", hidden.get("overlay_download_url"))):
                    oid = _object_id(url)
                    if oid:
                        case.db.execute("insert into memory_media(snap_id, role, object_id, url, key_b64, iv_b64, key_basis, is_private, "
                                        "marked_deleted, size, format, captured_ts, source) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                        (r["snap_id"], role, oid, url, key, iv, basis, r["is_private"], 1 if r.get("has_deleted") else 0,
                                         r.get("remote_size") if role == "media" else None, r.get("format") if role == "media" else None,
                                         r["capture_ts"], r["_source"]))
                        st["objects_with_address"] += 1
            rows.append(r)
            if r["capture_ts"]:
                case.db.execute("insert into events(ts,kind,category,title,detail,ref,source) values(?,?,?,?,?,?,?)",
                                (r["capture_ts"], "memory_captured", "Memories",
                                 "Memory captured" + (" (My Eyes Only)" if r["is_private"] else ""),
                                 " · ".join(str(x) for x in (r.get("format"), r.get("device"),
                                            "has location" if r.get("latitude") else None) if x),
                                 r["snap_id"], r["_source"]))
        case.add_artifact("memories", "Memories", "Memories", rows,
                          "Every saved snap with capture and save times, time zone, device, dimensions, location flag and "
                          "My Eyes Only status (memories_entry.is_private). Keys are reported as present, not shown.",
                          "databases/memories.db:memories_snap ⋈ memories_entry ⋈ memories_media", "DATA", "capture_ts")
        st["memories"] = len(rows)
        st["my_eyes_only"] = sum(r["is_private"] for r in rows)
        st["with_location"] = sum(1 for r in rows if r.get("latitude"))
        dev = Counter(r["device"] for r in rows if r["device"])
        case.add_artifact("memories_devices", "Devices that created memories", "Memories",
                          [{"device": k, "memories": v, "_source": "databases/memories.db:memories_snap"} for k, v in dev.most_common()],
                          "Device / app strings recorded on each saved snap: which phones the owner used over time.",
                          "databases/memories.db:memories_snap", "DATA")
        try:
            o = v["out"]
            try:
                meo = con.execute("select count(*) from memories_meo_confidential").fetchone()[0]
            except Exception:
                meo = 0                              # the table is absent in app versions without the vault
            compared = o["agree"] + o["differ"]
            meo_rows = [{"check": "Vault record in the table now", "value": meo,
                         "meaning": "My Eyes Only is set up" if meo else "My Eyes Only is not set up on this account now",
                         "_source": "databases/memories.db:memories_meo_confidential"},
                        {"check": "Vault records found in all (table, earlier copies, released space, preferences)", "value": o["records"],
                         "meaning": "each with the passcode hash it carries; see the My Eyes Only page", "_source": "databases/memories.db"},
                        {"check": "Items in the vault", "value": o["items"],
                         "meaning": "saved snaps of entries marked private that are not marked deleted, as the app counts them",
                         "_source": "databases/memories.db:memories_entry.is_private"},
                        {"check": "Originals kept after a move to the vault", "value": o["originals_marked_deleted"],
                         "meaning": "the app copies a snap into the vault and keeps the original row, marked deleted",
                         "_source": "databases/memories.db:memories_snap.has_deleted"},
                        {"check": "Item keys unwrapped with the master key", "value": f"{o['unwrapped']} of {o['wrapped']}",
                         "meaning": "AES-256-CBC with master_key and master_key_iv; the padding proves the key fits",
                         "_source": "databases/memories.db:memories_snap.encrypted_media_key"},
                        {"check": "Unwrapped keys equal to the key the app kept in the clear", "value": f"{o['agree']} of {compared}",
                         "meaning": "all agree" if compared and not o["differ"] else
                                    ("no item has both forms" if not compared else f"{o['differ']} differ"),
                         "_source": "databases/memories.db:memories_snap.media_key"}]
            case.add_artifact("my_eyes_only", "My Eyes Only status", "Memories", meo_rows,
                              "Whether the private Memories vault exists, how many saved snaps are in it, and whether its keys fit.",
                              "databases/memories.db", "DATA")
            st["meo_confidential_rows"] = meo
            case.set_meta("vault", o)
            if o["wrapped"]:
                ctx.log(f"memories: vault item keys unwrapped {o['unwrapped']} of {o['wrapped']}; compared with the app's own "
                        f"clear column: {compared}, " + ("all agree" if not o["differ"] else f"{o['differ']} differ"))
        except Exception as e:
            ctx.log(f"memories: my eyes only check failed: {e}")
        for name, sql, title, desc in [
            ("memories_audit", "select * from audit", "Memories audit log", "Memories key/audit actions with notes and times."),
            ("memories_entries", "select * from memories_entry", "Memories entries", "Memory entries (a story-like group of saved snaps); is_private = My Eyes Only."),
            ("friendship_flashbacks", "select * from friendship_flashbacks", "Friendship flashbacks", "Flashback stories generated from a conversation's history."),
            ("friendship_flashback_messages", "select * from friendship_flashbacks_message", "Flashback messages", "Messages referenced by flashbacks (creator user id)."),
            ("memories_upload_status", "select * from memories_snap_upload_status", "Memories upload status", "Backup upload state and errors per saved snap."),
        ]:
            try:
                case.add_artifact(name, title, "Memories", [dict(x) for x in con.execute(sql)], desc, "databases/memories.db", "DATA")
            except Exception as e:
                ctx.log(skip_note("memories", name, e))
    try:
        links = _link_cached(ctx, stored, st)
    except Exception as e:                    # a link is an addition: the records and the files are listed without it
        links = {}
        ctx.log(f"memories: cached files not linked to records: {e}")
    files = [{"relpath": r, "folder": r.split("/")[2], "file_id": r.split("/")[-1].split(".")[0], "type": f["magic"],
              "size": f["size"], "sha256": f["sha256"], "memory_snap_id": (links.get(r) or {}).get("snap_id"),
              "link_basis": (links.get(r) or {}).get("basis"), "link": (links.get(r) or {}).get("how"), "_source": r}
             for r, f in ctx.files.items() if r.startswith("files/file_manager/memories_")]
    case.add_artifact("memories_files", "Memories files on the device", "Memories", files,
                      "Locally cached memories media, thumbnails, overlays and edit records. The file name is not derived from any "
                      "identifier of a record; a media file is linked to the one stored object whose size on the server, kind and "
                      "picture size it fits (INFER), and listed without a link when several or none fit.",
                      "files/file_manager/memories_*", "DATA")
    st["files"] = len(files)
    case.commit()
    ctx.log(f"memories: {dict(st)}")
    return dict(st)
