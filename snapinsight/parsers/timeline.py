"""Derived timeline events (messages are merged in at query time)."""
from __future__ import annotations

from collections import Counter
from typing import Dict


def _ms(v):
    """A plausible time in ms since 1970, or None (evidence can hold text or out-of-range numbers here)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        return None
    return v if 1e11 < v < 1e14 else None


def parse(ctx) -> Dict:
    case = ctx.case
    st = Counter()
    case.db.execute("delete from events where kind in ('friend_added','added_owner','conversation_created')")
    for uid, un, dn, added, added_me, status in case.db.execute(
            "select user_id, username, display_name, added_ts, added_me_ts, friend_status from users"):
        name = dn or un or uid
        added, added_me = _ms(added), _ms(added_me)
        if added:
            case.db.execute("insert into events(ts,kind,category,title,detail,ref,source) values(?,?,?,?,?,?,?)",
                            (added, "friend_added", "Friends", f"Owner added {name}", f"@{un or ''} · {status or ''}",
                             uid, "databases/main.db:Friend.addedTimestamp"))
            st["owner_added"] += 1
        if added_me:
            case.db.execute("insert into events(ts,kind,category,title,detail,ref,source) values(?,?,?,?,?,?,?)",
                            (added_me, "added_owner", "Friends", f"{name} added the owner", f"@{un or ''} · {status or ''}",
                             uid, "databases/main.db:Friend.reverseAddedTimestamp"))
            st["added_owner"] += 1
    for cid, title, created in case.db.execute("select conv_id, title, created_ts from conversations where created_ts > 0"):
        if not _ms(created):
            continue
        case.db.execute("insert into events(ts,kind,category,title,detail,conv_id,ref,source) values(?,?,?,?,?,?,?,?)",
                        (created, "conversation_created", "Conversations", "Conversation created" + (f": {title}" if title else ""),
                         cid, cid, cid, "databases/arroyo.db:conversation.creation_timestamp"))
        st["conversations"] += 1
    case.commit()
    ctx.log(f"timeline: {dict(st)}")
    return dict(st)
