"""Read the messages of a case again without any SnapInsight code, and compare.

    pip install protobuf
    python tools/verify_decoding.py <case.snapinsight.db> <evidence folder>

SQLite reads every row of conversation_message from a private copy of the evidence's databases/arroyo.db, and Google's own
protobuf library takes each encoded message apart.  What comes out is compared with what the case shows for that message.
Prints, per value, how many messages were compared and how many differ, names those that do, and exits 1 if there is any.
"""
import base64
import collections
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import uuid

import google.protobuf
from google.protobuf import empty_pb2, message, unknown_fields


VALUES = ("sender", "sent", "text", "captions", "seen by", "saved by", "released by", "replayed by", "reactions", "media IDs", "media keys")
TEXT = ((4, 4, 2, 1), (4, 4, 7, 11, 1))                  # a chat, a reply to a story
CAPTIONS = tuple((4, 4, 11) + p for p in ((5, 1, 2, 1), (5, 1, 4, 3, 2, 1), (13, 4, 1, 2, 12, 32, 3, 2, 1), (13, 4, 1, 3, 32, 3, 2, 1)))


def fields(data):
    """The fields of one encoded message, as Google's parser sees them without knowing any names."""
    m = empty_pb2.Empty()
    try:
        m.ParseFromString(data)
    except message.DecodeError:
        return []
    return list(unknown_fields.UnknownFieldSet(m))


def at(data, *path):
    """Every value at a path of field numbers."""
    for f in fields(data):
        if f.field_number == path[0]:
            if len(path) == 1:
                yield f.data
            elif f.wire_type == 2:
                yield from at(f.data, *path[1:])


def leaves(data):
    """(field number, bytes) of everything nested below."""
    for f in fields(data):
        if f.wire_type == 2:
            yield f.field_number, f.data
            yield from leaves(f.data)


def user(b):
    return str(uuid.UUID(bytes=b)) if isinstance(b, bytes) and len(b) == 16 else None


def users(data, *path):
    return sorted({u for u in map(user, at(data, *path)) if u})


def text(values):
    return next((v.decode("utf-8", "replace") for v in values if isinstance(v, bytes)), None)


def from_evidence(row):
    b = row["message_content"]
    numbers = lambda *p: next((v for v in at(b, *p) if isinstance(v, int)), None)
    return {
        "sender": next(iter(users(b, 2, 1)), None),
        "sent": numbers(6, 1),
        "text": next((t for t in (text(at(b, *p)) for p in TEXT) if t), None),
        "captions": list(dict.fromkeys(v.decode("utf-8", "replace") for p in CAPTIONS for v in at(b, *p) if isinstance(v, bytes) and v.strip())),
        "seen by": users(b, 6, 4, 1), "released by": users(b, 6, 5, 1), "saved by": users(b, 6, 6, 1), "replayed by": users(b, 6, 18, 1, 1),
        "reactions": sorted((next(iter(users(r, 1, 1)), None) or "", next((v for v in at(r, 2, 1) if isinstance(v, int)), None) or 0,
                             text(at(r, 2, 2)) or "") for r in at(b, 6, 14) if isinstance(r, bytes)),
        "media IDs": {v for media in at(b, 4, 5) if isinstance(media, bytes) for _, v in leaves(media)},
        "media keys": {(k, iv) for n, v in leaves(b) if n == 19 for k in at(v, 1) for iv in at(v, 2)},
    }


def from_case(m, media):
    many = lambda s: sorted(set(json.loads(s))) if s else []
    return {
        "sender": m["sender_id"], "sent": m["created_ts"],
        "text": m["text"] if m["text"] and m["kind"] != "snap" else None,
        "captions": json.loads(m["details"] or "{}").get("captions", []) if (m["text"] or "") else [],
        "seen by": many(m["seen_by"]), "released by": many(m["released_by"]), "saved by": many(m["saved_by"]),
        "replayed by": sorted(set((json.loads(m["other_lists"]) if m["other_lists"] else {}).get("replayed_by", []))),
        "reactions": sorted((r.get("user") or "", r.get("intention") or 0, r.get("emoji") or "") for r in json.loads(m["reactions"] or "[]")),
        "media IDs": {x["media_id"].encode() for x in media if x["media_id"]},
        "media keys": {(base64.b64decode(x["key_b64"]), base64.b64decode(x["iv_b64"])) for x in media if x["key_b64"] and x["iv_b64"]},
    }


def main(case_path, evidence):
    source = os.path.join(evidence, "databases", "arroyo.db")
    tmp = tempfile.mkdtemp(prefix="verify_decoding_")
    try:
        for ext in ("", "-wal"):
            if os.path.exists(source + ext):
                shutil.copyfile(source + ext, os.path.join(tmp, "arroyo.db" + ext))
        db = sqlite3.connect(os.path.join(tmp, "arroyo.db"))
        db.row_factory = sqlite3.Row
        rows = {(r["client_conversation_id"], r["client_message_id"]): dict(r) for r in db.execute("select * from conversation_message")}
        db.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    case = sqlite3.connect(f"file:{case_path}?mode=ro", uri=True)
    case.row_factory = sqlite3.Row
    shown = {(m["conv_id"], m["client_message_id"]): m for m in case.execute("select * from messages where recovery_status='live'")}
    media = collections.defaultdict(list)
    for x in case.execute("select message_id, media_id, key_b64, iv_b64 from message_media"):
        media[x["message_id"]].append(x)

    print(f"{len(rows):,} live messages, read with SQLite {sqlite3.sqlite_version} and protobuf {google.protobuf.__version__}\n")
    compared, wrong = collections.Counter(), collections.defaultdict(list)
    for key in rows.keys() & shown.keys():
        theirs, ours = from_evidence(rows[key]), from_case(shown[key], media[shown[key]["id"]])
        for what in VALUES:
            value = ours[what]
            if value or (theirs[what] and what not in ("media IDs", "media keys")):
                compared[what] += 1
                # the case lists the media it could name; each must stand in the message
                same = value <= theirs[what] if isinstance(value, set) else value == theirs[what]
                if not same:
                    wrong[what].append(key)
    case.close()
    for what in VALUES:
        print(f"  {what:<12} {compared[what]:>9,} compared  {len(wrong[what]):>6,} differ")
    missing, invented = rows.keys() - shown.keys(), shown.keys() - rows.keys()
    print(f"\n  {len(missing):,} in the evidence but not in the case, {len(invented):,} in the case but not in the evidence")
    named = [(what, k) for what, keys in wrong.items() for k in keys] + [("missing", k) for k in missing] + [("not in the evidence", k) for k in invented]
    for what, (conversation, number) in named[:20]:
        print(f"  {what}: {conversation} message {number}")
    return 1 if named else 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
