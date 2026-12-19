"""Memories (databases/memories.db) and on-device memories media.

Records come from memories_snap joined to memories_entry (is_private = My Eyes
Only entry) and memories_media.  Coordinates are written by the location stage.

Known gap (stated, not guessed): files under files/file_manager/memories_*/ are
named <32 uppercase hex>.<variant>.0.  That id is not a plain MD5/SHA of any
memories.db identifier (tested: snap _id, media_id, entry id, external_id,
memories_media._id, in raw/upper/no-dash forms) and byte sizes do not match the
stored sizes, so files are listed but not linked to individual records.
"""
from __future__ import annotations

from collections import Counter
from typing import Dict

from ..sqlite_forensics import open_copy
from . import skip_note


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
                            "multi_snap_group_id", "external_id", "copy_from_snap_id", "snap_status", "content_score") if c in cols]
        sql = ("select s.rowid as _rid, s._id as snap_id, s.media_id, s.memories_entry_id, "
               + ", ".join("s." + c for c in want)
               + ", (s.media_key is not null and s.media_key<>'') as has_media_key, "
                 "(s.encrypted_media_key is not null and s.encrypted_media_key<>'') as has_encrypted_media_key, "
                 "e.is_private, e.title as entry_title, e.source as entry_source, e.status as entry_status, "
                 "e.create_time as entry_create_time, mm.format, mm.size as remote_size, "
                 "(mm.download_url is not null) as has_download_url "
                 "from memories_snap s left join memories_entry e on e._id=s.memories_entry_id "
                 "left join memories_media mm on mm._id=s.media_id")
        rows = []
        for r in con.execute(sql):
            r = dict(r)
            r["capture_ts"] = r.get("snap_capture_time") or r.get("create_time")
            r["device"] = r.get("snap_create_user_agent") or r.get("device_firmware_info")
            r["is_private"] = 1 if r.get("is_private") else 0
            r["_source"] = f"databases/memories.db:memories_snap:rowid={r.pop('_rid')}"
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
            meo = con.execute("select count(*) from memories_meo_confidential").fetchone()[0]
            meo_rows = [{"check": "memories_meo_confidential rows (passcode hash / master key)", "value": meo,
                         "meaning": "My Eyes Only is set up" if meo else "My Eyes Only has not been set up on this account",
                         "_source": "databases/memories.db:memories_meo_confidential"},
                        {"check": "memories_entry rows with is_private = 1", "value": st["my_eyes_only"],
                         "meaning": "saved snaps kept in My Eyes Only", "_source": "databases/memories.db:memories_entry.is_private"}]
            case.add_artifact("my_eyes_only", "My Eyes Only status", "Memories", meo_rows,
                              "Whether the private Memories vault exists and how many saved snaps are in it.",
                              "databases/memories.db", "DATA")
            st["meo_confidential_rows"] = meo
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
    files = [{"relpath": r, "folder": r.split("/")[2], "file_id": r.split("/")[-1].split(".")[0], "type": f["magic"],
              "size": f["size"], "sha256": f["sha256"], "_source": r}
             for r, f in ctx.files.items() if r.startswith("files/file_manager/memories_")]
    case.add_artifact("memories_files", "Memories files on the device", "Memories", files,
                      "Locally cached memories media, thumbnails, overlays and edit records. The file id is not linked to a "
                      "memories.db record.", "files/file_manager/memories_*", "DATA")
    st["files"] = len(files)
    case.commit()
    ctx.log(f"memories: {dict(st)}")
    return dict(st)
