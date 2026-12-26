#!/usr/bin/env python3
"""Build a fictional Snapchat-for-Android extraction for screenshots and demonstrations.

Everything here is invented: the people, their usernames and IDs, the chats and the pictures. It uses the
same database layouts and message encodings the tool reads on a real phone, so the real ingest decodes it
and every page of SnapInsight has something to show.

    python tools/demo_case.py <out_dir> [--assets DIR]

The extraction is written to <out_dir>/data/data/com.snapchat.android (returned by build_demo_tree).
Standard library only.
"""
from __future__ import annotations

import argparse
import base64
import datetime as _dt
import hashlib
import json
import os
import subprocess
import random
import shutil
import sqlite3
import uuid
from typing import Dict, List, Optional, Tuple

NS = uuid.UUID("5a1f0000-0000-4000-8000-00000000demo".replace("demo", "0de0"))


def _id(name: str) -> str:
    return str(uuid.uuid5(NS, name))


# The cast (fictional).  birthday = "MM-DD".
CAST: List[Dict] = [
    {"key": "kabir", "display_name": "Kabir Malhotra", "username": "kabir.designs", "birthday": "03-14", "role": "owner"},
    {"key": "farhan", "display_name": "Farhan Qureshi", "username": "farhan_q24", "birthday": "07-22", "role": "received the designs"},
    {"key": "tara", "display_name": "Tara Fernandes", "username": "tara.fern", "birthday": "11-02", "role": "colleague"},
    {"key": "advait", "display_name": "Advait Verma", "username": "advait.v", "birthday": "01-09", "role": "friend"},
    {"key": "myra", "display_name": "Myra Rao", "username": "myra.rao", "birthday": "05-30", "role": "friend"},
    {"key": "neel", "display_name": "Neel Banerjee", "username": "neel.b", "birthday": "09-17", "role": "friend"},
    {"key": "diya", "display_name": "Diya Kulkarni", "username": "diya.k", "birthday": "12-05", "role": "group member"},
    {"key": "leela", "display_name": "Leela Pillai", "username": "leela.pillai", "birthday": "04-26", "role": "sister"},
]
for _p in CAST:
    _p["id"] = _id(_p["username"])
OLD_FARHAN = {"key": "farhan_old", "display_name": "Farhan Qureshi", "username": "farhanq", "birthday": "07-22",
              "role": "Farhan's earlier account, deleted after the leak"}
OLD_FARHAN["id"] = _id(OLD_FARHAN["username"])
P = {p["key"]: p for p in CAST + [OLD_FARHAN]}
ADDED = {"farhan": "2026-11-12", "farhan_old": "2024-06-01"}      # when each account became a friend
# Every friends table also holds the app's own two accounts (a friend link nobody made: no added time) and the
# accounts the app merely suggested (link type 5).  (user id, username, display name, friend link type)
SERVICE = [("84ee8839-3911-492d-8b94-72dd80f3713a", "teamsnapchat", "Team Snapchat", 0),
           ("b42f1f70-5a8b-4c53-8c25-34e7ec9e6781", "myai", "My AI", 0)]
SUGGESTED = [(_id("suggested:" + u), u, d, 5) for u, d in (
    ("ishaan.verma", "Ishaan Verma"), ("meher.k", "Meher Kapoor"), ("rohan_dsz", "Rohan D'Souza"), ("ananya.rao", "Ananya Rao"),
    ("zoya.m", "Zoya Mirza"), ("kunal.b", "Kunal Bose"), ("aditi_n", "Aditi Nair"), ("sahil.g", "Sahil Gill"))]
PLUS = {"leela"}                                                  # Snapchat+ subscribers
STREAK = {"leela": 41, "tara": 12, "advait": 7}
GROUP_TITLE = "Studio 7"
GROUP_MEMBERS = ["kabir", "tara", "diya", "myra", "neel"]


def media_id(name: str) -> str:
    """A 21-character media id in Snapchat's alphabet, stable for a name."""
    return base64.urlsafe_b64encode(hashlib.sha256(("media:" + name).encode()).digest()).decode()[:21]


def new_media(name: str, kind: str = "image", on_device: bool = True) -> Dict:
    h = hashlib.sha256(("key:" + name).encode()).digest()
    return {"name": name, "kind": kind, "media_id": media_id(name), "key": h, "iv": hashlib.md5(h).digest(),
            "w": 1080, "h": 1920, "on_device": on_device}


BROADCAST = new_media("launch-teaser")              # one snap sent to six chats at once
BROADCAST_MEDIA_ID = BROADCAST["media_id"]
REEL = [new_media(f"launch-reel-part{i}", "video") for i in range(3)]   # one recording in three parts
REEL_BUNDLE = "bndl-" + media_id("launch-reel")[:12]


# ---------------------------------------------------------------- protobuf writing (the tool's own format)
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


def _ub(uid: str) -> bytes:
    return uuid.UUID(uid).bytes


def ms(day: str, hhmm: str) -> int:
    """'2026-11-03', '14:05' (IST) -> UTC epoch ms."""
    t = _dt.datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M").replace(tzinfo=_dt.timezone(_dt.timedelta(hours=5, minutes=30)))
    return int(t.timestamp() * 1000)


class Msg:
    """One message: what the tool reads from message_content and the conversation_message columns."""

    def __init__(self, sender: str, created: int, kind: str = "text", text: str = "", read_after_s: Optional[int] = 60,
                 seen: Tuple[str, ...] = (), saved: Tuple[str, ...] = (), replayed: Tuple[str, ...] = (),
                 reactions: Tuple[Tuple[str, str, int], ...] = (), quote: Optional[int] = None, deleted: bool = False,
                 extra_payload: bytes = b"", media: Optional[Dict] = None, content_type: Optional[int] = None,
                 bundle: Optional[Tuple[str, int, int]] = None):
        self.sender, self.created, self.kind, self.text = sender, created, kind, text
        self.read_after_s, self.seen, self.saved, self.replayed = read_after_s, seen, saved, replayed
        self.reactions, self.quote, self.deleted = reactions, quote, deleted
        self.extra_payload, self.media, self.content_type = extra_payload, media, content_type
        self.bundle = bundle             # (bundle id, part index, number of parts) for a recording sent in parts


CT = {"snap": 0, "text": 1, "media": 2, "story_reply": 2, "share": 3, "sticker": 5, "status": 6}
MEDIA_TYPE = {"image": 2, "video": 3, "audio": 5}     # field 8 of a media reference (the app's MediaReferenceType)


