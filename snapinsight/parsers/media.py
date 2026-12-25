"""Media files, the content-cache index, and message attribution.

Chain:
  arroyo message_content 4.5[].3..2  (21-char media id)
    -> cache_controller.db CACHE_FILE_CLAIM.EXTERNAL_KEY  '<ctx>.<ctx>-<media id>[.<variant>]'
    -> CACHE_KEY  -> files/native_content_manager/com.snap.file_manager_*_SCContent_*/<CACHE_KEY>[_range]
Cached files are stored already decrypted (JPEG/MP4/PNG/WebP).
"""
from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from typing import Dict, List

from .. import crosscheck, proto
from . import skip_note
from ..case import jdump
from ..evidence import MEDIA_TYPES
from ..sqlite_forensics import open_copy

EXT_RX = re.compile(r"^(?P<ctx>[A-Za-z0-9_\-]+?)\.(?P=ctx)-(?P<key>.+)$")
MEDIA_ID_RX = re.compile(r"^([A-Za-z0-9_\-]{21})(?:[.~]|$)")
CHAT_CTX = {"chat_snap", "snap", "chat_media", "chat_media_thumbnail"}
AREAS = [
    (r"^files/native_content_manager/com\.snap\.file_manager_3_SCContent_", "Content cache (user)"),
    (r"^files/native_content_manager/com\.snap\.file_manager_4_SCContent_", "Content cache (shared)"),
    (r"^files/native_content_manager/", "Content cache (other)"),
    (r"^files/file_manager/memories", "Memories"),
    (r"^files/file_manager/(snap_first_frame|snap_loading_frame|story_snap|media_package_thumb|media)/", "Snap / story frames"),
    (r"^files/file_manager/", "App file manager"),
    (r"^files/bloops/", "Bloops (AI selfies)"),
    (r"^files/streaming/", "Streamed media (ExoPlayer)"),
    (r"^files/(composer_cache|valdi_cache)/", "UI resources"),
    (r"^app_webview/", "WebView"),
]


def area_of(rel: str) -> str:
    for rx, name in AREAS:
        if re.search(rx, rel):
            return name
    return "Other"


def _rows(con, table: str, ctx):
    """Rows of a cache-index table, or nothing when this app version does not have it."""
    try:
        return con.execute(f"select rowid, * from {table}").fetchall()
    except Exception as e:  # older / newer schema: note it and carry on with the other tables
        ctx.log(skip_note("media", table, e))
        return []


