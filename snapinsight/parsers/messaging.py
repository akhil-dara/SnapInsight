"""arroyo.db – conversations and messages (live + recovered).

Field paths used below (enums.py says what each meaning rests on, crosscheck.py compares them on every case):

  message_content
    1            server message id
    2.1          sender user id (16-byte UUID)            == conversation_message.sender_id
    3.1.1.1      conversation id                          == client_conversation_id
    4.2          content type (absent => 0)               == content_type column
    4.3.N        E2E envelope (nonce/tag/ephemeral key); text is stored decrypted
    4.4.<slot>   payload; slot identifies the kind (enums.PAYLOAD_SLOTS)
    4.4.2.1      chat text
    4.5[].2      CDN URL of each remote media
    4.5[].3..2   21-char media id  ->  cache_controller.db EXTERNAL_KEY suffix
    …19.1 / 19.2 32-byte AES key / 16-byte IV of a media item
    6.1 / 6.2    created / read ms
    6.4 / 6.5 / 6.6   seen_by / released_by / saved_by (compared with their columns on every case)
    6.12.1       quoted server message id
    6.14[]       reactions: 1.1 user, 2.1 intention, 2.2 emoji, 3 reaction id
    6.19         bundle: 1 bundle id, 2 index, 3 size
"""
from __future__ import annotations

import json
import re
import uuid
from collections import Counter, defaultdict
from typing import Dict, List, Optional, Tuple

from .. import crosscheck, enums, proto, sensitive
from ..case import jdump
from ..sqlite_forensics import RecordCarver, open_copy

# 21 characters for media; thumbnail and some snap keys are longer (26 and 60-63 seen), so the
# join key is "the token at this path", not a fixed length.
MEDIA_ID_RX = re.compile(r"[A-Za-z0-9_\-]{21}")   # used with fullmatch: "$" would accept a trailing newline
LONG_KEY_RX = re.compile(r"[A-Za-z0-9_\-]{22,64}")
URL_RX = re.compile(r"^https?://")
_PLACE_RX = re.compile(r"[A-Za-z_]*-?(-?\d+\.\d+),(-?\d+\.\d+)(?:,(\d+(?:\.\d+)?))?")
MAX_BUNDLE_SIZE = 1000


def _uuid_from(f: Optional[proto.Field]) -> Optional[str]:
    if f is None:
        return None
    if f.as_uuid:
        return f.as_uuid
    if f.children:
        g = proto.first(f.children, (1,))
        return g.as_uuid if g is not None else None
    return None


def _user_list(md, num) -> List[str]:
    out = []
    for f in proto.find_all(md, (num,)):
        u = _uuid_from(proto.first(f.children, (1,)) if f.children else None)
        if not u and f.wt == proto.WT_LEN and len(f.raw) == 18 and f.raw[:2] == b"\x0a\x10":
            u = str(uuid.UUID(bytes=f.raw[2:18]))
        if u:
            out.append(u)
    return out


def _strings(fields, min_len=3, limit=12) -> List[str]:
    seen, out = set(), []
    for p, f in proto.walk(fields):
        if f.wt == proto.WT_LEN and f.is_printable_text and len(f.raw) >= min_len:
            s = f.text
            if s not in seen and not (f.children and len(s) < 6):
                seen.add(s)
                out.append(s)
        if len(out) >= limit:
            break
    return out


_NOUN = {"image": ("photo", "photos"), "video": ("video", "videos"), "video_no_sound": ("video without sound", "videos without sound"),
         "audio": ("voice note", "voice notes"), "animated_image": ("GIF", "GIFs")}


def media_summary(types) -> Optional[str]:
    """'Photo', '2 photos and video', 'Voice note' for the items of a chat media message."""
    from collections import Counter
    cnt = Counter(t for t in types if t in _NOUN)
    if not cnt:
        return None
    parts = []
    for t, n in cnt.items():
        one, many = _NOUN[t]
        parts.append(f"{n} {many}" if n > 1 else one)
    text = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return text[0].upper() + text[1:]


def reaction_label(r: Dict) -> str:
    """What a reaction is, in words.  A reaction is either an emoji the sender picked, stored as text, or one of the
    app's built-in Bitmoji reactions, stored as a type number (the app's ReactionContent: mIntentionType, mEmoji)."""
    if r.get("emoji"):
        return r["emoji"]
    n = r.get("intention")
    if n is None:
        return "Reaction"
    return enums.REACTION_INTENTION.get(n) or f"Bitmoji reaction, type {n}"


