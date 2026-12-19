"""Snap Map and every coordinate in the extraction.

Sources (via ext/stories_map_location.py, each verified on the reference data):
memories capture points, coordinates inside received snaps (message_content
4.4.11.25.3/.4, valid on 236/236 snaps), carved snaps, creative-tools feed
requests, MixerLocationStore.proto (last device location), Snap Map tile and
viewport cache (areas viewed, NOT device position), ghost-mode settings.
"""
from __future__ import annotations

import datetime as dt
from collections import Counter
from typing import Dict

from .ext import stories_map_location as sml
from . import skip_note

TABLES = [
    ("map_tiles", "Snap Map tiles viewed", "Snap Map", "Map tiles cached by Snap Map with bounding boxes and access/expiry times: areas the user looked at."),
    ("map_viewports", "Snap Map viewports", "Snap Map", "Map view centres and named localities (areas viewed, not device position)."),
    ("map_place_profiles", "Places opened on Snap Map", "Snap Map", "Place profiles opened from the map."),
    ("location_settings", "Location sharing settings", "Snap Map", "Ghost mode (with expiry), sharing audience, allow/deny lists, live-location sessions."),
]


def _ms(v):
    if isinstance(v, (int, float)) and v > 1e9:
        return int(v) if v > 1e11 else int(v * 1000)
    if isinstance(v, str) and v[:2] in ("19", "20"):
        try:
            return int(dt.datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            return None
    return None


def short_kind(k: str) -> str:
    k = (k or "").lower()
    if "memories" in k:
        return "memory"
    if "carved" in k:
        return "received snap (recovered)"
    if "received snap" in k:
        return "received snap"
    if "viewport" in k or "viewed" in k:
        return "map area viewed"
    if "last-known" in k:
        return "device last location"
    if "creative-tools" in k:
        return "device (lens feed request)"
    if "place profile" in k:
        return "place opened"
    if "media package" in k:
        return "own capture"
    return k[:40] or "other"


def parse(ctx) -> Dict:
    case, st = ctx.case, Counter()
    sml.OWNER_ID = ctx.owner_id
    for name, title, cat, desc in TABLES:
        try:
            rows = [r for r in getattr(sml, name)(ctx.root) if r.get("_source") != "ERROR"]
        except Exception as e:
            ctx.log(skip_note("location", name, e))
            continue
        case.add_artifact(name, title, cat, rows, desc, "see _source per row", "DATA")
        st[name] = len(rows)
    try:
        locs = sml.locations(ctx.root)
    except Exception as e:
        ctx.log(f"location: locations failed: {e}")
        locs = []
    for err in list(getattr(sml, "LOCATION_ERRORS", [])):   # sources locations() skipped; the rest are kept
        ctx.log(f"location: source skipped: {err}")
    case.db.execute("delete from locations")
    case.db.execute("delete from events where kind='location'")
    for r in locs:
        lat, lon = r.get("lat"), r.get("lon")
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            continue
        ts = _ms(r.get("timestamp"))
        kind = short_kind(r.get("location_kind"))
        case.db.execute("insert into locations(ts,lat,lon,accuracy,kind,label,ref,confidence,source,place) values(?,?,?,?,?,?,?,?,?,?)",
                        (ts, lat, lon, r.get("accuracy_m"), kind, r.get("whose_location"), r.get("location_kind"),
                         r.get("confidence"), r.get("_source"), r.get("name") or r.get("locality") or None))
        if ts and kind != "memory":
            case.db.execute("insert into events(ts,kind,category,title,detail,source) values(?,?,?,?,?,?)",
                            (ts, "location", "Locations", kind.capitalize(), f"{lat:.5f}, {lon:.5f} · {r.get('whose_location') or ''}",
                             r.get("_source")))
        st["loc_" + kind] += 1
    case.commit()
    ctx.log(f"location: {dict(st)}")
    return dict(st)