def _payload(m: Msg) -> bytes:
    if m.kind == "text":
        return fl(2, fl(1, m.text.encode()))
    if m.kind == "snap":
        md = m.media or {}
        inner = fl(1, fl(1, fl(19, fl(1, md.get("key", b"\x01" * 32)) + fl(2, md.get("iv", b"\x02" * 16)))
                           + fl(5, fv(1, md.get("w", 1080)) + fv(2, md.get("h", 1920)))))
        if md.get("captured"):                # the capture time Memories also records, to the millisecond
            inner += fl(17, fv(6, md["captured"]))
        # How the snap plays (playback record): the playing time in seconds (field 8) or, instead of it, the empty
        # record that marks no time limit (field 6).  Field 5 is 1 on a video with sound.
        pick = int(hashlib.sha256(("play:" + str(md.get("name") or m.created)).encode()).hexdigest(), 16)
        if md.get("kind") == "video":
            ms = 3000 + pick % 6000
            inner += fl(5, fl(1, fl(1, fv(15, ms))) + fl(2, fv(5, 1) + (fl(6, b"") if pick % 2 else fv(8, round(ms / 1000)) + fv(11, ms))))
        else:
            secs = (3, 10, None, 5, 1, None)[pick % 6]
            inner += fl(5, fl(2, fv(5, 0) + (fv(8, secs) if secs else fl(6, b""))))
        return fl(11, inner)
    return m.extra_payload


def encode(m: Msg, conv_id: str, server_id: int, read_ts: int) -> bytes:
    pay = _payload(m)
    refs = b""
    if m.media and m.media.get("media_id"):
        mid = m.media["media_id"]
        mt = MEDIA_TYPE.get(m.media.get("kind"))
        refs = fl(5, fl(1, fl(2, f"https://cf-st.sc-cdn.net/o/{mid}?bo=demo".encode()) + fl(3, fl(2, fl(2, mid.encode())))
                        + (fv(8, mt) if mt is not None else b"")))
    body = fl(4, fv(2, m.content_type if m.content_type is not None else CT.get(m.kind, 1)) + fl(4, pay) + refs)
    meta = fv(1, m.created) + (fv(2, read_ts) if read_ts else b"")
    meta += b"".join(fl(4, fl(1, _ub(P[u]["id"]))) for u in m.seen)
    meta += b"".join(fl(6, fl(1, _ub(P[u]["id"]))) for u in m.saved)
    if m.quote:
        meta += fl(12, fv(1, m.quote))
    for i, (who, emoji, intention) in enumerate(m.reactions):
        content = fl(2, emoji.encode()) if emoji else fv(1, intention)
        meta += fl(14, fl(1, fl(1, _ub(P[who]["id"]))) + fl(2, content) + fv(3, 9000 + server_id * 10 + i))
    meta += b"".join(fl(18, fl(1, fl(1, _ub(P[u]["id"]))) + fv(2, 1)) for u in m.replayed)
    if m.bundle:
        meta += fl(19, fl(1, m.bundle[0].encode()) + fv(2, m.bundle[1]) + fv(3, m.bundle[2]))
    return fv(1, server_id) + fl(2, fl(1, _ub(P[m.sender]["id"]))) + fl(3, fl(1, fl(1, fl(1, _ub(conv_id))))) + body + fl(6, meta)