def decode_message(blob: bytes, owner: Optional[str]) -> Dict:
    """Decode one message_content blob into a flat dict (+ media list)."""
    fields = proto.decode(blob) or []
    d: Dict = {"media": [], "lists": {}, "details": {}}
    payload_f = proto.first(fields, (4, 4))
    payload = payload_f.children if payload_f is not None else None
    if payload_f is not None and payload is None and payload_f.raw:
        # 4.4 is always a message.  The generic decoder declines some short byte strings that
        # look like keys (12/16/32 bytes); at this known path decode it regardless.
        payload = proto.decode(payload_f.raw)
        if payload:
            payload_f.children = payload
    slots = [f.num for f in (payload or [])]
    slot = next((s for s in slots if s in enums.PAYLOAD_SLOTS), slots[0] if slots else None)
    d["slot"] = slot
    d["kind"] = enums.PAYLOAD_SLOTS.get(slot, f"payload_{slot}" if slot else "empty")
    d["ct_proto"] = proto.get_int(fields, (4, 2), 0)
    d["sender_pb"] = proto.get_uuid(fields, (2, 1))
    d["text"] = proto.get_text(fields, (4, 4, 2, 1)) or proto.get_text(payload or [], (2, 1))
    # encryption envelope slot (stored content is already decrypted)
    enc = proto.first(fields, (4, 3))
    if enc is not None and enc.children:
        d["encryption"] = "envelope-4.3.%s" % ",".join(str(c.num) for c in enc.children)

    summary = None
    if d["kind"] == "text":
        summary = d["text"]
    elif d["kind"] == "status":
        summary = _status(payload, d)
    elif d["kind"] == "snap":
        summary = _snap_extras(payload, d)
    elif d["kind"] == "notification_item":
        ni = proto.first(payload, (25,))
        k = ni.children if ni is not None else []
        cat, title, body = proto.get_text(k, (2,)), proto.get_text(k, (3,)), proto.get_text(k, (4,))
        link = next((s for s in _strings(k, 8, 40) if s.startswith("snapchat://") or "://" in s), None)
        d["details"].update(category=cat, title=title, body=body, link=link)
        summary = f"[{cat}] {title} — {body}" if cat else body
    elif d["kind"] in ("share", "story_reply"):
        summary = _share(payload, slot, d)
    elif d["kind"] in ("sticker", "creative_tool_item", "map_reaction", "ad"):
        sub = proto.first(payload, (slot,))
        strs = _strings(sub.children if sub is not None and sub.children else [], 3, 10)
        d["details"]["strings"] = strs
        summary = ", ".join(s for s in strs if not URL_RX.match(s))[:300] or None
    d["summary"] = summary
    links = _links(payload, d.get("text"))
    if links:
        d["details"]["links"] = links

    # ---- media references -------------------------------------------------
    keys = []
    for p, f in proto.walk(payload):
        if p[-1] == 19 and f.children:
            k = proto.get_bytes(f.children, (1,))
            iv = proto.get_bytes(f.children, (2,))
            if k and iv and len(k) == 32 and len(iv) == 16:
                keys.append((k, iv))
    dims = []
    for p, f in proto.walk(payload):
        if p[-1] == 5 and f.children and len(f.children) == 2 and all(c.wt == 0 for c in f.children):
            w, h = proto.get_int(f.children, (1,)), proto.get_int(f.children, (2,))
            if w and h and 16 <= w <= 10000 and 16 <= h <= 10000:
                dims.append((w, h))
    media_refs = proto.find_all(fields, (4, 5))
    d["media_lists"] = len(media_refs)
    idx = 0
    for mr in media_refs:
        for item in (mr.children or []):
            if not item.children:
                continue
            url = None
            mids, longs = [], []
            for p, f in proto.walk(item.children):
                if f.wt == proto.WT_LEN and f.is_printable_text:
                    t = f.text
                    if URL_RX.match(t) and not url:
                        url = t
                    elif MEDIA_ID_RX.fullmatch(t):
                        mids.append(t)
                    elif LONG_KEY_RX.fullmatch(t) and tuple(p[-4:]) == (1, 3, 2, 2):
                        longs.append(t)   # thumbnail / long snap key at the media-id path
            mids = mids or longs
            if not (url or mids):
                continue
            k = keys[idx] if idx < len(keys) else (None, None)
            wh = dims[idx] if idx < len(dims) else (None, None)
            code = proto.get_int(item.children, (8,))
            mtype = enums.MEDIA_REF_TYPE[code][0] if code in enums.MEDIA_REF_TYPE else (f"type {code}" if code is not None else None)
            d["media"].append({"idx": idx, "media_id": mids[0] if mids else None, "url": url,
                               "key_b64": proto.b64(k[0]), "iv_b64": proto.b64(k[1]),
                               "width": wh[0], "height": wh[1], "media_type": mtype})
            idx += 1
    if not d["media"] and keys:  # keys without refs (rare)
        for i, (k, iv) in enumerate(keys):
            d["media"].append({"idx": i, "media_id": None, "url": None, "key_b64": proto.b64(k),
                               "iv_b64": proto.b64(iv), "width": None, "height": None, "media_type": None})
    _playback(d)
    if d["kind"] == "media" and d["media"]:
        types = [m["media_type"] for m in d["media"]]
        if all(t == "audio" for t in types):
            d["kind"] = "voice_note"            # chat media whose every item is AUDIO: how the app sends a voice note
            d["details"]["voice_note_basis"] = "APK+DATA"
            d["details"]["voice_note_note"] = "chat media (payload 4.4.3) whose media is of type AUDIO (media reference field 8)"
        if not d.get("summary"):
            d["summary"] = media_summary(types)

    # ---- metadata (field 6) -------------------------------------------------
    md_f = proto.first(fields, (6,))
    md = md_f.children if md_f is not None else []
    d["created_pb"] = proto.get_int(md, (1,))
    d["read_pb"] = proto.get_int(md, (2,))
    for num, (name, basis, _why) in enums.METADATA_LISTS.items():
        lst = _user_list(md, num)
        if lst:
            d["lists"][name] = lst
    replays = []
    for r in proto.find_all(md, (enums.REPLAY_FIELD,)):
        k = r.children or []
        u = _uuid_from(proto.first(k, (1, 1))) or proto.get_uuid(k, (1, 1))
        if u:
            replays.append({"user": u, "count": proto.get_int(k, (2,), 1)})
    if replays:
        d["lists"]["replayed_by"] = [x["user"] for x in replays]
        d["details"]["replays"] = replays
    reactions = []
    for r in proto.find_all(md, (14,)):
        k = r.children or []
        r = {"user": _uuid_from(proto.first(k, (1, 1))) or proto.get_uuid(k, (1, 1)),
             "intention": proto.get_int(k, (2, 1)),
             "emoji": proto.get_text(k, (2, 2)),
             "reaction_id": proto.get_int(k, (3,))}
        r["label"] = reaction_label(r)
        if not r.get("emoji") and r.get("intention") in enums.REACTION_GLYPH:
            r["glyph"] = enums.REACTION_GLYPH[r["intention"]]
        reactions.append(r)
    d["reactions"] = reactions
    d["quoted_pb"] = proto.get_int(md, (12, 1))
    b = proto.first(md, (19,))
    d["bundle_pb"] = None
    if b is not None and b.children:
        d["bundle_pb"] = proto.get_uuid(b.children, (1, 1)) or _uuid_from(proto.first(b.children, (1,))) or proto.get_text(b.children, (1,))
        d["bundle_index"] = proto.get_int(b.children, (2,), 0)
        bs = proto.get_int(b.children, (3,))
        d["bundle_size"] = bs if isinstance(bs, int) and 1 <= bs <= MAX_BUNDLE_SIZE else None
    # unexplained metadata fields kept for the analyst
    known = {1, 2, 4, 5, 6, 10, 11, 12, 14, 18, 19}
    extra = {}
    for f in md:
        if f.num not in known:
            extra[f"6.{f.num}"] = f.value if f.wt == 0 else (f.as_uuid or f.raw[:24].hex())
    if extra:
        d["details"]["metadata_other"] = extra
    return d


