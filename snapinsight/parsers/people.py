"""Friends and every other known Snapchat user (main.db + supporting tables).

friendLinkType values 0 / 1 / 6 follow from the add-time pattern that goes
with each (both timestamps / owner-added only / they-added only).  2–5 follow
published research (FriendLinkType) and are labeled PRIOR.
Birthday is stored as (month << 32) | day.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Dict

from ..case import jdump
from . import skip_note
from ..sqlite_forensics import open_copy

LINK = {
    0: ("Friend (mutual)", "DATA"), 1: ("Added by owner (not added back)", "DATA"),
    2: ("Blocked", "PRIOR"), 3: ("Removed / deleted", "PRIOR"), 4: ("Following", "PRIOR"),
    5: ("Suggested", "PRIOR"), 6: ("Added the owner (pending)", "DATA"), 7: ("Incoming follower", "PRIOR"),
}
MONTHS = ["?", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def birthday(v):
    if not v:
        return None
    if isinstance(v, bool) or not isinstance(v, int):
        return f"raw {v}"
    m, d = v >> 32, v & 0xFFFFFFFF
    if 1 <= m <= 12 and 1 <= d <= 31:
        return f"{d:02d} {MONTHS[m]}"
    return f"raw {v}"


def parse(ctx) -> Dict:
    case = ctx.case
    st = Counter()
    p = ctx.path("databases/main.db")
    if not p:
        return {"skipped": "main.db missing"}
    users: Dict[str, Dict] = {}
    with open_copy(p) as con:
        names = {r[0]: (r[1], r[2]) for r in con.execute("select _id, originalUsername, mutableUsername from CombinedUsername")}
        best = {r[0] for r in con.execute("select friendRowId from BestFriend")}
        xbest = {r[0] for r in con.execute("select friendRowId from ExtendedBestFriend")}
        score = {r[0]: (r[1], r[2]) for r in con.execute("select friendRowId, score, lastUpdateTimestamp from FriendScore")}
        added_me = {r["userId"]: dict(r) for r in con.execute("select * from FriendWhoAddedMe")}
        suggested = {r["userId"]: dict(r) for r in con.execute("select * from SuggestedFriend")}
        cols = [r[1] for r in con.execute("pragma table_info(Friend)")]
        renamed = []
        for r in con.execute("select rowid as _rid, * from Friend"):
            r = dict(r)
            uid = r.get("userId")
            if not uid:
                continue
            lt = r.get("friendLinkType")
            status, basis = LINK.get(lt, ("Known user (no friend link)", "DATA")) if lt is not None else ("Known user (no friend link)", "DATA")
            orig, cur = names.get(r.get("combinedUsernameRowId"), (None, None))
            if orig and cur and orig != cur:
                renamed.append({"user_id": uid, "original_username": orig, "current_username": cur,
                                "display_name": r.get("displayName"), "_source": f"databases/main.db:CombinedUsername:_id={r.get('combinedUsernameRowId')}"})
            extra = {k: v for k, v in r.items() if v not in (None, "", 0) and not isinstance(v, (bytes, bytearray)) and k not in ("rowid",)}
            extra["friend_link_type_basis"] = basis
            if orig:
                extra["original_username"] = orig
            if r["_id"] in score:
                extra["friend_score"], extra["friend_score_updated"] = score[r["_id"]]
            if uid in added_me:
                extra["added_me_source"] = added_me[uid].get("addSource")
            if uid in suggested:
                extra["suggestion_reason"] = suggested[uid].get("suggestionReason")
            users[uid] = {
                "user_id": uid, "username": cur or r.get("username"), "display_name": r.get("displayName"),
                "is_owner": 1 if uid == ctx.owner_id else 0, "friend_status": "Account owner" if uid == ctx.owner_id else status,
                "friend_link_type": lt, "added_ts": r.get("addedTimestamp") or None,
                "added_me_ts": r.get("reverseAddedTimestamp") or None, "streak_len": r.get("streakLength") or None,
                "streak_exp": r.get("streakExpiration") or None,
                "best_friend": 2 if r["_id"] in best else (1 if r["_id"] in xbest else 0),
                "birthday": birthday(r.get("birthday")), "bitmoji_avatar_id": r.get("bitmojiAvatarId"),
                "phone": r.get("phone"), "extra": jdump(extra), "source": f"databases/main.db:Friend:rowid={r['_rid']}"}
            st[status] += 1
        case.add_artifact("username_changes", "Username changes", "People", renamed,
                          "Users whose current username differs from the original one Snapchat recorded (CombinedUsername).",
                          "databases/main.db:CombinedUsername", "DATA")
        for name, sql, title, desc in [
            ("friend_who_added_me", "select * from FriendWhoAddedMe", "Who added the owner", "Incoming adds with the add source (e.g. 'In my contacts', mutual friends)."),
            ("suggested_friends", "select * from SuggestedFriend", "Suggested friends", "Quick Add suggestions and their reason."),
            ("best_friends", "select b._id, f.userId, f.username, f.displayName from BestFriend b left join Friend f on f._id=b.friendRowId", "Best friends", "Users in the owner's best-friends list."),
            ("recently_active_friends", "select * from RecentlyActiveFriend", "Recently active friends", "Friends flagged active, with last update (ms)."),
            ("friend_scores", "select s.*, f.userId, f.displayName from FriendScore s left join Friend f on f._id=s.friendRowId", "Friend scores", "Snapchat friendship score per friend with update time."),
        ]:
            try:
                rows = [dict(x) for x in con.execute(sql)]
                case.add_artifact(name, title, "People", rows, desc, "databases/main.db", "DATA")
            except Exception as e:
                ctx.log(f"people: {name}: {e}")
    # users seen only in messages / conversations
    import re as _re
    is_uuid = _re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$").match
    for (uid,) in case.db.execute("select distinct sender_id from messages where sender_id is not null"):
        if not isinstance(uid, str) or not is_uuid(uid):
            st["sender ids rejected (not a user id)"] += 1   # damaged carved value: never becomes a person
            continue
        if uid not in users:
            users[uid] = {"user_id": uid, "username": None, "display_name": None, "is_owner": 1 if uid == ctx.owner_id else 0,
                          "friend_status": "Seen only in messages", "friend_link_type": None, "added_ts": None, "added_me_ts": None,
                          "streak_len": None, "streak_exp": None, "best_friend": 0, "birthday": None, "bitmoji_avatar_id": None,
                          "phone": None, "extra": None, "source": "databases/arroyo.db:conversation_message.sender_id"}
            st["Seen only in messages"] += 1
    try:
        from .ext import identity_friends as idf
        for name, fn, title, desc in [
            ("e2e_device_keys", "extract_fidelius", "E2E (Fidelius) identities", "Per-friend device identity keys used for end-to-end encrypted snaps; owner identity (key material masked)."),
            ("core_user_properties", "extract_core_user_properties", "Account properties (core.db)", "SnapchatUserProperties decoded by item type."),
            ("core_user_store", "extract_core_snap_user_store", "User store (core.db)", "SnapUserStore key/value groups."),
            ("feed_streaks", "extract_feed_streaks", "Streaks by conversation", "Current and last-lost streaks from feed_entry."),
            ("device_identifiers", "extract_device_files", "Device identifier files", "Device token / installation id files."),
            ("social_features", "extract_feature_social", "Social feature tables", "Map best friends, communities and related social tables."),
        ]:
            try:
                rows = getattr(idf, fn)(ctx.root)
                case.add_artifact(name, title, "People", rows, desc, "see _source per row", "DATA")
            except Exception as e:
                ctx.log(skip_note("people", name, e))
    except Exception as e:
        ctx.log(f"people: identity extension unavailable: {e}")
    # every stored attribute with field-level provenance + profile pictures on the device
    try:
        from . import profiles
        prof = profiles.build(ctx, users)
        ctx.log(f"people: profiles {prof}")
        st.update({"profile " + k: v for k, v in prof.items() if not k.startswith("linked:")})
    except Exception as e:
        ctx.log(f"people: profile build failed: {e}")
    for u in users.values():
        u.setdefault("avatar_relpath", None)
        u.setdefault("birthday_month", None)
        u.setdefault("birthday_day", None)
    case.db.execute("delete from users")
    case.db.executemany("""insert into users(user_id,username,display_name,is_owner,friend_status,friend_link_type,added_ts,
        added_me_ts,streak_len,streak_exp,best_friend,birthday,bitmoji_avatar_id,phone,extra,source,avatar_relpath,
        birthday_month,birthday_day)
        values(:user_id,:username,:display_name,:is_owner,:friend_status,:friend_link_type,:added_ts,:added_me_ts,:streak_len,
        :streak_exp,:best_friend,:birthday,:bitmoji_avatar_id,:phone,:extra,:source,:avatar_relpath,:birthday_month,
        :birthday_day)""", list(users.values()))
    case.commit()
    ctx.log(f"people: {dict(st)}")
    return dict(st)