# ---------------------------------------------------------------- the story (fictional)
def _chats(rng: random.Random) -> Dict[str, Dict]:
    """Conversations: key -> {members, title, messages}."""
    convs: Dict[str, Dict] = {}
    D = lambda d: f"2026-{d}"

    def add(key, members, msgs, title=None):
        convs[key] = {"members": members, "title": title, "msgs": msgs, "id": _id("conv:" + key)}

    # Kabir and Farhan: the thread at the centre of the case; the last part was deleted.
    add("farhan", ["kabir", "farhan"], [
        Msg("farhan", ms(D("11-20"), "21:04"), text="Bro are the new renders final?", seen=("kabir",)),
        Msg("kabir", ms(D("11-20"), "21:09"), text="Almost. Launch is on the 12th", seen=("farhan",)),
        Msg("farhan", ms(D("11-20"), "21:10"), text="Can you send me a preview? Just for me", seen=("kabir",)),
        Msg("kabir", ms(D("11-20"), "21:31"), "snap", seen=("farhan",), saved=("farhan",), replayed=("farhan",)),
        Msg("farhan", ms(D("11-20"), "21:33"), text="These are insane", seen=("kabir",), quote=4),
        Msg("farhan", ms(D("11-20"), "21:34"), "media", seen=("kabir",), content_type=2, extra_payload=fl(3, fl(3, b"")),
            media=new_media("voice-farhan", "audio", on_device=False)),
        Msg("kabir", ms(D("11-20"), "21:35"), text="Don't screenshot. Seriously", seen=("farhan",)),
        Msg("kabir", ms(D("11-21"), "09:12"), text="Did you share them with anyone?", seen=("farhan",), deleted=True),
        Msg("farhan", ms(D("11-21"), "09:40"), text="Only with one buyer. He wants the full set", seen=("kabir",), deleted=True),
        Msg("kabir", ms(D("11-21"), "09:41"), text="Delete this chat. Now", seen=("farhan",), deleted=True),
        Msg("farhan", ms(D("11-21"), "09:44"), text="Done. Nothing on my side", seen=("kabir",), deleted=True),
        Msg("kabir", ms(D("11-21"), "09:46"), "snap", seen=("farhan",), deleted=True),
        Msg("farhan", ms(D("11-21"), "10:02"), text="Call me later", seen=("kabir",)),
    ])
    # Kabir and Tara: everyday work chat with replies, links, reactions and a story reply.
    tara = [
        Msg("tara", ms(D("10-03"), "10:15"), text="Morning! Review at 11?", seen=("kabir",)),
        Msg("kabir", ms(D("10-03"), "10:16"), text="Yes, joining", seen=("tara",), reactions=(("tara", "👍", 0),)),
        Msg("tara", ms(D("10-08"), "18:20"), text="Moodboard for the packaging: https://example.org/moodboard", seen=("kabir",), saved=("kabir", "tara")),
        Msg("kabir", ms(D("10-08"), "18:40"), text="Love the second palette", seen=("tara",), quote=3, reactions=(("tara", "❤️", 0),)),
        Msg("tara", ms(D("10-15"), "08:02"), "snap", seen=("kabir",)),
        Msg("kabir", ms(D("10-15"), "08:30"), text="Coffee run?", seen=("tara",)),
        Msg("tara", ms(D("10-15"), "08:31"), text="Always", seen=("kabir",), reactions=(("kabir", "", 4),)),
        Msg("kabir", ms(D("11-02"), "00:01"), text="Happy birthday Tara!! 🎉", seen=("tara",), reactions=(("tara", "🥹", 0),)),
        Msg("tara", ms(D("11-02"), "07:45"), text="Thank you!! Cake at office", seen=("kabir",)),
        Msg("kabir", ms(D("11-18"), "13:05"), "story_reply", seen=("tara",),
            extra_payload=fl(7, fl(11, fl(1, "That view though 😍".encode()))
                             + fl(19, fl(1, fv(1, 26) + fl(2, P["tara"]["id"].encode()) + fv(3, 0)) + fl(2, b"q7DemoStorySnapTara01")))),
        Msg("tara", ms(D("11-25"), "17:50"), text="Who leaked the launch slides??", seen=("kabir",)),
        Msg("kabir", ms(D("11-25"), "18:30"), text="No idea. Checking", seen=("tara",)),
    ]
    add("tara", ["kabir", "tara"], tara)
    add("advait", ["kabir", "advait"], [
        Msg("advait", ms(D("10-11"), "19:00"), text="Match tonight?", seen=("kabir",)),
        Msg("kabir", ms(D("10-11"), "19:02"), text="Booked the turf for 8", seen=("advait",)),
        Msg("advait", ms(D("10-11"), "22:40"), "snap", seen=("kabir",), replayed=("kabir",)),
        Msg("kabir", ms(D("10-12"), "09:00"), "snap", seen=("advait",)),
        Msg("advait", ms(D("11-09"), "20:11"), text="Goa trip in Jan?", seen=("kabir",)),
        Msg("kabir", ms(D("11-09"), "20:30"), text="In. Send dates", seen=("advait",)),
    ])
    add("myra", ["kabir", "myra"], [
        Msg("myra", ms(D("10-20"), "12:00"), text="Lunch at the new place?", seen=("kabir",)),
        Msg("kabir", ms(D("10-20"), "12:05"), text="1 pm works", seen=("myra",)),
        Msg("myra", ms(D("11-28"), "16:30"), "share", seen=("kabir",), content_type=3,
            extra_payload=fl(5, fl(7, fl(1, fl(1, _ub(P["farhan"]["id"])))))),
        Msg("myra", ms(D("11-28"), "16:31"), text="Is this Farhan's new account?", seen=("kabir",), quote=3),
        Msg("kabir", ms(D("11-28"), "16:45"), text="Looks like it", seen=("myra",)),
    ])
    add("neel", ["kabir", "neel"], [
        Msg("neel", ms(D("10-05"), "21:00"), text="Bike ride Sunday?", seen=("kabir",)),
        Msg("kabir", ms(D("10-05"), "21:10"), text="6 am, Nandi Hills", seen=("neel",), saved=("neel",)),
        Msg("neel", ms(D("10-06"), "06:40"), "snap", seen=("kabir",), saved=("kabir",), replayed=("kabir",)),
        Msg("kabir", ms(D("11-30"), "11:15"), text="Free to talk?", seen=("neel",)),
    ])
    add("diya", ["kabir", "diya"], [
        Msg("diya", ms(D("10-22"), "15:00"), text="Can you send the font files?", seen=("kabir",)),
        Msg("kabir", ms(D("10-22"), "15:20"), text="Sent on mail", seen=("diya",)),
        Msg("diya", ms(D("10-22"), "15:21"), text="Thanks! Docs here: https://example.com/fonts", seen=("kabir",), saved=("kabir",)),
    ])
    add("leela", ["kabir", "leela"], [
        Msg("leela", ms(D("12-01"), "20:00"), text="Amma is asking when you're coming home", seen=("kabir",)),
        Msg("kabir", ms(D("12-01"), "20:30"), text="Next weekend", seen=("leela",)),
        Msg("leela", ms(D("12-02"), "08:00"), "snap", seen=("kabir",), saved=("kabir",)),
        Msg("kabir", ms(D("12-02"), "08:05"), "snap", seen=("leela",)),
        # the streak lapsed at 39 days and was restored (Leela has Snapchat+): the chat keeps only the "ended" line
        Msg("leela", ms(D("12-05"), "06:10"), "status", extra_payload=fl(8, fl(21, fv(1, 2) + fv(2, 39)))),
    ])
    convs["leela"]["msgs"].insert(0, Msg("leela", ms(D("10-26"), "21:00"), "status", extra_payload=fl(8, fl(21, fv(1, 1)))))
    group = [
        Msg("tara", ms(D("10-02"), "09:30"), text="Welcome to Studio 7 everyone", seen=("kabir", "diya", "myra", "neel")),
        Msg("kabir", ms(D("10-02"), "09:42"), "snap", seen=("tara", "diya", "myra", "neel"),
            media=dict(new_media("memory-studio-snap", "image"), captured=ms(D("10-02"), "09:40"))),   # also kept in Memories
        Msg("neel", ms(D("10-02"), "09:32"), text="Finally a group without spam", seen=("kabir", "tara", "diya", "myra"),
            reactions=(("tara", "😂", 0), ("diya", "😂", 0), ("kabir", "", 1))),
        Msg("kabir", ms(D("12-10"), "18:00"), text="Launch went live! Thank you all", seen=("tara", "diya", "myra", "neel"),
            reactions=(("tara", "🎉", 0), ("diya", "❤️", 0), ("myra", "🔥", 0), ("neel", "", 4))),
    ]
    add("group", GROUP_MEMBERS, group, title=GROUP_TITLE)
    # Farhan's earlier account: the chat was wiped when the account was deleted; it survives only in free space
    add("farhan_old", ["kabir", "farhan_old"], [
        Msg("farhan_old", ms(D("10-14"), "22:10"), text="New number, same me. Add this one later", seen=("kabir",), deleted=True),
        Msg("kabir", ms(D("10-14"), "22:15"), text="Why? What happened", seen=("farhan_old",), deleted=True),
        Msg("farhan_old", ms(D("10-25"), "23:40"), text="Tell you in person", seen=("kabir",), deleted=True),
    ])

    # Volume: everyday back-and-forth so the case looks lived in (deterministic).
    lines = ["On my way", "Haha", "See you there", "Done", "Sending now", "Nice!", "What time?", "Tomorrow?", "Sure",
             "Call you in 5", "Reached", "Sounds good", "Wait for me", "Ok 👍", "Perfect", "Where are you?"]
    days = [f"10-{d:02d}" for d in range(1, 31)] + [f"11-{d:02d}" for d in range(1, 31)] + [f"12-{d:02d}" for d in range(1, 11)]
    for key in ("tara", "advait", "myra", "neel", "diya", "leela"):
        other = key
        for i in range(12):
            day = rng.choice(days)
            hh = rng.randint(8, 22)
            who = rng.choice(["kabir", other])
            seen_by = (other,) if who == "kabir" else ("kabir",)
            kind = "snap" if rng.random() < 0.35 else "text"
            convs[key]["msgs"].append(Msg(who, ms(D(day), f"{hh:02d}:{rng.randint(0, 59):02d}"), kind,
                                          text=rng.choice(lines) if kind == "text" else "",
                                          seen=seen_by if rng.random() < 0.85 else (),
                                          read_after_s=rng.choice([30, 120, 900, 3600, 7200])))
    # one launch teaser sent by Kabir to six chats at once
    for key in ("farhan", "tara", "advait", "myra", "neel", "leela"):
        convs[key]["msgs"].append(Msg("kabir", ms(D("12-10"), "18:05"), "snap", seen=(key,), media=BROADCAST,
                                      read_after_s=rng.choice([60, 300, 1200])))
    # a 30-second recording sent in three parts: all three reach Neel, part 2 never reached Advait's chat on this phone
    for key, parts in (("neel", (0, 1, 2)), ("advait", (0, 2))):
        for i in parts:
            convs[key]["msgs"].append(Msg("kabir", ms(D("12-09"), "19:30") + i * 10_000, "snap", seen=(key,),
                                          media=REEL[i], bundle=(REEL_BUNDLE, i, 3)))
    # every other snap gets its own media; a few are no longer on the phone (for the server download)
    n = 0
    for key, c in convs.items():
        for i, m in enumerate(c["msgs"]):
            if m.kind == "snap" and m.media is None:
                n += 1
                m.media = new_media(f"{key}-{i}", "video" if n % 5 == 0 else "image", on_device=(n % 4 != 0))
    return convs