LINK_RX = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.I)


def _links(payload, text) -> List[str]:
    """Web links in a message: the URL attributes Snapchat stores beside chat text (4.4.2.2[].4.2, the app's
    TextUrlAttribute), plus any address written in the text itself."""
    out: List[str] = []
    t = proto.first(payload or [], (2,))
    for p, f in proto.walk(t.children if t is not None and t.children else []):
        if f.wt == proto.WT_LEN and f.is_printable_text and "://" in (f.text or "") and p[:1] == (2,):
            out.append(f.text)
    for m in LINK_RX.findall(text or ""):
        m = m.rstrip(".,);!?")
        if m not in out:
            out.append(m)
    return out


def _story_ref(k) -> Dict:
    """The story id block used by shares and story replies: 1.1 = 26 (story kind), 1.2 = poster user id, 2 = snap id."""
    return {"poster": proto.get_text(k, (1, 2)), "story_kind": proto.get_int(k, (1, 1)), "story_snap_id": proto.get_text(k, (2,))}


def _share(payload, slot, d) -> Optional[str]:
    """Shares (4.4.5.<n>) and story replies (4.4.7).  Each inner slot is identified from its content in this
    evidence; the app's own names for these message types exist in its native library but not their numbers.
    Media keys stay in message_media and are never put in the summary."""
    sh: Dict = {}
    if slot == 7:                                     # story reply: the story snap, the reply text, the story id
        sr = proto.first(payload, (7,))
        k = sr.children if sr is not None and sr.children else []
        ref = proto.first(k, (19,))
        sh = {"type": "story_reply", "label": "Reply to a story", "basis": "DATA",
              "reply_text": proto.get_text(k, (11, 1)), **(_story_ref(ref.children) if ref is not None and ref.children else {})}
        if sh.get("reply_text") and not d.get("text"):
            d["text"] = sh["reply_text"]
        d["details"]["share"] = sh
        return sh.get("reply_text")
    s5 = proto.first(payload, (5,))
    inner = s5.children[0] if s5 is not None and s5.children else None
    sub = inner.num if inner is not None else None
    k = inner.children if inner is not None and inner.children else []
    if sub == 24:
        ref = proto.first(k, (3,))
        sh = {"type": "story_snap", "label": "Snap from a story", "basis": "DATA",
              "author": proto.get_uuid(k, (1, 1)), **(_story_ref(ref.children) if ref is not None and ref.children else {}),
              "note": "carries one snap of a story: who posted it (24.1), the snap itself (24.2) and its story id (24.3)"}
    elif sub == 7:
        sh = {"type": "profile", "label": "Profile shared", "basis": "INFER", "user": proto.get_uuid(k, (1, 1)),
              "note": "the share holds a single user id and nothing else; the app's UserShare type fits"}
    elif sub == 1:
        place = proto.get_text(k, (3,)) or ""
        # the place string is chosen by the sender: cap its length and use a pattern whose parts
        # cannot match the same characters (no backtracking blow-up)
        m = _PLACE_RX.fullmatch(place) if len(place) <= 64 else None
        sh = {"type": "map", "label": "Snap Map share", "basis": "DATA", "story_snap_id": proto.get_text(k, (1,)),
              "media_type": proto.get_text(k, (2,)), "place": place,
              "lat": float(m.group(1)) if m else None, "lon": float(m.group(2)) if m else None,
              "note": "story id, media type and a map position (latitude, longitude, zoom); the app's MapShare type has these three fields"}
    elif sub == 8:
        sh = {"type": "media_card", "label": "Shared photo or video", "basis": "INFER",
              "note": "carries one media key and a 270 x 480 size, the size of Cameo frames"}
    elif sub == 22:
        ids = [x for x in _strings(k, 6, 10) if "#" in x or x.isdigit()]
        sh = {"type": "item", "label": "Shared item", "basis": "INFER", "ids": ids,
              "note": "two numeric ids and a time; which Snapchat feature it came from is not decoded"}
    elif sub == 29:
        sh = {"type": "business", "label": "Content from a public account", "basis": "INFER",
              "note": "empty payload; known only from business and public accounts"}
    else:
        sh = {"type": f"share_{sub}", "label": "Shared item", "basis": "INFER", "note": f"share slot 4.4.5.{sub} not decoded"}
    sh["slot"] = f"4.4.5.{sub}" if sub else "4.4.5"
    d["details"]["share"] = sh
    return sh["label"]


