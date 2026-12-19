"""Per-person profile: every stored attribute with field-level provenance, and
the profile pictures that are actually on the device.

Two case tables are filled:

``user_facts``     one row per stored attribute of a user.  ``source`` names the
                   evidence file, table, rowid and column the value was read
                   from, so a single field can be traced and re-checked.
``user_pictures``  Bitmoji / profile pictures tied to a user, with the cached
                   file when it is still on the device.

Picture linking (proven on the reference dataset, 13,859 avatar ids, each
used by exactly one user):

  main.db Friend.bitmojiAvatarId
    == the avatar id inside cache_controller.db CACHE_FILE_CLAIM.EXTERNAL_KEY
       'bitmoji-ua-selfie.bitmoji-ua-selfie-<avatarId>~<stickerId>~...'
    -> CACHE_KEY -> files/native_content_manager/.../<CACHE_KEY>

  main.db Friend.publicProfilePictureUrl == the URL inside a URL-keyed claim.

Nothing is ever downloaded: a URL with no cached file is recorded as text.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Dict, List, Optional

from ..sqlite_forensics import open_copy

MAIN = "databases/main.db"
CACHE = "databases/native_content_manager/cache_controller.db"
IMAGE_MAGIC = {"jpeg", "png", "webp", "gif", "heic"}
MONTHS = ["?", "January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
SECRET_RX = re.compile(r"token|secret|password|passcode|fideliuskeys|privatekey|accesstokens", re.I)

LINK = {
    0: ("Friend (mutual)", "DATA"), 1: ("Added by owner (not added back)", "DATA"),
    2: ("Blocked", "PRIOR"), 3: ("Removed / deleted", "PRIOR"), 4: ("Following", "PRIOR"),
    5: ("Suggested", "PRIOR"), 6: ("Added the owner (pending)", "DATA"), 7: ("Incoming follower", "PRIOR"),
}

# column -> (label, kind, basis, note).  basis SCHEMA = the meaning is the app's
# own column name; nothing beyond the name is claimed.
FRIEND_FIELDS = {
    "userId": ("User ID", "id", "SCHEMA", "Permanent account identifier (UUID)."),
    "username": ("Username", "text", "SCHEMA", "Value of Friend.username. Compare with the username history below."),
    "displayName": ("Display name", "text", "SCHEMA", "Name shown in the owner's app."),
    "serverDisplayName": ("Display name set by the user", "text", "SCHEMA",
                          "When this differs from Display name, the owner most likely renamed the contact (INFER)."),
    "phone": ("Phone", "text", "SCHEMA", None),
    "birthday": ("Birthday", "birthday", "DATA",
                 "Stored as (month << 32) | day. Snapchat does not store a birth year for other users."),
    "score": ("Snap score (as last synced)", "int", "DATA",
              "The friend's Snap score as the phone last received it. Checked on the reference dataset against the app's own "
              "profile screen (stored value slightly below the on-screen value a few days later, as a rising score should be). "
              "The same number is in the FriendScore table with its update time."),
    "addedTimestamp": ("Owner added this user", "ts", "DATA", "Unix milliseconds. 0 when the other user added the owner first (the app itself rewrites link type 1 with addedTimestamp 0 as 6)."),
    "reverseAddedTimestamp": ("This user added the owner", "ts", "DATA", "Unix milliseconds. Stored as its own column: for many mutual friends it equals addedTimestamp to the millisecond, which is what the database holds, not a copy made by this tool."),
    "linkCreationTs": ("Friend link created", "ts", "SCHEMA", "Unix milliseconds."),
    "friendLinkType": ("Relationship type", "link", "DATA", "0, 1 and 6 proven by the add-time pattern; 2-5 and 7 follow published research (PRIOR)."),
    "streakLength": ("Streak length (days)", "int", "SCHEMA", None),
    "streakExpiration": ("Streak expires", "ts", "SCHEMA", "Unix milliseconds."),
    "friendmojis": ("Friend emoji", "text", "SCHEMA", "Emoji categories shown next to the name."),
    "friendmojiCategories": ("Friend emoji categories", "text", "SCHEMA", None),
    "friendmojiString": ("Friend emoji string", "text", "SCHEMA", None),
    "bitmojiAvatarId": ("Bitmoji avatar ID", "id", "SCHEMA", "Links this user to cached Bitmoji pictures."),
    "bitmojiSelfieId": ("Bitmoji selfie ID", "id", "SCHEMA", "The selfie pose the user currently shows."),
    "bitmojiSceneId": ("Bitmoji scene ID", "id", "SCHEMA", None),
    "bitmojiBackgroundId": ("Bitmoji background ID", "id", "SCHEMA", None),
    "bitmojiBackgroundUrl": ("Profile background URL", "url", "SCHEMA", "Recorded only; never fetched."),
    "bitmojiBackgroundUrlType": ("Profile background type", "text", "SCHEMA", None),
    "bitmojiAvatarMetadata": ("Bitmoji avatar metadata", "blob", "SCHEMA", None),
    "publicProfilePictureUrl": ("Public profile picture URL", "url", "SCHEMA", "Recorded only; never fetched."),
    "publicProfileTier": ("Public profile tier", "int", "SCHEMA", "Stored number; meaning of each tier not established."),
    "snapProId": ("Public profile ID", "id", "SCHEMA", None),
    "isOfficial": ("Official account", "bool", "SCHEMA", None),
    "isPopular": ("Popular account", "bool", "SCHEMA", None),
    "isBrand": ("Brand account", "bool", "SCHEMA", None),
    "showVerifiedBadge": ("Shows verified badge", "bool", "SCHEMA", None),
    "businessCategory": ("Business category", "int", "SCHEMA", "Stored number; categories not established."),
    "isPlusSubscriber": ("Snapchat+ subscriber", "bool", "SCHEMA", None),
    "plusBadgeVisibility": ("Snapchat+ badge visibility", "int", "SCHEMA", None),
    "isMemoryOnlySubscriber": ("Memories-only subscriber", "bool", "SCHEMA", None),
    "isFideliusReady": ("End-to-end encryption ready", "bool", "SCHEMA", "The user has registered Fidelius (E2E snap) keys."),
    "fideliusKeys": ("End-to-end encryption keys", "secret", "SCHEMA", "Key material is present; it is never displayed."),
    "isPinnedBestFriend": ("Pinned as best friend", "bool", "SCHEMA", None),
    "reverseBestFriendRanking": ("Owner's rank among their best friends", "int", "INFER", "From the column name reverseBestFriendRanking."),
    "storyMuted": ("Story muted by owner", "bool", "SCHEMA", None),
    "postViewEmoji": ("Post-view emoji", "text", "SCHEMA", None),
    "postSendEmoji": ("Post-send emoji", "text", "SCHEMA", None),
    "petName": ("Pet name", "text", "SCHEMA", None),
    "petUrl": ("Pet image URL", "url", "SCHEMA", "Recorded only; never fetched."),
    "shouldShowPetInChat": ("Shows pet in chat", "bool", "SCHEMA", None),
    "canUseMySelfie": ("May use owner's selfie", "bool", "SCHEMA", None),
    "isCameosSharingSupported": ("Cameos sharing supported", "bool", "SCHEMA", None),
    "cameosSharingPolicy": ("Cameos sharing policy", "int", "SCHEMA", None),
    "dreamsGenerationPolicy": ("Dreams generation policy", "int", "SCHEMA", None),
    "isBitmojiFriendmojiSharingSupported": ("Bitmoji friendmoji sharing supported", "bool", "SCHEMA", None),
    "isSuppressedOnAddedMe": ("Hidden from the Added Me list", "bool", "SCHEMA", None),
    "isAiChatbot": ("AI chatbot account", "bool", "SCHEMA", None),
    "syncSource": ("Sync source", "int", "SCHEMA", "Stored number; meaning not established."),
    "saturnUserId": ("Saturn user ID", "id", "SCHEMA", None),
    "profileTheme": ("Profile theme", "text", "SCHEMA", None),
    "unreadCount": ("Unread count", "int", "SCHEMA", None),
    "lastMessageId": ("Last message ID", "int", "SCHEMA", None),
    "_lastModifiedTimestamp": ("Row last modified", "ts", "SCHEMA", "Unix milliseconds."),
}
SKIP_FRIEND = {"_id", "combinedUsernameRowId", "sentToMe", "receivedFromMe"}
# other main.db tables that describe a user; credentials are never read
SKIP_TABLES = {"Friend", "SnapToken", "Story", "StorySnap", "Snap", "CombinedUsername"}
TABLE_TITLES = {
    "FriendScore": "Friendship score", "BestFriend": "Best friends list", "ExtendedBestFriend": "Extended best friends list",
    "BestFriendViewedPosition": "Best-friend position viewed", "FriendWhoAddedMe": "Added the owner",
    "SuggestedFriend": "Quick Add suggestion", "SuggestedFriendPlacement": "Quick Add placement",
    "TopSuggestedFriendV2": "Top suggestion", "RecentlyActiveFriend": "Recently active",
    "PendingFriendRequestReminderPin": "Pending request reminder", "BlacklistFriend": "Blocked list",
    "InvalidFriend": "Invalid friend", "CustomFriend": "Custom friend", "InvitedFriend": "Invited friend",
    "ContactFriend": "Contact match", "FriendActiveStory": "Active story", "MobStoryMetadata": "Custom story created",
    "NotificationData": "Per-user notification settings", "MapExploreReadStatus": "Map explore read status",
}
PIC_KINDS = {
    "bitmoji-ua-selfie": "Bitmoji selfie", "bitmoji-ua-pose": "Bitmoji pose",
    "bitmoji-ua-presence-poses": "Bitmoji presence pose", "bitmoji-ua-reaction": "Bitmoji reaction",
}
PIC_RANK = {"Bitmoji selfie": 0, "Public profile picture": 1, "Bitmoji (notification)": 2, "Bitmoji pose": 3,
            "Bitmoji presence pose": 4, "Bitmoji reaction": 5, "Bitmoji avatar (owner)": 0, "Profile background": 9}


def decode_birthday(v):
    """-> (month, day, text) or (None, None, 'raw N')."""
    if not v:
        return None, None, None
    try:
        m, d = int(v) >> 32, int(v) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return None, None, f"raw {v}"
    if 1 <= m <= 12 and 1 <= d <= 31:
        return m, d, f"{d} {MONTHS[m]}"
    return None, None, f"raw {v}"


def _plausible_ms(v) -> bool:
    return isinstance(v, int) and 946684800000 <= v <= 4102444800000  # 2000..2100


def _iso(ms: int) -> str:
    import datetime as dt
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def render(col: str, v, kind: Optional[str] = None):
    """-> (raw text, display text).  Secrets are reduced to their size."""
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        if kind == "secret" or SECRET_RX.search(col):
            return f"<{len(b)} bytes, not shown>", f"Present ({len(b)} bytes); key material is not displayed"
        if not b:
            return "", "(empty)"
        try:
            t = b.decode("utf-8")
            if t.isprintable():
                return t, t
        except UnicodeDecodeError:
            pass
        return "hex:" + b[:64].hex() + ("…" if len(b) > 64 else ""), f"Binary, {len(b)} bytes"
    if kind == "secret" or SECRET_RX.search(col):
        return "<not shown>", "Present; value is not displayed"
    raw = str(v)
    if kind == "bool":
        return raw, "Yes" if v not in (0, "0", False) else "No"
    if kind == "birthday":
        return raw, decode_birthday(v)[2] or raw
    if kind == "link":
        name, basis = LINK.get(v, (f"Unknown type {v}", "DATA"))
        return raw, f"{name} [{basis}]"
    if kind == "ts" or (kind is None and re.search(r"(timestamp|Ts|TimestampMs|Time)$", col) and _plausible_ms(v)):
        return raw, _iso(v) if _plausible_ms(v) else raw
    return raw, raw


def _empty(v) -> bool:
    return v is None or v == "" or v == 0 or (isinstance(v, (bytes, bytearray)) and len(v) == 0)


def _disk_index(ctx) -> Dict[str, Dict]:
    """cache key -> best evidence file (exact name first, then the largest image)."""
    idx: Dict[str, Dict] = {}
    for rel, info in ctx.files.items():
        if not rel.startswith("files/native_content_manager/"):
            continue
        base = rel.rsplit("/", 1)[-1]
        key = base.split("_")[0]
        cand = dict(info, exact=(base == key))
        cur = idx.get(key)
        if cur is None or (cand["exact"], cand.get("size") or 0) > (cur["exact"], cur.get("size") or 0):
            idx[key] = cand
    return idx


def build(ctx, users: Dict[str, Dict]) -> Dict:
    """Fill user_facts and user_pictures; set users[...]['avatar_relpath'] etc."""
    case = ctx.case
    st = Counter()
    facts: List[tuple] = []
    pics: List[tuple] = []
    case.db.execute("delete from user_facts")
    case.db.execute("delete from user_pictures")
    main = ctx.path(MAIN)
    if not main:
        return {}
    by_avatar: Dict[str, str] = {}
    by_url: Dict[str, List[tuple]] = defaultdict(list)
    selfie_of: Dict[str, str] = {}

    def fact(uid, grp, field, label, raw, display, basis, note, source):
        facts.append((uid, grp, field, label, raw, display, basis, note, source))

    with open_copy(main) as con:
        tables = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
        row_to_uid: Dict[int, str] = {}
        for r in con.execute("select rowid as _rid, * from Friend"):
            r = dict(r)
            uid = r.get("userId")
            if not uid:
                continue
            rid = r.pop("_rid")
            row_to_uid[r.get("_id")] = uid
            for col, v in r.items():
                if col in SKIP_FRIEND or _empty(v):
                    continue
                label, kind, basis, note = FRIEND_FIELDS.get(col, (col, None, "SCHEMA", "Column not described by this tool version; shown as stored."))
                raw, disp = render(col, v, kind)
                fact(uid, "Profile (Friend table)", col, label, raw, disp, basis, note, f"{MAIN}:Friend:rowid={rid}:column={col}")
            m, d, _ = decode_birthday(r.get("birthday"))
            if uid in users:
                users[uid]["birthday_month"], users[uid]["birthday_day"] = m, d
            if r.get("bitmojiAvatarId"):
                by_avatar[str(r["bitmojiAvatarId"])] = uid
                selfie_of[uid] = str(r.get("bitmojiSelfieId") or "")
            for col, kind in (("publicProfilePictureUrl", "Public profile picture"), ("bitmojiBackgroundUrl", "Profile background")):
                if r.get(col):
                    by_url[str(r[col])].append((uid, kind, f"{MAIN}:Friend:rowid={rid}:column={col}"))
        # username history
        if "CombinedUsername" in tables:
            cu = {r["_id"]: dict(r) for r in con.execute("select rowid as _rid, * from CombinedUsername")}
            for r in con.execute("select userId, combinedUsernameRowId from Friend where combinedUsernameRowId is not null"):
                c = cu.get(r["combinedUsernameRowId"])
                if not c:
                    continue
                src = f"{MAIN}:CombinedUsername:rowid={c['_rid']}"
                if c.get("originalUsername"):
                    fact(r["userId"], "Username history", "originalUsername", "Original username", c["originalUsername"], c["originalUsername"],
                         "DATA", "The first username Snapchat recorded for this account; it never changes.", src + ":column=originalUsername")
                if c.get("mutableUsername"):
                    changed = c.get("originalUsername") and c["mutableUsername"] != c["originalUsername"]
                    fact(r["userId"], "Username history", "mutableUsername", "Current username", c["mutableUsername"], c["mutableUsername"],
                         "DATA", "Differs from the original: the user changed their username." if changed else "Same as the original username.",
                         src + ":column=mutableUsername")
        # every other table that points at a user
        for t in tables:
            if t in SKIP_TABLES or SECRET_RX.search(t):
                continue
            cols = [c[1] for c in con.execute(f'pragma table_info("{t}")')]
            ucol = next((c for c in ("userId", "creatorUserId", "ownerId") if c in cols), None)
            fcol = next((c for c in ("friendRowId", "friendId", "creatorFriendRowId") if c in cols), None)
            if not ucol and not fcol:
                continue
            try:
                n = con.execute(f'select count(*) from "{t}"').fetchone()[0]
                if not n or n > 20000:
                    continue
                for r in con.execute(f'select rowid as _rid, * from "{t}"'):
                    r = dict(r)
                    uid = r.get(ucol) if ucol else None
                    if not uid and fcol:
                        uid = row_to_uid.get(r.get(fcol))
                    if not uid or isinstance(uid, (bytes, bytearray)):
                        continue
                    rid = r.pop("_rid")
                    grp = TABLE_TITLES.get(t, t) + f" ({t})"
                    shown = 0
                    for col, v in r.items():
                        if col in ("_id", ucol, fcol) or _empty(v) or SECRET_RX.search(col):
                            continue
                        raw, disp = render(col, v)
                        fact(uid, grp, col, col, raw, disp, "SCHEMA", None, f"{MAIN}:{t}:rowid={rid}:column={col}")
                        shown += 1
                    if not shown:  # membership itself is the fact (e.g. BestFriend)
                        fact(uid, grp, "(listed)", "Listed in this table", "1", "Yes", "SCHEMA",
                             "The row carries no other value; being listed is the information.", f"{MAIN}:{t}:rowid={rid}")
                    st["linked:" + t] += 1
            except Exception as e:  # one odd table must not stop the profile build
                ctx.log(f"profiles: {t}: {e}")

    # ------------------------------------------------------------ pictures
    disk = _disk_index(ctx)
    cache = ctx.path(CACHE)
    if cache:
        with open_copy(cache) as con:
            cols = {c[1] for c in con.execute("pragma table_info(CACHE_FILE_CLAIM)")}
            sel = ["rowid as _rid", "CACHE_KEY", "EXTERNAL_KEY"] + [c for c in (
                "CREATION_TIMESTAMP_MILLIS", "DELETED_TIMESTAMP_MILLIS", "EXPIRATION_TIMESTAMP_MILLIS") if c in cols]
            for r in con.execute(f"select {', '.join(sel)} from CACHE_FILE_CLAIM"):
                r = dict(r)
                ext = r.get("EXTERNAL_KEY") or ""
                if not isinstance(ext, str):
                    continue
                hits: List[tuple] = []   # (uid, kind, basis)
                ctxname = ext.split(".", 1)[0]
                if ctxname in PIC_KINDS:
                    body = ext[len(ctxname) * 2 + 2:]
                    parts = body.split("~")
                    uid = by_avatar.get(parts[0])
                    if uid:
                        same = len(parts) > 1 and parts[1] == selfie_of.get(uid)
                        basis = "Friend.bitmojiAvatarId equals the avatar id in the cache key (exact)"
                        if ctxname == "bitmoji-ua-selfie":
                            basis += "; selfie id " + ("equals" if same else "differs from") + " Friend.bitmojiSelfieId"
                        hits.append((uid, PIC_KINDS[ctxname], basis))
                elif ctxname == "bitmoji_notifications":
                    m = re.search(r"bitmoji-notifications/([^/]+)/", ext)
                    if m and m.group(1) in by_avatar:
                        hits.append((by_avatar[m.group(1)], "Bitmoji (notification)",
                                     "Friend.bitmojiAvatarId equals the avatar id in the notification URI (exact)"))
                else:
                    i = ext.find("http")
                    if i >= 0 and ext[i:] in by_url:
                        for uid, kind, _src in by_url[ext[i:]]:
                            col = "publicProfilePictureUrl" if kind == "Public profile picture" else "bitmojiBackgroundUrl"
                            hits.append((uid, kind, f"Friend.{col} equals the URL in the cache key (exact)"))
                if not hits:
                    continue
                f = disk.get(r["CACHE_KEY"])
                ok = bool(f and f.get("magic") in IMAGE_MAGIC)
                for uid, kind, basis in hits:
                    pics.append((uid, kind, f["relpath"] if ok else None, f.get("magic") if f else None,
                                 f.get("size") if f else None, f.get("sha256") if f else None, r["CACHE_KEY"], ext,
                                 r.get("CREATION_TIMESTAMP_MILLIS") or None, r.get("DELETED_TIMESTAMP_MILLIS") or None,
                                 r.get("EXPIRATION_TIMESTAMP_MILLIS") or None, 1 if ok else 0, basis,
                                 f"{CACHE}:CACHE_FILE_CLAIM:rowid={r['_rid']}"))
                    st["picture on device" if ok else "picture claim without file"] += 1
    # the owner's own avatar kept by the app's file manager
    if ctx.owner_id:
        for rel, info in ctx.files.items():
            if rel.startswith("files/file_manager/bitmoji_avatar/") and info.get("magic") in IMAGE_MAGIC:
                pics.append((ctx.owner_id, "Bitmoji avatar (owner)", rel, info.get("magic"), info.get("size"), info.get("sha256"),
                             None, None, None, None, None, 1,
                             "File in the app's own bitmoji_avatar folder; attributed to the account owner (INFER)", rel))
                st["picture on device"] += 1

    case.db.executemany("""insert into user_facts(user_id,grp,field,label,raw,display,basis,note,source)
                           values(?,?,?,?,?,?,?,?,?)""", facts)
    case.db.executemany("""insert into user_pictures(user_id,kind,relpath,file_type,size,sha256,cache_key,external_key,
                           created_ts,deleted_ts,expires_ts,on_disk,link_basis,source) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", pics)
    best: Dict[str, tuple] = {}
    for p in pics:
        if not p[11]:
            continue
        rank = (PIC_RANK.get(p[1], 8), -(p[8] or 0))
        if p[0] not in best or rank < best[p[0]][0]:
            best[p[0]] = (rank, p[2])
    for uid, (_, rel) in best.items():
        if uid in users:
            users[uid]["avatar_relpath"] = rel
    st["facts"] = len(facts)
    st["users with a picture on device"] = len(best)
    return dict(st)