# ---------------------------------------------------------------- databases
ARROYO_SCHEMA = """
  create table required_values(key text primary key, value text not null);
  create table key_values(key text primary key, value text);
  create table conversation(client_conversation_id text primary key not null, conversation_metadata blob not null,
    send_state_type text not null, creation_timestamp integer, conversation_version integer not null default 0,
    sync_watermark integer not null default 0, tombstoned_at_timestamp integer, source_page integer not null default 0);
  create table feed_entry(client_conversation_id text primary key not null, conversation_title text,
    conversation_type integer not null, display_timestamp integer, streak_count integer, latest_expired_streak_count integer,
    pinned_timestamp_ms integer);
  create table conversation_message(client_conversation_id text not null, client_message_id integer not null,
    server_message_id integer, message_content blob not null, message_state_type text not null,
    creation_timestamp integer not null,
    read_timestamp integer not null, -- timestamp when the message is first marked read by any participants
    is_saved integer not null, -- bool. set to true iff message_content.metadata().saved_by_size() > 0
    content_type integer not null, -- type of the content as defined in message.content.contents().content_type()
    sender_id text, -- message.content.sender_id()
    quoted_server_message_id integer, -- nullable if message is not a reply to another message
    bundle_id text, -- nullable. If the message is part of a message bundle
    content_read_release_policy integer not null default 0,
    is_viewed_by_user integer not null default 0, -- bool. set to true iff message.content.metadata().read_by() contains current user
    released_by_count integer not null default 0, -- size of message.content.metadata().released_by_size() list
    is_released_by_user integer not null default 0, -- bool. true iff message is released by user
    remote_media_count integer not null default 0, -- size of the media reference list
    primary key(client_conversation_id, client_message_id));
  create table snap_download_status_info(client_conversation_id text, client_message_id integer,
    server_message_id integer, download_status integer, primary key(client_conversation_id, server_message_id));
"""

MAIN_SCHEMA = """
  create table CombinedUsername(_id integer primary key, originalUsername text, mutableUsername text, encodedUsername text);
  create table Friend(_id integer primary key, userId text, username text, combinedUsernameRowId integer, displayName text,
    friendLinkType integer, addedTimestamp integer, reverseAddedTimestamp integer, streakLength integer,
    streakExpiration integer, birthday integer, bitmojiAvatarId text, phone text, isPlusSubscriber integer);
  create table BestFriend(_id integer primary key, friendRowId integer);
  create table ExtendedBestFriend(_id integer primary key, friendRowId integer);
  create table FriendScore(_id integer primary key, friendRowId integer, score integer, lastUpdateTimestamp integer);
  create table FriendWhoAddedMe(_id integer primary key, userId text, addSource text);
  create table SuggestedFriend(_id integer primary key, userId text, suggestionReason text);
  create table RecentlyActiveFriend(_id integer primary key, userId text, active integer, lastUpdatedTimestampMs integer);
  create table Story(_id integer primary key, storyId text, kind integer, groupStoryType integer, displayName text, userId text,
    isPostable integer, isLocal integer, isFriendOfFriend integer, rankingId text, lastSyncRequestId text, minSequence integer,
    maxSequence integer, lastSyncMaxSequence integer, latestTimeStamp integer, viewed integer);
  create table Snap(_id integer primary key, snapId text, mediaId text, mediaUrl text, mediaKey text, mediaIv text, snapType integer,
    durationInMs integer, timestamp integer);
  create table StorySnap(_id integer primary key, snapRowId integer, clientId text, storyRowId integer, userId text, username text,
    displayName text, contextHint text, canonicalDisplayTime real, displayTimestamp integer, creationTimestamp integer,
    postedTimestamp integer, expirationTimestamp integer, sequence integer, viewed integer, captionTextDisplay text,
    description text, venueId text, filterId text, encryptedGeoLoggingData text, multiSnapBundleId text, multiSnapSegmentId integer,
    multiSnapSegmentCount integer, clientStatus text, snapSource text, friendViewCount integer, otherViewCount integer,
    friendScreenshotCount integer, otherScreenshotCount integer, friendScreenCaptureRecordingCount integer,
    otherScreenCaptureRecordingCount integer, friendSnapSaveCount integer, otherSnapSaveCount integer, boostCount integer,
    shareCount integer, spotlightSnapStatus text, thumbnailUrl text);
"""

# (owner key, story kind: 0 friend / 2 my story, [(posted "MM-DD HH:MM", caption, friend views, screenshots)])
STORIES = [
    ("tara", 0, [("11-18 12:40", "Weekend view", 0, 0), ("11-18 12:41", None, 0, 0)]),
    ("neel", 0, [("10-06 06:50", "Nandi Hills at 6", 0, 0)]),
    ("kabir", 2, [("12-10 18:10", "Launch day", 6, 1)]),
]


def _bday(mmdd: str) -> int:
    m, d = (int(x) for x in mmdd.split("-"))
    return (m << 32) | d