def refresh(db) -> int:
    """Re-decode the shares, story replies, links and streak lines of an existing case from the stored message bytes, so a
    case made by an older version gets the new decoding without a full ingest.  Returns rows changed."""
    n = 0
    rows = db.execute("""select id, raw, kind, text, summary, details from messages where raw is not null and
                         (kind in ('share','story_reply') or text like '%http%' or text like '%www.%'
                          or (kind='status' and details like '%"STREAK"%'))""").fetchall()
    for r in rows:
        dec = decode_message(r[1], None)
        details = json.loads(r[5]) if r[5] else {}
        details.pop("strings", None)
        for key in ("share", "links"):
            if dec["details"].get(key):
                details[key] = dec["details"][key]
        db.execute("update messages set text=?, summary=?, details=? where id=?",
                   (dec["text"] or r[3], dec["summary"], jdump(details), r[0]))
        n += 1
    return n + refresh_text(db) + refresh_media(db)


def refresh_text(db) -> int:
    """Captions and group names that versions before 1.3.1 overlooked: short words that are also valid protobuf ("hi"),
    and text with invisible characters such as joined emoji.  Text that is already there stays as it is."""
    n = 0
    rows = db.execute("""select id, raw, text, details from messages where raw is not null and ((text is null and kind<>'status')
                         or (kind='status' and details like '%"group_created"%'))""").fetchall()
    for mid, raw, text, det in rows:
        dec = decode_message(bytes(raw), None)
        old = json.loads(det) if det else {}
        new = {**old, **{k: dec["details"][k] for k in ("captions", "caption_basis", "group_created") if dec["details"].get(k)}}
        if (text or dec["text"], new) != (text, old):
            db.execute("update messages set text=?, details=? where id=?", (text or dec["text"], jdump(new), mid))
            n += 1
    return n


def refresh_media(db) -> int:
    """Fill media types, voice notes, snap capture times and video lengths (1.3) from the stored message bytes."""
    have = {r[1] for r in db.execute("pragma table_info(messages)")}
    if "captured_ts" not in have:
        db.execute("alter table messages add column captured_ts INTEGER")
    if "media_type" not in {r[1] for r in db.execute("pragma table_info(message_media)")}:
        db.execute("alter table message_media add column media_type TEXT")
    db.execute("create index if not exists ix_msg_captured on messages(captured_ts)")
    n = 0
    rows = db.execute("select id, raw, kind, summary, details from messages where raw is not null and kind in ('media','snap','share','story_reply','voice_note')").fetchall()
    for mid, raw, kind, summary, det in rows:
        dec = decode_message(bytes(raw), None)
        details = json.loads(det) if det else {}
        for key in ("video_ms", "voice_note_basis", "voice_note_note", "playback"):
            if key in dec["details"]:
                details[key] = dec["details"][key]
            elif key in ("video_ms", "playback"):      # a reading an earlier version made and this one does not
                details.pop(key, None)
        new_kind = dec["kind"] if dec["kind"] == "voice_note" else kind
        new_summary = summary or (dec["summary"] if kind in ("media", "voice_note") or new_kind == "voice_note" else None)
        db.execute("update messages set kind=?, summary=?, details=?, captured_ts=? where id=?",
                   (new_kind, new_summary, jdump(details), dec.get("captured_ts"), mid))
        for m in dec["media"]:
            db.execute("update message_media set media_type=? where message_id=? and idx=?", (m.get("media_type"), mid, m["idx"]))
        n += 1
    return n