def parse(ctx) -> Dict:
    case = ctx.case
    stats = Counter()
    case.db.execute("delete from events where kind='cache_delete'")
    case.db.execute("delete from media_files")
    # ---------------------------------------------------------------- index
    claims_by_key: Dict[str, List[Dict]] = defaultdict(list)
    meta_by_key: Dict[str, Dict] = {}
    claim_rows, tomb_rows, meta_rows = [], [], []
    p = ctx.path("databases/native_content_manager/cache_controller.db")
    if p:
        with open_copy(p) as con:
            for r in _rows(con, "CACHE_FILE_METADATA", ctx):
                r = dict(r)
                crm = proto.decode(r.get("CONTENT_RETRIEVAL_METADATA") or b"")
                url = next((f.text for _, f in proto.walk(crm) if f.is_printable_text and (f.text or "").startswith("http")), None)
                row = {"cache_key": r.get("CACHE_KEY"), "user_id": r.get("USER_ID") or None, "storage_type": r.get("STORAGE_TYPE"),
                       "type": r.get("TYPE"), "file_size": r.get("FILE_SIZE_BYTES"), "known_length": r.get("KNOWN_CONTENT_LENGTH_BYTES"),
                       "last_read_ts": r.get("LAST_READ_TIMESTAMP_MILLIS") or None, "deleted_ts": r.get("DELETED_TIMESTAMP_MILLIS") or None,
                       "source_url": url, "_source": f"databases/native_content_manager/cache_controller.db:CACHE_FILE_METADATA:rowid={r['rowid']}"}
                meta_by_key[r.get("CACHE_KEY")] = row
                meta_rows.append(row)
            for r in _rows(con, "CACHE_FILE_CLAIM", ctx):
                r = dict(r)
                ext = r.get("EXTERNAL_KEY") or ""
                m = EXT_RX.match(ext)
                ctxname = m.group("ctx") if m else (ext.split(".")[0] if "." in ext else ext[:40])
                key = m.group("key") if m else ext
                mid = MEDIA_ID_RX.match(key)
                row = {"cache_key": r.get("CACHE_KEY"), "context": ctxname, "media_context_type": r.get("MEDIA_CONTEXT_TYPE"),
                       "external_key": ext, "media_id": mid.group(1) if mid else None, "user_id": r.get("USER_ID") or None,
                       "created_ts": r.get("CREATION_TIMESTAMP_MILLIS") or None, "expires_ts": r.get("EXPIRATION_TIMESTAMP_MILLIS") or None,
                       "deleted_ts": r.get("DELETED_TIMESTAMP_MILLIS") or None, "authoritative": r.get("IS_AUTHORITATIVE"),
                       "_source": f"databases/native_content_manager/cache_controller.db:CACHE_FILE_CLAIM:rowid={r['rowid']}"}
                claims_by_key[r.get("CACHE_KEY")].append(row)
                claim_rows.append(row)
            for r in _rows(con, "CACHE_FILE_SAMPLED_TOMBSTONE", ctx):
                r = dict(r)
                tomb_rows.append({"cache_key": r.get("CACHE_KEY"), "media_context_type": r.get("MEDIA_CONTEXT_TYPE"),
                                  "deletion_reason": r.get("DELETION_REASON"), "bytes_deleted": r.get("BYTES_DELETED"),
                                  "deleted_ts": r.get("DELETED_TIMESTAMP_MILLIS"), "shared": r.get("IS_SHARED"),
                                  "user_id": r.get("USER_ID") or None,
                                  "_source": f"databases/native_content_manager/cache_controller.db:CACHE_FILE_SAMPLED_TOMBSTONE:rowid={r['rowid']}"})
            try:
                runs = [dict(x) for x in con.execute("select * from TASK_RUN_LOGS")]
            except Exception:
                runs = []
        # context name per numeric MEDIA_CONTEXT_TYPE (learned from the claims themselves)
        ctx_names = defaultdict(Counter)
        for c in claim_rows:
            ctx_names[c["media_context_type"]][c["context"]] += 1
        ctx_label = {k: v.most_common(1)[0][0] for k, v in ctx_names.items()}
        for t in tomb_rows:
            t["context_guess"] = ctx_label.get(t["media_context_type"])
        case.add_artifact("cache_claims", "Content-cache claims", "Media", claim_rows,
                          "Why each cached file exists: the feature that claimed it (context), its external key (media id / URL), and when.",
                          "databases/native_content_manager/cache_controller.db:CACHE_FILE_CLAIM", "DATA", "created_ts")
        case.add_artifact("cache_files", "Content-cache file index", "Media", meta_rows,
                          "Index of cached content files with size, last-read time and original CDN URL.",
                          "databases/native_content_manager/cache_controller.db:CACHE_FILE_METADATA", "DATA", "last_read_ts")
        case.add_artifact("cache_tombstones", "Deleted cache files (tombstones)", "Media", tomb_rows,
                          "Sampled records of cached files the app deleted: when, how many bytes, and which feature they belonged to. "
                          "Proof that content existed on the device even though the file is gone.",
                          "databases/native_content_manager/cache_controller.db:CACHE_FILE_SAMPLED_TOMBSTONE", "DATA", "deleted_ts")
        if runs:
            case.add_artifact("cache_task_runs", "Cache maintenance runs", "Media", runs,
                              "Last run of each cache maintenance task (ms).", "cache_controller.db:TASK_RUN_LOGS", "DATA")
        for t in tomb_rows:
            case.db.execute("insert into events(ts,kind,category,title,detail,ref,source) values(?,?,?,?,?,?,?)",
                            (t["deleted_ts"], "cache_delete", "Cache deletions",
                             f"Cached {t.get('context_guess') or 'content'} deleted ({t['bytes_deleted']} bytes)",
                             f"reason {t['deletion_reason']} · key {t['cache_key']}", t["cache_key"], t["_source"]))
        stats["claims"] = len(claim_rows)
        stats["tombstones"] = len(tomb_rows)

    # ---------------------------------------------------------------- message links
    mm_by_media = defaultdict(list)
    for mmid, msg_id, media_id in case.db.execute("select id, message_id, media_id from message_media where media_id is not null"):
        mm_by_media[media_id].append((mmid, msg_id))

    # ---------------------------------------------------------------- files
    rows = []
    linked_msgs = set()
    for rel, f in ctx.files.items():
        if not (rel.startswith("files/") or rel.startswith("app_webview/")):
            continue
        typ = f["magic"]
        a = area_of(rel)
        in_cache = rel.startswith("files/native_content_manager/com.snap.file_manager_")
        if typ not in MEDIA_TYPES and not in_cache and a not in ("Memories", "Snap / story frames", "Bloops (AI selfies)", "Streamed media (ExoPlayer)"):
            continue
        if a == "UI resources" and typ == "webp" and f["size"] < 20000:
            continue  # app icons/resources: hashed in the manifest, not shown as media
        name = rel.split("/")[-1]
        key = name.split("_")[0] if in_cache else None
        fragment = 1 if in_cache and re.search(r"_\d+-\d+$", name) else 0
        cl = claims_by_key.get(key, []) if key else []
        md = meta_by_key.get(key, {}) if key else {}
        context = cl[0]["context"] if cl else None
        ext = cl[0]["external_key"] if cl else None
        first_seen = min([c["created_ts"] for c in cl if c["created_ts"]], default=None)
        linked_kind = linked_id = None
        msg_id = None
        for c in cl:
            if c["media_id"] and c["media_id"] in mm_by_media and c["context"] in CHAT_CTX:
                linked_kind, linked_id = "message_media", c["media_id"]
                for mmid, mid in mm_by_media[c["media_id"]]:
                    msg_id = msg_id or mid
                    linked_msgs.add(mid)
                    if not fragment:
                        case.db.execute("""update message_media set file_relpath=?, file_type=?, file_sha256=?, file_size=?,
                                           cache_key=?, link_basis=? where id=? and (file_relpath is null or file_size < ?)""",
                                        (rel, typ, f["sha256"], f["size"], key,
                                         f"cache claim '{c['context']}' external key → cache key {key}", mmid, f["size"]))
                break
        if not linked_kind and cl:
            c0 = cl[0]
            linked_kind = c0["context"]
            linked_id = c0["media_id"] or (c0["external_key"] or "")[-60:]
        rows.append((rel, f["size"], f["sha256"], typ, a, key, context, ext, linked_kind, linked_id, msg_id,
                     first_seen, md.get("last_read_ts"), md.get("deleted_ts"), fragment,
                     jdump({"claims": len(cl), "source_url": md.get("source_url")}) if (cl or md) else None,
                     f"{rel}" + (f" ; cache_controller.db key {key}" if key else "")))
        stats["files_" + a] += 1
    case.db.executemany("""insert or replace into media_files(relpath,size,sha256,type,area,cache_key,context,external_key,
        linked_kind,linked_id,message_id,first_seen_ts,last_read_ts,deleted_ts,fragment,extra,source)
        values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    for rel, *_ in rows:
        case.db.execute("update evidence_files set parsed_by=coalesce(parsed_by,'media') where relpath=?", (rel,))
    stats["media_files"] = len(rows)
    stats["messages_with_cached_media"] = len(linked_msgs)
    # claims that point at media no longer on disk
    present = {r[5] for r in rows if r[5]}
    missing = [c for c in claim_rows if c["cache_key"] not in present and c["context"] in CHAT_CTX]
    if missing:
        case.add_artifact("chat_media_claims_without_file", "Chat media claimed but not on disk", "Media", missing,
                          "Chat/snap media the cache index references whose file is no longer present (expired or deleted).",
                          "cache_controller.db:CACHE_FILE_CLAIM", "DATA", "created_ts")
    stats["chat_claims_without_file"] = len(missing)
    check = crosscheck.Files()
    for rel, kind, typ in case.db.execute("""select distinct file_relpath, media_type, file_type from message_media
                                             where file_relpath is not null and media_type is not null""").fetchall():
        check.add({"file_type": typ}, {"media_type": kind}, None, rel)
    case.set_meta(crosscheck.KEY + check.id, check.result())
    if check.records:
        ctx.log(check.sentence())
    # richer tables from the media investigation (decoded ContentAttribution / DeletionReason enums,
    # journal, media packages, bloops, streaming cache, sent/received attribution)
    try:
        from .ext import media_cache as mc
        extra = [
            ("cache_claims", "cache_file_claims", "Content-cache claims", "Why each cached file exists: feature (context), decoded attribution, external key, times."),
            ("cache_files", "cache_file_metadata", "Content-cache file index", "Cached content files with size, last-read time, decoded retrieval metadata and lifecycle."),
            ("cache_tombstones", "cache_tombstones", "Deleted cache files (tombstones)", "Sampled records of cached files the app deleted (bytes, time, decoded reason)."),
            ("cache_misc", "cache_misc", "Cache key virtualization & policies", "Virtual cache keys, task runs, playback stats and per-context policies."),
            ("file_manager_journal", "journal", "File-manager journal", "journal.db entries for files/file_manager (key, sizes, update/read/expiry times)."),
            ("media_packages", "media_packages", "Media packages", "Snap send/save packages linking media ids and edits."),
            ("network_mapping", "network_mapping", "Cached network mapping", "file_manager_4_config_/cached_network_mapping.bin decoded."),
            ("streaming_cache", "streaming_cache", "Streamed media cache", "ExoPlayer cache index for streamed media."),
            ("bloops", "bloops", "Bloops (AI selfie) cache", "Bloops animation frame folders and FriendBloopsDataStorage."),
            ("media_attribution", "media_table", "Media attribution (sent / received)", "Every cached media file with linked entity, direction (sent/received) and embedded-metadata presence."),
        ]
        for name, fn, title, desc in extra:
            try:
                rows = mc.EXTRACTORS[fn](ctx.root)
                case.add_artifact(name, title, "Media", rows, desc, "see _source per row", "DATA")
                stats["x_" + name] = len(rows)
            except Exception as e:
                ctx.log(skip_note("media", name, e))
    except Exception as e:
        ctx.log(f"media: media_cache extension unavailable: {e}")
    case.commit()
    ctx.log(f"media: {dict(stats)}")
    return dict(stats)