def _copy_open(path: str, dest: str):
    """Copy a database and its WAL while the writer is still open, as an acquisition captures it."""
    for suf in ("", "-wal", "-shm"):
        if os.path.exists(path + suf):
            shutil.copyfile(path + suf, dest + suf)


def build_demo_tree(out_dir: str, assets_dir: Optional[str] = None, seed: int = 427) -> str:
    rng = random.Random(seed)
    work = os.path.join(out_dir, "_build")
    app = os.path.join(out_dir, "data", "data", "com.snapchat.android")
    if os.path.exists(out_dir):
        shutil.rmtree(out_dir)
    for d in (os.path.join(work, "databases"), os.path.join(app, "databases"), os.path.join(app, "shared_prefs")):
        os.makedirs(d)
    owner = P["kabir"]
    convs = _chats(rng)

    # arroyo.db
    apath = os.path.join(work, "databases", "arroyo.db")
    a = sqlite3.connect(apath)
    a.execute("pragma journal_mode=wal")
    a.executescript(ARROYO_SCHEMA)
    a.execute("insert into required_values values('USERID', ?)", (owner["id"],))
    a.execute("insert into key_values values('LAST_LOGIN_TIMESTAMP_KEY', ?)", (str(ms("2026-12-11", "07:30")),))
    deleted: List[Tuple[str, int]] = []
    for key, c in convs.items():
        members = c["members"]
        meta = fl(1, fl(1, _ub(c["id"])))
        if c["title"]:
            meta += fl(2, c["title"].encode())
        meta += b"".join(fl(3, fl(1, fl(1, _ub(P[m]["id"])))) for m in members)
        c["msgs"].sort(key=lambda m: m.created)
        first = c["msgs"][0].created
        a.execute("insert into conversation values(?,?,?,?,?,?,?,?)", (c["id"], meta, "COMMITTED", first - 3600_000, 1, 0, None, 0))
        streak = STREAK.get(key)
        a.execute("insert into feed_entry values(?,?,?,?,?,?,?)",
                  (c["id"], c["title"], 1 if c["title"] else 0, c["msgs"][-1].created, streak, None,
                   ms("2026-11-01", "10:00") if key == "leela" else None))
        for i, m in enumerate(c["msgs"], start=1):
            read_ts = m.created + m.read_after_s * 1000 if (m.seen and m.read_after_s) else 0
            blob = encode(m, c["id"], i, read_ts)
            a.execute("insert into conversation_message values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (c["id"], i, i, blob, "COMMITTED", m.created, read_ts, 1 if m.saved else 0,
                       m.content_type if m.content_type is not None else CT.get(m.kind, 1),
                       P[m.sender]["id"], m.quote, m.bundle[0] if m.bundle else None, 0,
                       int("kabir" in m.seen), 0, 0, int(bool(m.media and m.media.get("media_id")))))
            if m.deleted:
                deleted.append((c["id"], i))
    a.commit()
    a.execute("pragma wal_checkpoint(TRUNCATE)")
    for cid, mid in deleted:
        a.execute("delete from conversation_message where client_conversation_id=? and client_message_id=?", (cid, mid))
    a.commit()
    _copy_open(apath, os.path.join(app, "databases", "arroyo.db"))
    a.close()

    # main.db
    mpath = os.path.join(app, "databases", "main.db")
    m = sqlite3.connect(mpath)
    m.executescript(MAIN_SCHEMA)
    for i, p in enumerate(CAST + [OLD_FARHAN], start=1):
        m.execute("insert into CombinedUsername values(?,?,?,'')", (i, p["username"], p["username"]))
        if p["key"] == "kabir":
            added = 0
        elif p["key"] in ADDED:
            added = ms(ADDED[p["key"]], "12:00")
        else:
            added = ms("2025-0%d-1%d" % (1 + i % 8, i % 9), "12:00")
        link = 3 if p is OLD_FARHAN else 0          # 3 = removed from friends, or deleted
        m.execute("insert into Friend values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (i, p["id"], p["username"], i, p["display_name"], link, added, added + 60_000 if added else 0,
                   STREAK.get(p["key"], 0), 0, _bday(p["birthday"]), None, None, 1 if p["key"] in PLUS else 0))
    row_id = len(CAST) + 1
    for uid, username, display, link in SERVICE + SUGGESTED:
        row_id += 1
        m.execute("insert into CombinedUsername values(?,?,?,'')", (row_id, username, username))
        m.execute("insert into Friend values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (row_id, uid, username, row_id, display, link, 0, 0, 0, 0, None, None, None, 0))
        if link == 5:
            m.execute("insert into SuggestedFriend(userId, suggestionReason) values(?, ?)", (uid, "3+ mutual friends" if row_id % 2 else "In your contacts"))
    snap_row = 0
    for row, (key, kind, snaps) in enumerate(STORIES, start=1):
        seqs = [ms("2026-" + t.split()[0], t.split()[1]) // 1000 for t, *_ in snaps]
        m.execute("insert into Story values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (row, (P[key]["id"] + "~" + ("my" if kind == 2 else "friend")), kind, 0,
                   "My Story" if kind == 2 else P[key]["display_name"], P[key]["id"], int(kind == 2), 0, 0, None, None,
                   min(seqs), max(seqs), max(seqs), max(seqs) * 1000, int(kind != 2)))
        for (t, caption, views, shots), seq in zip(snaps, seqs):
            snap_row += 1
            sid = "q7DemoStorySnap" + P[key]["display_name"].split()[0] + "%02d" % snap_row
            m.execute("insert into Snap values(?,?,?,?,?,?,?,?,?)",
                      (snap_row, sid, media_id("story-" + sid), None, None, None, 0, 5000, seq * 1000))
            m.execute("insert into StorySnap (_id, snapRowId, clientId, storyRowId, userId, username, displayName, canonicalDisplayTime,"
                      " displayTimestamp, creationTimestamp, postedTimestamp, expirationTimestamp, sequence, viewed, captionTextDisplay,"
                      " friendViewCount, otherViewCount, friendScreenshotCount, otherScreenshotCount, friendScreenCaptureRecordingCount,"
                      " otherScreenCaptureRecordingCount, friendSnapSaveCount, otherSnapSaveCount)"
                      " values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (snap_row, snap_row, sid, row, P[key]["id"], P[key]["username"], P[key]["display_name"], 5.0, seq * 1000,
                       seq * 1000, seq * 1000, (seq + 86400) * 1000, seq, int(kind != 2), caption, views, 0, shots, 0, 0, 0, 0, 0))
    m.commit()
    m.close()
    _write_media(out_dir, app, convs, assets_dir)
    _write_calls(app, convs)
    _write_memories(app, out_dir, assets_dir)
    _write_ai(app, out_dir, assets_dir)
    with open(os.path.join(app, "shared_prefs", "identity_persistent_store.xml"), "w", encoding="utf-8") as fh:
        fh.write("<?xml version='1.0' encoding='utf-8' standalone='yes' ?><map>"
                 f"<string name=\"LAST_LOGGED_IN_USERNAME\">{owner['username']}</string>"
                 f"<long name=\"INSTALL_ON_DEVICE_TIMESTAMP\" value=\"{ms('2025-01-05', '10:00')}\" /></map>")
    shutil.rmtree(work, ignore_errors=True)
    return app