def _status(payload, d) -> Optional[str]:
    st = proto.first(payload, (8,))
    if st is None or not st.children:
        return "Status event"
    sub = st.children[0]
    d["details"]["status_slot"] = sub.num
    name, basis, why = enums.STATUS_SLOTS.get(sub.num, (f"STATUS_{sub.num}", "INFER", ""))
    d["details"]["status_type"] = name
    d["details"]["status_basis"] = basis
    k = sub.children or []
    if sub.num == 21:
        t = proto.get_int(k, (1,))
        cnt = proto.get_int(k, (2,))
        d["details"]["streak_event"] = t
        d["details"]["streak_count"] = cnt
        return f"{enums.STREAK_EVENT.get(t, f'Streak event {t}')}" + (f" — {cnt} days" if cnt else "")
    if sub.num == 8:
        secs = [f.value for p, f in proto.walk(k) if f.wt == 0 and f.value in (86400, 604800, 1209600, 2678400)]
        who = proto.get_uuid(k, (1, 1))
        d["details"]["changed_by"] = who
        d["details"]["durations_s"] = secs
        return "Chat retention setting changed" + (f" ({', '.join(_dur(s) for s in secs)})" if secs else "")
    if sub.num == 5:
        d["details"]["user"] = proto.get_uuid(k, (1, 1))
        d["details"]["value"] = proto.get_int(k, (2,))
        return "Deleted a chat"
    if sub.num == 1:
        flags = {f"f{f.num}": f.value for f in k if f.wt == 0}
        ctype = enums.SCREEN_CAPTURE_TYPE.get(flags.get("f2"))
        if d.get("ct_proto") == 11:
            ctype = "Screen recording"
        d["details"]["capture"] = {"type": ctype, "fields": flags, "target": None,
                                   "target_note": "The app has separate notices for a " + ", ".join(enums.CAPTURE_TARGETS[:-1])
                                                  + " and a " + enums.CAPTURE_TARGETS[-1] + "; the field that tells them apart "
                                                  "is not decoded, so the target is not stated."}
        return {"Screenshot": "Took a screenshot", "Screen recording": "Screen recorded"}.get(ctype, "Screen capture notice")
    if sub.num == 7:
        counts = []
        for c in proto.find_all(k, (3,)):
            if c.children:
                counts.append({"type": proto.get_int(c.children, (1,)), "count": proto.get_int(c.children, (2,), 0)})
        d["details"]["save"] = {"user": proto.get_uuid(k, (1, 1)), "number": proto.get_int(k, (2,)), "counts": counts}
        n = sum(c["count"] or 0 for c in counts)
        return "Saved to Camera Roll" + (f" ({n} item{'s' if n != 1 else ''})" if n else "")
    if sub.num == 6:
        members = [u for u in (_uuid_from(proto.first(m.children, (1,))) for m in proto.find_all(k, (2,)) if m.children) if u]
        d["details"]["group_created"] = {"creator": proto.get_uuid(k, (1, 1)), "members": members,
                                         "name": next((f.text for f in k if f.num not in (1, 2) and f.is_printable_text), None)}
        return f"Group chat created ({len(members)} members listed)"
    if sub.num == 14:
        return "Notice at the start of the conversation"
    return f"Status event ({name})"


def _playback(d) -> None:
    """How a snap plays: a photo's timer or its no-limit mark, a video's length and whether it repeats.

    The playback record (payload 4.4.11.5.2; the app's model: isInfiniteDuration, timerOrDurationSeconds) holds
    field 8, the playing time in seconds, or instead of it field 6, an empty record that marks no time limit.  Where
    the same capture was saved to Memories, field 8 equals that record's duration and field 6 goes with its
    is_infinite_duration.  Field 5 is 1 on every video with sound and says nothing about repeating.  Whether the
    snap is a photo or a video is the type of its media reference: the media record's duration slot (5.1.1.15) holds
    10000 on many photos, so it is kept as a length for a video only."""
    raw, vms = d.pop("_play", None), d.pop("_vms", None)
    if d["kind"] != "snap":
        return
    types = {m.get("media_type") for m in d["media"]} - {None}
    kind = "video" if types & {"video", "video_no_sound"} else "photo" if "image" in types else None
    if kind == "video" and vms:
        d["details"]["video_ms"] = vms
    if raw is None:
        return
    secs = raw["seconds"] if raw["seconds"] and 1 <= raw["seconds"] <= 60 else None
    if kind == "video":
        label = "Loops" if raw["no_limit"] else "Plays once" if secs or raw["ms"] else None
        d["details"]["playback"] = {"kind": "video", "seconds": secs, "no_limit": raw["no_limit"], "ms": raw["ms"] or vms, "label": label}
    else:
        label = f"{secs} s" if secs else "No limit" if raw["no_limit"] else None
        d["details"]["playback"] = {"kind": kind, "seconds": secs, "no_limit": raw["no_limit"], "label": label}


def _snap_extras(payload, d) -> Optional[str]:
    """Caption text, place stickers and lens ID carried inside a snap's own payload, and when it was captured."""
    sn = proto.first(payload, (11,))
    k = sn.children if sn is not None and sn.children else None
    if not k:
        return None
    cap = proto.get_int(k, (17, 6))           # equals the Memory's snap_capture_time to the ms when it was saved too
    if cap and 946684800000 < cap < 4102444800000:
        d["captured_ts"] = cap
    # The media record's duration slot and the playback record.  What they mean depends on whether the snap is a photo
    # or a video, which only its media reference says, so they are read here and interpreted by _playback().
    vms = proto.get_int(k, (5, 1, 1, 15))
    if vms and 0 < vms < 3_600_000:
        d["_vms"] = vms
    pb = proto.first(k, (5, 2))
    if pb is not None and (pb.children is not None or not pb.raw):
        pk = pb.children or []
        ms = proto.get_int(pk, (11,))
        d["_play"] = {"seconds": proto.get_int(pk, (8,)), "no_limit": proto.first(pk, (6,)) is not None,
                      "ms": ms if ms and 0 < ms < 3_600_000 else None}
    caps: List[str] = []
    for path in enums.SNAP_CAPTION_PATHS:
        for f in proto.find_all(k, path):
            # the path says it is text; a short word can be a valid nested message by accident ("hi", "8888")
            if f.is_printable_text and f.text.strip() and f.text not in caps:
                caps.append(f.text)
    places = []
    for path in enums.SNAP_PLACE_PATHS:
        for f in proto.find_all(k, path):
            name = proto.get_text(f.children or [], (3,))
            if name and name not in [p["name"] for p in places]:
                ref = proto.get_bytes(f.children or [], (1,))
                places.append({"name": name, "place_ref": ref.hex() if ref else None})
    lens = []
    for path in enums.SNAP_LENS_PATHS:
        for f in proto.find_all(k, path):
            if f.wt == 0 and 10 ** 8 < f.value < 10 ** 17 and str(f.value) not in lens:
                lens.append(str(f.value))
    if caps:
        d["details"]["captions"] = caps
        d["details"]["caption_basis"] = enums.SNAP_CAPTION_BASIS[0]
        d["text"] = d.get("text") or "\n".join(caps)
    if places:
        d["details"]["place_stickers"] = places
    if lens:
        d["details"]["lens_ids"] = lens
    bits = ([f"“{caps[0]}”" + (f" (+{len(caps) - 1})" if len(caps) > 1 else "")] if caps else []) \
        + ([f"at {places[0]['name']}"] if places else [])
    return " ".join(bits) or None


