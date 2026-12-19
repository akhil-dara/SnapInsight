"""Notifications, usage telemetry (RTUS/Blizzard), startup journal, settings, web data.

Wraps the verified extractor in ext/device_telemetry.py:
each extractor returns list[dict] with a `_source` provenance field.
"""
from __future__ import annotations

import datetime as dt
from collections import Counter
from typing import Dict

from .ext import device_telemetry as dtm
from . import skip_note

TABLES = [
    ("notifications", "Notifications", "Activity", "Push notifications shown on the device, with sender, conversation and whether the referenced message still exists."),
    ("rtus_events", "RTUS usage events", "Activity", "On-device analytics cache (stories, Discover, lenses, snap views); event and field names mapped from the APK."),
    ("blizzard_queue", "Unsent analytics queue", "Activity", "Last analytics batch waiting to upload: the final activity in the image."),
    ("startup_journal", "App start / crash / kill journal", "Activity", "Startups, crashes, ANRs, system kills and user force-stops, with derived boot times."),
    ("turn_events", "Conversation turn events", "Activity", "One event per type (message or view, sent or received) per conversation turn, used to rank contacts. Not necessarily the latest message. Names conversations that no longer exist in the message database."),
    ("sendto_timestamps", "Send-to timestamps", "Activity", "Last snap/chat sent, viewed and received per conversation."),
    ("settings", "Settings (all sources)", "Settings", "Preferences from core.db, shared prefs and other stores; credentials masked."),
    ("permissions", "Permission history", "Settings", "Permissions asked, granted or denied, with times."),
    ("search_index", "Memories search index", "Settings", "Local search index (labels, places, captions) for memories."),
    ("lens_usage", "Lens usage", "Settings", "Lens impressions, favorites and usage."),
    ("screenshop_scan", "Camera-roll shopping scan", "Settings", "Camera-roll items scanned on-device for shoppable products."),
    ("webview_cookies", "WebView cookies", "Web", "In-app browser cookies (values masked)."),
    ("webview_profiles", "WebView profiles", "Web", "Per-Web-Lens browser profiles and local storage."),
    ("scheduled_jobs", "Scheduled background jobs", "Settings", "Durable jobs and WorkManager specs."),
    ("uploads", "Uploads", "Activity", "Upload state records."),
    ("misc_files", "Other app files", "Settings", "Characterised miscellaneous app files."),
]


def _ms(v):
    if isinstance(v, (int, float)):
        return int(v) if v > 1e11 else int(v * 1000)
    if isinstance(v, str) and v[:2] in ("19", "20"):
        try:
            return int(dt.datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            return None
    return None


def parse(ctx) -> Dict:
    case, st = ctx.case, Counter()
    case.db.execute("delete from events where kind like 'telemetry:%'")
    for name, title, cat, desc in TABLES:
        fn = dtm.EXTRACTORS.get(name)
        try:
            rows = fn(ctx.root) if fn else []
        except Exception as e:
            ctx.log(skip_note("activity", name, e))
            continue
        case.add_artifact(name, title, cat, rows, desc, "see _source per row", "DATA")
        st[name] = len(rows)
    try:
        for r in dtm.EXTRACTORS["app_events"](ctx.root):
            ts = _ms(r.get("ts"))
            if ts:
                case.db.execute("insert into events(ts,kind,category,title,detail,source) values(?,?,?,?,?,?)",
                                (ts, "telemetry:" + str(r.get("source")), str(r.get("source")).split(":")[0].split(".")[0],
                                 r.get("event"), r.get("details"), r.get("_source")))
                st["timeline_events"] += 1
    except Exception as e:
        ctx.log(f"activity: app_events failed: {e}")
    case.commit()
    ctx.log(f"activity: {dict(st)}")
    return dict(st)