# ---------------------------------------------------------------- media files, cache index, server stand-in
CACHE_DIR = "files/native_content_manager/com.snap.file_manager_3_SCContent_"


def _asset(assets_dir: Optional[str], m: Dict, scratch: str) -> bytes:
    """The picture or clip for a media item: from the assets folder when given, else a generated placeholder."""
    ext = "mp4" if m["kind"] == "video" else "jpg"
    if assets_dir:
        for cand in (m["name"] + "." + ext, m["name"].split("-")[0] + "." + ext):
            p = os.path.join(assets_dir, cand)
            if os.path.exists(p):
                return open(p, "rb").read()
        pool = sorted(f for f in os.listdir(assets_dir) if f.lower().endswith("." + ext)
                      and not f.startswith(("cameo-", "selfie", "memory-")))   # those belong to the AI page and Memories
        if pool:
            k = int(hashlib.sha256(m["name"].encode()).hexdigest(), 16) % len(pool)
            return open(os.path.join(assets_dir, pool[k]), "rb").read()
    out = os.path.join(scratch, m["media_id"] + "." + ext)
    hue = int(hashlib.sha256(m["name"].encode()).hexdigest()[:2], 16)
    if ext == "mp4" and shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=540x960:rate=30",
                        "-t", "3", "-vf", f"hue=h={hue}", "-pix_fmt", "yuv420p", out], check=True)
        return open(out, "rb").read()
    try:
        from PIL import Image, ImageDraw
        im = Image.new("RGB", (540, 960))
        d = ImageDraw.Draw(im)
        for y in range(960):
            d.line([(0, y), (540, y)], fill=((hue + y // 8) % 256, (90 + y // 6) % 256, (160 + hue // 2) % 256))
        im.save(out, "JPEG", quality=85)
        return open(out, "rb").read()
    except ImportError:          # smallest valid JPEG
        return base64.b64decode("/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP////////////////////////////////////////////////////////"
                                "//////////////////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA=")


def _encrypt(m: Dict, data: bytes) -> bytes:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    pad = padding.PKCS7(128).padder()
    body = pad.update(data) + pad.finalize()
    enc = Cipher(algorithms.AES(m["key"]), modes.CBC(m["iv"])).encryptor()
    return enc.update(body) + enc.finalize()


def _write_media(out_dir: str, app: str, convs: Dict[str, Dict], assets_dir: Optional[str]):
    scratch = os.path.join(out_dir, "_media")
    os.makedirs(scratch, exist_ok=True)
    cache = os.path.join(app, *CACHE_DIR.split("/"))
    os.makedirs(cache, exist_ok=True)
    cdn = os.path.join(out_dir, "demo_cdn")
    os.makedirs(cdn, exist_ok=True)
    db = os.path.join(app, "databases", "native_content_manager")
    os.makedirs(db, exist_ok=True)
    c = sqlite3.connect(os.path.join(db, "cache_controller.db"))
    c.executescript("""create table CACHE_FILE_METADATA(USER_ID text, CACHE_KEY text primary key, STORAGE_TYPE integer, TYPE integer,
                         FILE_SIZE_BYTES integer, KNOWN_CONTENT_LENGTH_BYTES integer, LAST_READ_TIMESTAMP_MILLIS integer,
                         DELETED_TIMESTAMP_MILLIS integer, CONTENT_RETRIEVAL_METADATA blob);
                       create table CACHE_FILE_CLAIM(USER_ID text, CACHE_KEY text, MEDIA_CONTEXT_TYPE integer, EXTERNAL_KEY text,
                         CREATION_TIMESTAMP_MILLIS integer, EXPIRATION_TIMESTAMP_MILLIS integer, DELETED_TIMESTAMP_MILLIS integer,
                         IS_AUTHORITATIVE integer);""")
    owner = P["kabir"]["id"]
    index, done = {}, set()
    for conv in convs.values():
        for msg in conv["msgs"]:
            m = msg.media
            if not m or m["media_id"] in done or m.get("kind") == "audio":
                continue
            done.add(m["media_id"])
            data = _asset(assets_dir, m, scratch)
            if m["on_device"]:
                key = hashlib.md5(("cache:" + m["name"]).encode()).hexdigest()
                with open(os.path.join(cache, key), "wb") as fh:
                    fh.write(data)
                c.execute("insert into CACHE_FILE_METADATA values(?,?,?,?,?,?,?,?,?)",
                          (owner, key, 1, 1, len(data), len(data), msg.created + 120_000, None, None))
                c.execute("insert into CACHE_FILE_CLAIM values(?,?,?,?,?,?,?,?)",
                          (owner, key, 3, f"chat_snap.chat_snap-{m['media_id']}", msg.created + 60_000,
                           msg.created + 31 * 86400_000, None, 1))
            else:
                fn = m["media_id"] + ".bin"
                with open(os.path.join(cdn, fn), "wb") as fh:
                    fh.write(_encrypt(m, data))
                index[m["media_id"]] = fn
    c.commit()
    c.close()
    with open(os.path.join(cdn, "index.json"), "w", encoding="utf-8") as fh:
        json.dump(index, fh, indent=1)
    shutil.rmtree(scratch, ignore_errors=True)


# ---------------------------------------------------------------- calls
CALLS = [  # (chat, start, seconds, direction 1 in / 2 out, media 1 audio / 2 video, result 1 answered / 2 missed)
    ("farhan", ("11-21", "10:30"), 0, 1, 1, 2),
    ("farhan", ("11-21", "21:05"), 412, 2, 1, 1),
    ("neel", ("11-30", "11:20"), 1260, 1, 2, 1),
    ("tara", ("11-25", "18:35"), 95, 2, 1, 1),
    ("leela", ("12-01", "20:40"), 0, 1, 2, 2),
]


def _write_calls(app: str, convs: Dict[str, Dict]):
    d = os.path.join(app, "files", "valdi_cache", "sqlite", P["kabir"]["id"])
    os.makedirs(d, exist_ok=True)
    c = sqlite3.connect(os.path.join(d, "CallLog.db"))
    c.executescript("""create table CallLog(callId BLOB PRIMARY KEY NOT NULL, conversationId BLOB NOT NULL, startTime INTEGER NOT NULL,
                       viewed INTEGER NOT NULL DEFAULT 0, payload BLOB NOT NULL);
                       create table CallLogSyncToken(pk INTEGER PRIMARY KEY NOT NULL, syncToken BLOB NOT NULL, lastSyncTime INTEGER);""")
    c.execute("insert into CallLogSyncToken values(0, x'0102', ?)", (ms("2026-12-11", "07:00"),))
    for i, (chat, (day, hhmm), secs, di, me, res) in enumerate(CALLS):
        cid = uuid.UUID(_id(f"call:{i}"))
        conv = uuid.UUID(convs[chat]["id"])
        start = ms("2026-" + day, hhmm)
        payload = (fv(1, start) + fv(2, start + secs * 1000) + fl(3, fl(1, cid.bytes)) + fv(4, di) + fv(5, me) + fv(6, res)
                   + fl(7, fl(1, conv.bytes)))
        c.execute("insert into CallLog values(?,?,?,?,?)", (cid.bytes, conv.bytes, start, 1, payload))
    c.commit()
    c.close()


# ---------------------------------------------------------------- memories and the places they were taken
MEMORIES = [  # (name, day, time, lat, lon, favourite, photo timer in seconds or None for no limit, cached on the phone)
    ("memory-nandi-hills", "10-06", "06:55", 13.3702, 77.6835, 1, 5, True),
    ("memory-studio", "10-02", "09:40", 12.9716, 77.5946, 0, None, True),
    ("memory-marine-drive", "11-15", "19:10", 18.9440, 72.8231, 1, 10, False),
    ("memory-launch", "12-10", "18:30", 12.9352, 77.6245, 0, 8, True),
]
# My Eyes Only.  A fictional four-digit passcode, hashed the way the app does it (bcrypt, cost 6), a master key, and
# three items whose own keys are stored wrapped with the master key and, as the app also does, in the clear.
VAULT_PASSCODE = "2580"
VAULT_SALT = b"$2a$06$Dem0CaseSaltDem0CaseSu"      # 22 characters of bcrypt's own alphabet, ending as a salt can
VAULT_MASTER_KEY = hashlib.sha256(b"demo case: my eyes only master key").digest()
VAULT_MASTER_IV = hashlib.md5(b"demo case: my eyes only master iv").digest()
VAULT = [  # (name, day, time, favourite, moved into the vault from an ordinary Memory)
    ("sketches-unreleased", "11-02", "21:15", 0, False),
    ("render-unreleased", "11-18", "08:05", 1, False),
    ("goa-private", "12-03", "22:40", 0, True),
]
MEMORY_FILES = "files/file_manager"
BO = "EgkyAQhIAlAcYAE%3D"                      # the query the app's Memories addresses carry


def _object(name: str) -> str:
    """A 21-character object id, as in the addresses the app stores for Memories."""
    return base64.urlsafe_b64encode(hashlib.sha256(("object:" + name).encode()).digest())[:21].decode()


def _cbc(key: bytes, iv: bytes, data: bytes) -> bytes:
    return _encrypt({"key": key, "iv": iv}, data)


def _picture_size(data: bytes) -> Tuple[int, int]:
    import struct
    i = 2
    while data[:2] == b"\xff\xd8" and i + 9 <= len(data):
        if data[i] != 0xFF:
            i += 1
        elif data[i + 1] in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        elif data[i + 1] in (0xD8, 0x01) or 0xD0 <= data[i + 1] <= 0xD7:
            i += 2
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return 1080, 1920


def _write_memories(app: str, out_dir: str, assets_dir: Optional[str]):
    import sys as _sys
    _sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from snapinsight import vault as _vault
    scratch = os.path.join(out_dir, "_memories")
    os.makedirs(scratch, exist_ok=True)
    cdn = os.path.join(out_dir, "demo_cdn")
    os.makedirs(cdn, exist_ok=True)
    index_path = os.path.join(cdn, "index.json")
    index = json.load(open(index_path, encoding="utf-8")) if os.path.exists(index_path) else {}
    c = sqlite3.connect(os.path.join(app, "databases", "memories.db"))
    c.executescript("""create table memories_entry(_id text primary key, is_private integer, title text, source integer, status integer,
                         create_time integer);
                       create table memories_media(_id text primary key, format text, size integer, download_url text);
                       create table memories_meo_confidential(user_id text primary key, hashed_passcode text, master_key text,
                         master_key_iv text);
                       create table memories_snap(_id text primary key, media_id text, memories_entry_id text, media_type integer,
                         create_time integer, snap_capture_time integer, time_zone_id text, width integer, height integer,
                         duration real, has_location integer, latitude real, longitude real, has_deleted integer, is_favorite integer,
                         is_infinite_duration integer, copy_from_snap_id text, media_key text, media_iv text,
                         encrypted_media_key text, encrypted_media_iv text, thumbnail_download_url text, overlay_download_url text);""")
    b64 = lambda b: base64.b64encode(b).decode()
    c.execute("insert into memories_meo_confidential values('dummy', ?, ?, ?)",
              (_vault.hashpw(VAULT_PASSCODE.encode(), VAULT_SALT).decode(), b64(VAULT_MASTER_KEY) + "\n", b64(VAULT_MASTER_IV) + "\n"))

    def put(name, t, private, favourite, timer, lat=None, lon=None, cached=False, deleted=0, copy_of=None, wrapped=False, entry=None,
            media_of=None):
        """One saved snap: its record, its stored objects on the stand-in for the servers, and its cached file.
        ``media_of``: the snap whose stored object this row shares (a copy made by moving a snap into the vault)."""
        stored = media_of or name
        m = new_media(stored)
        data = _asset(assets_dir, m, scratch)
        w, h = _picture_size(data)
        eid, sid, mid = entry or _id("entry:" + name), _id("snap:" + name), media_id(stored)
        if not entry:
            c.execute("insert into memories_entry values(?,?,?,?,?,?)", (eid, int(private), None, 0, 0, t))
        body = _cbc(m["key"], m["iv"], data)
        thumb = _cbc(m["key"], m["iv"], (1).to_bytes(4, "little") + len(data).to_bytes(4, "little") + data)
        addr = lambda what: f"https://cf-st.sc-cdn.net/h/{_object(stored + ':' + what)}?bo={BO}&uc=28"
        for what, blob in (("media", body), ("thumbnail", thumb)):
            fn = _object(stored + ":" + what) + ".bin"
            with open(os.path.join(cdn, fn), "wb") as fh:
                fh.write(blob)
            index[_object(stored + ":" + what)] = fn
        if not media_of:
            c.execute("insert into memories_media values(?,?,?,?)", (mid, "image_jpeg", len(body), addr("media")))
        wk = (b64(_cbc(VAULT_MASTER_KEY, VAULT_MASTER_IV, m["key"])) + "\n", b64(_cbc(VAULT_MASTER_KEY, VAULT_MASTER_IV, m["iv"])) + "\n") if wrapped else (None, None)
        c.execute("insert into memories_snap values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (sid, mid, eid, 0, t, t, "Asia/Kolkata", w, h, float(timer or 0), int(lat is not None), lat, lon, deleted, favourite,
                   int(timer is None), copy_of, b64(m["key"]), b64(m["iv"]), wk[0], wk[1], addr("thumbnail"), None))
        if cached:                     # the app keeps what was opened lately readable on the phone, under a name of its own
            d = os.path.join(app, *MEMORY_FILES.split("/"), "memories_media")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, hashlib.md5(("memories file:" + name).encode()).hexdigest().upper() + ".media.0"), "wb") as fh:
                fh.write(data)
        return sid, eid

    for name, day, hhmm, lat, lon, fav, timer, cached in MEMORIES:
        put(name, ms("2026-" + day, hhmm), False, fav, timer, lat, lon, cached)
    for name, day, hhmm, fav, moved in VAULT:
        t = ms("2026-" + day, hhmm)
        if moved:                      # the app copies the snap into the vault and keeps the original row, marked deleted
            eid = _id("entry:" + name)
            c.execute("insert into memories_entry values(?,?,?,?,?,?)", (eid, 1, None, 0, 0, t))
            orig, _ = put(name + "-original", t, True, 0, 5, deleted=1, entry=eid)
            put(name, t, True, fav, 5, copy_of=orig, wrapped=True, entry=eid, cached=True, media_of=name + "-original")
        else:
            put(name, t, True, fav, None, wrapped=True)
    # a cached file the records cannot place: an edit the app wrote out and never uploaded
    d = os.path.join(app, *MEMORY_FILES.split("/"), "memories_media")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, hashlib.md5(b"memories file: unplaced").hexdigest().upper() + ".media.0"), "wb") as fh:
        fh.write(_asset(assets_dir, new_media("memory-unplaced-edit"), scratch) + b"\x00" * 37)
    c.commit()
    c.close()
    with open(index_path, "w", encoding="utf-8") as fh:
        json.dump(index, fh, indent=1)
    shutil.rmtree(scratch, ignore_errors=True)


