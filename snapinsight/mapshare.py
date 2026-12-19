"""Snap Map sharing, from the owner's settings history (feature database).

ShareLocationPreferences holds the owner's location-sharing settings: ghost mode and when it ends, the
audience (everyone / a custom list / everyone but some) and the friends on that list. The current row,
earlier versions kept in the database's write-ahead log and older ones recovered from free space each carry
the time they were written (`version`), so together they date when a friend was added and when ghost mode
was on. MapBestFriend is the map's own ranking of friends; LocationMutedFriends the friends whose location
the owner muted.

Not stored, and so never shown: where friends are, their battery, Bitmoji action or music, and whether they
share their location with the owner. Snap Map receives those from Snapchat's servers and keeps them in memory
(Snap Maps SDK messages ClusterMember.batteryLevel, NowPlayingInfo, TravelStatus, FriendInfo).
"""
import json
from typing import Dict, List, Sequence


def _ids(v) -> List[str]:
    if not v:
        return []
    if isinstance(v, list):
        return v
    try:
        x = json.loads(v)
        return x if isinstance(x, list) else []
    except (TypeError, ValueError):
        return []


def summarise(rows: Sequence[Dict]) -> Dict:
    versions, seen = [], set()
    for r in rows:
        if r.get("artifact") != "ShareLocationPreferences" or not r.get("version_iso"):
            continue
        allowed, blocked = _ids(r.get("whitelist_friend_ids")), _ids(r.get("blacklist_friend_ids"))
        key = (r["version_iso"], tuple(allowed), tuple(blocked), str(r.get("ghost_mode_enabled")))
        if key in seen:
            continue
        seen.add(key)
        versions.append({"when": r["version_iso"], "audience": r.get("audience"), "allowed": allowed, "blocked": blocked,
                         "ghost": str(r.get("ghost_mode_enabled")) in ("1", "True", "true"),
                         "ghost_until": r.get("ghost_mode_expiration"), "ghost_duration_ms": r.get("ghost_mode_duration_ms"),
                         "state": r.get("state"), "source": r.get("_source")})
    versions.sort(key=lambda v: v["when"])
    friends: Dict[str, Dict] = {}
    prev = None
    for v in versions:
        for uid in v["allowed"]:
            f = friends.setdefault(uid, {"first_listed": v["when"], "added_after": prev["when"] if prev else None,
                                         "last_listed": None, "in_current": False, "muted": False, "map_rank": None})
            f["last_listed"] = v["when"]
        prev = v
    current = versions[-1] if versions else None
    if current:
        for uid in current["allowed"]:
            friends[uid]["in_current"] = True
    for r in rows:
        if r.get("artifact") == "MapBestFriend" and r.get("userId"):
            friends.setdefault(r["userId"], {"first_listed": None, "added_after": None, "last_listed": None, "in_current": False,
                                             "muted": False, "map_rank": None})["map_rank"] = int(r.get("ranking") or 0) or None
        if r.get("artifact") == "LocationMutedFriends":
            for uid in _ids(r.get("mutedFriendIds")):
                friends.setdefault(uid, {"first_listed": None, "added_after": None, "last_listed": None, "in_current": False,
                                         "muted": False, "map_rank": None})["muted"] = True
    ghost = [{"from": v["when"], "until": v["ghost_until"], "source": v["source"]} for v in versions if v["ghost"]]
    return {"versions": versions, "current": current, "friends": friends, "ghost_periods": ghost,
            "map_best_friends": sorted(({"id": r["userId"], "rank": int(r.get("ranking") or 0), "source": r.get("_source")}
                                        for r in rows if r.get("artifact") == "MapBestFriend" and r.get("userId")), key=lambda x: x["rank"])}
