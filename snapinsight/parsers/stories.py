"""Stories, Discover and Spotlight (main.db, simple_db_helper.db).

Wraps the verified extractor ext/stories_map_location.py; every row carries `_source`.
"""
from __future__ import annotations

import datetime as dt
from collections import Counter
from typing import Dict

from .ext import stories_map_location as sml
from . import skip_note

TABLES = [
    ("stories", "Stories known to the device", "Stories", "Friend, own, group and public stories (main.db Story) with kind, owner and latest times."),
    ("story_snaps", "Story snaps", "Stories", "Individual story snaps with poster, caption, view and screenshot counters (main.db StorySnap)."),
    ("my_story_snaps", "My story snaps", "Stories", "Story snaps posted by the account owner."),
    ("story_notes", "Story notes", "Stories", "Viewer notes on stories."),
    ("snaps", "Story snap media references", "Stories", "Snap media ids, URLs and keys for stories (main.db Snap)."),
    ("story_post_targets", "Recent send-to / story destinations", "Stories", "Where the owner recently sent or posted snaps."),
    ("public_user_story_views", "Public stories viewed", "Discover & Spotlight", "Public profiles whose stories were viewed, with snap timestamps."),
    ("discover_views", "Discover / Spotlight views", "Discover & Spotlight", "What was watched, when, for how long, and whether fully viewed (PlaybackSnapView)."),
    ("carved_discover_views", "Recovered Discover views", "Discover & Spotlight", "Discover views recovered from deleted database space."),
    ("story_interactions", "Story interaction signals", "Discover & Spotlight", "Per-story engagement signals (views, favorites, hides, shares)."),
    ("story_preferences", "Story subscriptions & hides", "Discover & Spotlight", "Subscribed, hidden and notification-enabled stories."),
    ("spotlight_misc", "Spotlight state", "Discover & Spotlight", "Spotlight retained candidates, boosts and related state."),
    ("discover_story_snaps", "Discover story snaps", "Discover & Spotlight", "Discover content snaps cached on the device."),
    ("sqlite_freelist_stats", "simple_db_helper.db free space", "Discover & Spotlight", "Why the database is large: page and freelist statistics (deleted-data potential)."),
]
EVENT_COLS = {"discover_views": ("view_start_ms", "Discover view"), }


def _ms(v):
    if isinstance(v, (int, float)) and v > 1e9:
        return int(v) if v > 1e11 else int(v * 1000)
    if isinstance(v, str) and v[:2] in ("19", "20"):
        try:
            return int(dt.datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            return None
    return None


def parse(ctx) -> Dict:
    case, st = ctx.case, Counter()
    sml.OWNER_ID = ctx.owner_id
    case.db.execute("delete from events where kind in ('discover_view','story_posted')")
    for name, title, cat, desc in TABLES:
        fn = getattr(sml, name, None)
        try:
            rows = fn(ctx.root) if fn else []
        except Exception as e:
            ctx.log(skip_note("stories", name, e))
            continue
        rows = [r for r in rows if r.get("_source") != "ERROR"]
        if name in ("story_snaps", "my_story_snaps"):
            for r in rows:      # the time a post is shown under: newer versions store one; older ones only the snap's own time
                r["when"] = r.get("display_timestamp") or r.get("posted_timestamp") or r.get("snap_timestamp") or r.get("creation_timestamp")
        case.add_artifact(name, title, cat, rows, desc, "see _source per row", "DATA")
        st[name] = len(rows)
        if name == "my_story_snaps":
            for r in rows:
                ts = _ms(r.get("when"))
                if ts:
                    case.db.execute("insert into events(ts,kind,category,title,detail,ref,source) values(?,?,?,?,?,?,?)",
                                    (ts, "story_posted", "Stories", f"Posted to {r.get('story_display_name') or 'a story'}",
                                     " · ".join(str(x) for x in ((r.get("snap_media_type_name") or "").capitalize() or None, r.get("caption"),
                                                f"{r['friend_view_count']} views" if r.get("friend_view_count") else None) if x),
                                     r.get("snap_id"), r.get("_source")))
        if name in ("discover_views", "carved_discover_views"):
            for r in rows:
                ts = r.get("view_start_ms") or _ms(r.get("view_start"))
                if ts:
                    case.db.execute("insert into events(ts,kind,category,title,detail,source) values(?,?,?,?,?,?)",
                                    (ts, "discover_view", "Discover & Spotlight",
                                     f"Watched {r.get('type_name') or 'content'}" + (" (recovered)" if name.startswith("carved") else ""),
                                     " · ".join(str(x) for x in (r.get("title"), r.get("creator_display_name"),
                                                f"{(r.get('view_duration_ms') or 0) / 1000:.1f}s",
                                                "fully viewed" if r.get("fully_viewed") else None) if x),
                                     r.get("_source")))
    case.commit()
    ctx.log(f"stories: {dict(st)}")
    return dict(st)