def _dur(s):
    return {86400: "24 h", 604800: "7 days", 1209600: "14 days", 2678400: "31 days"}.get(s, f"{s}s")


def _conv_meta(blob: bytes) -> Dict:
    f = proto.decode(blob) or []
    parts = []
    for p in proto.find_all(f, (3,)):
        u = _uuid_from(proto.first(p.children, (1,))) if p.children else None
        if u:
            parts.append(u)
    ret = proto.first(f, (4, 1))
    retention = None
    if ret is not None and ret.children:
        retention = {"mode_field": proto.get_int(ret.children, (1,)),
                     "durations_s": [x.value for x in ret.children if x.wt == 0 and x.value >= 3600]}
    return {"participants": parts, "title": proto.get_text(f, (2,)),
            "creator_pb_7_1": proto.get_uuid(f, (7, 1)), "ts_pb_8": proto.get_int(f, (8,)),
            "retention": retention}


# ---------------------------------------------------------------------------
ORIGIN_RANK = {"live": 0, "wal-frame": 1, "freelist": 2, "main-file": 3, "freeblock": 4}


def parse(ctx) -> Dict:
    path = ctx.path("databases/arroyo.db")
    if not path:
        ctx.log("arroyo.db not present")
        return {}
    case = ctx.case
    stats = Counter()
    # a re-run of this stage on an existing case replaces what it wrote before
    for stmt in ("delete from message_media", "delete from messages", "delete from conversations",
                 "delete from recovered where db='databases/arroyo.db'"):
        case.db.execute(stmt)
    with open_copy(path) as con:
        rv = dict(con.execute("select key, value from required_values").fetchall()) \
            if _has(con, "required_values") else {}
        owner = rv.get("USERID") or ctx.owner_id
        if owner and not ctx.owner_id:
            ctx.owner_id = owner
        cols = [r[1] for r in con.execute("pragma table_info(conversation_message)")]

        # ---- conversations ----------------------------------------------------
        feed = {r["client_conversation_id"]: dict(r) for r in con.execute("select * from feed_entry")}
        conv_rows = {}
        for r in con.execute("select rowid, * from conversation"):
            r = dict(r)
            meta = _conv_meta(r["conversation_metadata"])
            fe = feed.get(r["client_conversation_id"], {})
            conv_rows[r["client_conversation_id"]] = (r, meta, fe)
        # ---- live messages -----------------------------------------------------
        msgs = []
        live_pk = set()
        for r in con.execute("select rowid, * from conversation_message"):
            r = dict(r)
            live_pk.add((r["client_conversation_id"], r["client_message_id"]))    # still live: never "deleted"
            mc = r["message_content"]
            if mc is not None and not isinstance(mc, (bytes, bytearray, memoryview)):
                stats["live_content_not_bytes"] += 1      # an int / text cell cannot be a message blob
                continue
            msgs.append(("live", None, "high", f"databases/arroyo.db:conversation_message:rowid={r['rowid']}", r, None))
        live_text = {(m[4]["client_conversation_id"], m[4]["client_message_id"]): m[4]["message_content"] for m in msgs}

        # ---- recovered messages / conversations / feed entries --------------------
        recovered_by_pk: Dict[tuple, list] = defaultdict(list)
        if ctx.options.get("recover", True):
            carver, carved = None, []
            try:
                carver = RecordCarver(path)
                carved = carver.carve(con, tables=["conversation_message", "conversation", "feed_entry",
                                                   "snap_download_status_info", "update_conversation_message",
                                                   "local_message_content", "story_post_status"])
            except Exception as e:               # crafted / damaged evidence must not cost the live rows
                carver, carved = None, []
                stats["carve_failed"] += 1
                ctx.log(f"messaging: carving arroyo.db failed ({type(e).__name__}: {e}); continuing with the live rows")
            for c in carved:
                vals = dict(zip(carver.tables[c.table].columns, c.values))
                if c.table == "conversation_message":
                    if not _valid_msg(vals):
                        stats["carved_invalid"] += 1
                        continue
                    pk = (vals["client_conversation_id"], vals["client_message_id"])
                    recovered_by_pk[pk].append((c, vals))
                else:
                    kept = sensitive.scrub(c.table, vals)       # key material is noted with its size, not copied into the case
                    case.db.execute("insert into recovered(db,tbl,status,origin,location,confidence,rowid_,preview,data) values(?,?,?,?,?,?,?,?,?)",
                                    ("databases/arroyo.db", c.table, c.status, c.origin, c.location,
                                     RecordCarver.confidence(c.origin), c.rowid, _preview(kept), jdump(kept)))
                    cid_ok = isinstance(vals.get("client_conversation_id"), str) and _UUID_RX.match(vals["client_conversation_id"])
                    if c.table == "conversation" and c.status == "deleted" and cid_ok and vals.get("client_conversation_id") not in conv_rows:
                        try:
                            meta = _conv_meta(vals["conversation_metadata"])
                        except Exception:
                            meta = {"participants": []}
                        conv_rows[vals["client_conversation_id"]] = (dict(vals, rowid=c.rowid, _recovered=c.location), meta, {})
        # choose representatives
        for pk, versions in recovered_by_pk.items():
            versions.sort(key=lambda cv: (ORIGIN_RANK.get(cv[0].origin, 9), cv[0].location))
            if pk not in live_pk:
                c, vals = versions[0]
                locs = [v[0].location for v in versions]
                msgs.append((c.origin, "deleted", RecordCarver.confidence(c.origin), "databases/arroyo.db:" + c.location,
                             vals, {"versions": len(versions), "all_locations": locs[:20]}))
                stats["recovered_deleted"] += 1
            else:
                # The row of one message is written several times: as SENDING with the phone's own time, as COMMITTED
                # with the server's number and time, again when it is saved or read.  Copies that say the same words are
                # the same message in different states: it is listed once, and every copy is named with its state.
                live_txt = proto.get_text(proto.decode(live_text[pk]) or [], (4, 4, 2, 1))
                by_words: Dict = {}
                for c, vals in versions:
                    dec_txt = proto.get_text(proto.decode(vals["message_content"]) or [], (4, 4, 2, 1))
                    if dec_txt != live_txt and (dec_txt or live_txt):
                        by_words.setdefault(dec_txt, []).append((c, vals))
                    else:
                        stats["superseded_metadata_only"] += 1
                for dec_txt, copies in by_words.items():
                    # the copy the server acknowledged stands for the message; among equals, the better origin
                    copies.sort(key=lambda cv: (cv[1].get("server_message_id") is None, cv[1].get("message_state_type") != "COMMITTED",
                                                ORIGIN_RANK.get(cv[0].origin, 9), cv[0].location))
                    c, vals = copies[0]
                    states, seen_state = [], set()
                    for c2, v2 in copies:
                        key = (v2.get("message_state_type"), v2.get("creation_timestamp"), v2.get("server_message_id"), v2.get("is_saved"))
                        if key not in seen_state:
                            seen_state.add(key)
                            states.append({"state": v2.get("message_state_type"), "created_ts": v2.get("creation_timestamp"),
                                           "server_message_id": v2.get("server_message_id"), "is_saved": v2.get("is_saved"),
                                           "location": "databases/arroyo.db:" + c2.location, "origin": c2.origin})
                    msgs.append((c.origin, "earlier-version", RecordCarver.confidence(c.origin), "databases/arroyo.db:" + c.location, vals,
                                 {"text_changed": True, "live_text": live_txt, "copies": len(copies), "states": states[:20]}))
                    stats["earlier_text_versions"] += 1
                    stats["earlier_version_copies"] += len(copies)

        # ---- write messages ------------------------------------------------------
        conv_stats = defaultdict(Counter)
        conv_ts = defaultdict(list)
        check = crosscheck.Messages(con)
        for origin, rstatus, conf, source, r, extra in msgs:
            dec = decode_message(r["message_content"], owner)
            if origin == "live":
                check.add(r, dec, owner, source)
            ct = r.get("content_type")
            if ct is None:
                ct = dec["ct_proto"]
            code, label, basis, why = enums.content_type_label(ct)
            details = dict(dec["details"])
            details["content_type_basis"] = basis
            details["content_type_note"] = why
            if extra:
                details["recovery"] = extra
            other = {k: v for k, v in dec["lists"].items() if k not in ("seen_by", "saved_by", "released_by")}
            cur = case.db.execute(
                """insert into messages(conv_id,client_message_id,server_message_id,sender_id,created_ts,read_ts,
                content_type,type_code,kind,text,summary,is_saved,saved_by,seen_by,released_by,other_lists,reactions,
                quoted_server_id,quoted_status,bundle_id,bundle_index,bundle_size,state,release_policy,encryption,
                media_count,origin,recovery_status,confidence,location,details,raw,source,captured_ts)
                values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (r["client_conversation_id"], r["client_message_id"], r.get("server_message_id"),
                 _sender(r, dec, origin), r.get("creation_timestamp") or dec["created_pb"],
                 r.get("read_timestamp") or dec["read_pb"] or None, ct, code, dec["kind"], dec["text"], dec["summary"],
                 r.get("is_saved"), jdump(dec["lists"].get("saved_by")), jdump(dec["lists"].get("seen_by")),
                 jdump(dec["lists"].get("released_by")), jdump(other) if other else None,
                 jdump(dec["reactions"]) if dec["reactions"] else None,
                 r.get("quoted_server_message_id") or dec["quoted_pb"], r.get("quoted_message_status"),
                 r.get("bundle_id"), dec.get("bundle_index"), dec.get("bundle_size"),
                 r.get("message_state_type"), enums.enum_name(enums.MESSAGE_RELEASE_POLICY, r.get("content_read_release_policy"))
                 if r.get("content_read_release_policy") is not None else None,
                 dec.get("encryption"), len(dec["media"]), origin, rstatus or "live", conf,
                 None, jdump(details), r["message_content"], source, dec.get("captured_ts")))
            mid = cur.lastrowid
            for m in dec["media"]:
                case.db.execute("""insert into message_media(message_id,idx,media_id,url,key_b64,iv_b64,width,height,media_type)
                                   values(?,?,?,?,?,?,?,?,?)""",
                                (mid, m["idx"], m["media_id"], m["url"], m["key_b64"], m["iv_b64"], m["width"], m["height"],
                                 m.get("media_type")))
            cs = conv_stats[r["client_conversation_id"]]
            if rstatus in (None, "live"):
                cs["live"] += 1
                if r.get("is_saved"):
                    cs["saved"] += 1
            elif rstatus == "deleted":
                cs["recovered"] += 1
            cs["media"] += len(dec["media"])
            ts = r.get("creation_timestamp")
            if ts:
                conv_ts[r["client_conversation_id"]].append(ts)
            stats["messages_" + (rstatus or "live")] += 1
            stats["kind_" + dec["kind"]] += 1

        case.set_meta(crosscheck.KEY + check.id, check.result())
        ctx.log(check.sentence())

        # ---- write conversations -----------------------------------------------
        for cid, (r, meta, fe) in conv_rows.items():
            parts = meta.get("participants") or []
            if not parts and fe.get("participants"):
                b = fe["participants"]
                if isinstance(b, (bytes, bytearray)):
                    parts = [str(uuid.UUID(bytes=bytes(b[i:i + 16]))) for i in range(0, len(b) - 15, 16)]
            kind = enums.CONVERSATION_TYPE.get(fe.get("conversation_type"), None) if fe else None
            if not kind:
                kind = "Group" if meta.get("title") or len(parts) > 2 else "One-on-one"
            ts_list = conv_ts.get(cid, [])
            cs = conv_stats.get(cid, Counter())
            extra = {"feed": {k: v for k, v in (fe or {}).items() if v not in (None, 0, b"", "") and not isinstance(v, (bytes, bytearray))},
                     "metadata": {k: v for k, v in meta.items() if k not in ("participants",)},
                     "recovered_conversation": r.get("_recovered")}
            case.db.execute("""insert or replace into conversations(conv_id,title,kind,participants,created_ts,feed_ts,
                first_msg_ts,last_msg_ts,message_count,recovered_count,media_count,saved_count,streak_count,streak_exp,
                last_expired_streak,retention,pinned_ts,tombstoned_ts,extra,source) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cid, meta.get("title") or fe.get("conversation_title"), kind, jdump(parts), r.get("creation_timestamp"),
                 fe.get("display_timestamp") or fe.get("last_updated_timestamp"), min(ts_list) if ts_list else None,
                 max(ts_list) if ts_list else None, cs["live"], cs["recovered"], cs["media"], cs["saved"],
                 fe.get("streak_count"), fe.get("streak_expiration_timestamp_ms"), fe.get("latest_expired_streak_count"),
                 jdump(meta.get("retention")), fe.get("pinned_timestamp_ms"), r.get("tombstoned_at_timestamp"),
                 jdump(extra), "databases/arroyo.db:conversation:rowid=%s" % r.get("rowid")))

        # snap download status (when the device fetched snaps)
        if _has(con, "snap_download_status_info"):
            rows = [dict(x) for x in con.execute("select * from snap_download_status_info")]
            for x in rows:
                x["download_status_name"] = enums.SNAP_DOWNLOAD_STATUS.get(x.get("download_status"))
            case.add_artifact("snap_download_status", "Snap download status", "Messaging", rows,
                              "Per-snap download outcome recorded by the messaging core (SnapDownloadStatus enum from APK).",
                              "databases/arroyo.db:snap_download_status_info", "APK")
        kv = [dict(x) for x in con.execute("select * from key_values")] if _has(con, "key_values") else []
        for x in kv:
            if isinstance(x.get("value"), (bytes, bytearray)):
                x["value"] = "protobuf/hex:" + bytes(x["value"]).hex()[:200]
        case.add_artifact("arroyo_key_values", "Messaging key/values", "Messaging", kv,
                          "Internal key/value store of the messaging core (e.g. LAST_LOGIN_TIMESTAMP_KEY in ms).",
                          "databases/arroyo.db:key_values", "DATA")
    case.commit()
    ctx.log(f"messaging: {dict(stats)}")
    return dict(stats)