# ---------------------------------------------------------------- My Selfie and Cameos (AI features)
def _png(w: int, h: int) -> bytes:
    try:
        from PIL import Image, ImageDraw
        import io
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.ellipse([w * 0.28, h * 0.12, w * 0.72, h * 0.6], fill=(0, 200, 0, 255))
        d.rectangle([w * 0.2, h * 0.62, w * 0.8, h], fill=(220, 0, 0, 255))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()
    except ImportError:
        return base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


def _mask(selfie: bytes, w: int = 378, h: int = 532) -> bytes:
    """A segmentation mask like the one the app stores next to My Selfie: hair, face and body in their own colours."""
    try:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(selfie)).convert("RGB").resize((w, h))
    except Exception:
        return _png(w, h)
    px = im.load()
    corners = [px[3, 3], px[w - 4, 3], px[3, h // 3], px[w - 4, h // 3]]
    bg = tuple(sum(c[i] for c in corners) // 4 for i in range(3))
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    o = out.load()
    for y in range(h):
        for x in range(w):
            r, g, b = px[x, y]
            if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) < 70:
                continue                                    # the wall behind
            lum = (r * 3 + g * 6 + b) // 10
            skin = r > 95 and g > 40 and b > 20 and r > g > b and r - b > 25
            if lum < 70 and y < h * 0.45:
                o[x, y] = (230, 40, 40, 255)                # hair
            elif skin and y < h * 0.62:
                o[x, y] = (40, 200, 80, 255)                # face
            else:
                o[x, y] = (40, 90, 230, 255)                # body
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def _write_ai(app: str, out_dir: str, assets_dir: Optional[str]):
    import struct
    scratch = os.path.join(out_dir, "_ai")
    os.makedirs(scratch, exist_ok=True)
    selfie = _asset(assets_dir, {"name": "selfie", "kind": "image", "media_id": "selfie"}, scratch)
    photos = os.path.join(app, "files", "bloops", "photos")
    os.makedirs(photos, exist_ok=True)
    landmarks = struct.pack("<10f", *[0.1 * i for i in range(10)])
    with open(os.path.join(photos, "1520417733.bin"), "wb") as fh:
        fh.write(struct.pack("<IIII", 2, 0, 16, len(selfie)) + selfie + landmarks + _mask(selfie) + b"\x00" * 64)
    with open(os.path.join(app, "shared_prefs", "target_cache.xml.xml"), "w", encoding="utf-8") as fh:
        fh.write("<?xml version='1.0' encoding='utf-8' standalone='yes' ?><map><string name=\"firstTarget\">"
                 "{&quot;countOfPerson&quot;:1,&quot;gender&quot;:&quot;MALE&quot;,&quot;path&quot;:&quot;1520417733.bin&quot;,"
                 "&quot;isFriend&quot;:false,&quot;isProcessed&quot;:true,&quot;source&quot;:&quot;GALLERY&quot;}</string></map>")
    for n, scenario in enumerate(("cameo-desk-hero", "cameo-launch-party")):
        folder = os.path.join(app, "files", "bloops", "fullscreen_images_cache", f"5.0-demo{n}folder",
                              f"5.0-empty_scenario_id{7000 + n}.jpg")
        os.makedirs(folder, exist_ok=True)
        frames = sorted(f for f in os.listdir(assets_dir) if f.startswith(scenario) and f.endswith(".jpg")) if assets_dir else []
        for i in range(36):
            if frames:
                data = open(os.path.join(assets_dir, frames[i % len(frames)]), "rb").read()
            else:
                data = _asset(None, {"name": f"{scenario}-{i}", "kind": "image", "media_id": f"{scenario}-{i}"}, scratch)
            with open(os.path.join(folder, f"{i}.jpg"), "wb") as fh:
                fh.write(data)
    shutil.rmtree(scratch, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("out_dir")
    ap.add_argument("--assets", help="folder of generated pictures and clips to use for the demo media")
    ap.add_argument("--seed", type=int, default=427)
    a = ap.parse_args(argv)
    print(build_demo_tree(a.out_dir, a.assets, a.seed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