def _has(con, table) -> bool:
    return bool(con.execute("select 1 from sqlite_master where type='table' and name=?", (table,)).fetchone())


_UUID_RX = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _sender(row: Dict, dec: Dict, origin: str) -> Optional[str]:
    """Sender of a message.  A live row's column is authoritative.  In a carved row the sender
    column sits late in the record and can be overwritten, while the same id inside the message
    blob (field 2.1) is covered by the blob's own structure, so the blob wins when they differ
    or when the column is not a UUID."""
    col, pb = row.get("sender_id"), dec.get("sender_pb")
    col_ok = isinstance(col, str) and bool(_UUID_RX.match(col))
    if origin == "live":
        return col if col_ok else (pb or (col if isinstance(col, str) else None))
    if pb and (not col_ok or col != pb):
        dec["details"]["sender_note"] = "sender taken from the message blob; the carved sender column was damaged or differed"
        return pb
    return col if col_ok else None


def _valid_msg(v) -> bool:
    try:
        return (isinstance(v.get("client_conversation_id"), str) and _UUID_RX.match(v["client_conversation_id"])
                and isinstance(v.get("client_message_id"), int) and isinstance(v.get("creation_timestamp"), int)
                and 1.2e12 < v["creation_timestamp"] < 2.2e12 and isinstance(v.get("message_content"), (bytes, bytearray))
                and proto.decode(v["message_content"]) is not None)
    except Exception:
        return False


def _preview(vals: Dict) -> str:
    parts = []
    for k, v in vals.items():
        if isinstance(v, (bytes, bytearray)):
            f = proto.decode(v)
            t = proto.get_text(f, (4, 4, 2, 1)) if f else None
            if t:
                parts.append(f"{k}: “{t[:60]}”")
            continue
        if v not in (None, "", 0):
            parts.append(f"{k}={str(v)[:40]}")
        if len(parts) > 6:
            break
    return "; ".join(parts)
