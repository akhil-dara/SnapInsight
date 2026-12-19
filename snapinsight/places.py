"""Places: every coordinate in a case grouped into places, named from the evidence, and exported.

Grouping: points within `radius_m` of a place's centre join it (one pass, grid-indexed, so 100 000
points take well under a second). Naming never invents: a place opened on Snap Map names the points
around it (DATA, within 300 m); an area the owner viewed on Snap Map, whose name the map cache
holds, gives "near <area>" (INFER, within 5 km). Anything else stays unnamed with its coordinates.
Exports: KML 2.2 (Google Earth, Google My Maps, QGIS), GeoJSON (RFC 7946, longitude first), CSV.
"""
import csv
import html
import io
import json
import math
from collections import Counter
from typing import Dict, Iterable, List, Optional, Sequence
from xml.sax.saxutils import escape

EARTH_M = 6_371_008.8
NAME_DATA_M = 300          # a place opened on Snap Map names points this close
NAME_AREA_M = 5_000        # a viewed map area names points this close, as "near ..."


def distance_m(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * EARTH_M * math.asin(min(1.0, math.sqrt(h)))


def _valid(p) -> bool:
    lat, lon = p.get("lat"), p.get("lon")
    return isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and abs(lat) <= 90 and abs(lon) <= 180 \
        and not (lat == 0 and lon == 0)


def cluster(points: Iterable[Dict], radius_m: float = 200, gazetteer=None) -> List[Dict]:
    pts = [p for p in points if _valid(p)]
    cell = radius_m / 111_320.0                      # degrees of latitude per grid cell
    grid: Dict[tuple, List[int]] = {}
    places: List[Dict] = []
    for p in sorted(pts, key=lambda x: (x.get("ts") or 0)):
        key = (int(p["lat"] // cell), int(p["lon"] // (cell / max(0.1, math.cos(math.radians(p["lat"]))))))
        best, best_d = None, radius_m
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for i in grid.get((key[0] + dy, key[1] + dx), ()):
                    d = distance_m((p["lat"], p["lon"]), (places[i]["lat"], places[i]["lon"]))
                    if d <= best_d:
                        best, best_d = i, d
        if best is None:
            places.append({"lat": p["lat"], "lon": p["lon"], "n": 0, "point_ids": [], "kinds": Counter(),
                           "first_ts": None, "last_ts": None, "_named": []})
            best = len(places) - 1
            grid.setdefault(key, []).append(best)
        pl = places[best]
        pl["n"] += 1
        pl["lat"] += (p["lat"] - pl["lat"]) / pl["n"]
        pl["lon"] += (p["lon"] - pl["lon"]) / pl["n"]
        pl["point_ids"].append(p.get("id"))
        pl["kinds"][p.get("kind") or "unknown"] += 1
        ts = p.get("ts")
        if ts:
            pl["first_ts"] = ts if pl["first_ts"] is None else min(pl["first_ts"], ts)
            pl["last_ts"] = ts if pl["last_ts"] is None else max(pl["last_ts"], ts)
    _name(places, [p for p in pts if p.get("place")], gazetteer)
    for i, pl in enumerate(sorted(places, key=lambda x: (-x["n"], x["first_ts"] or 0)), start=1):
        pl["id"] = i
        pl["kinds"] = dict(pl["kinds"])
        pl.pop("_named", None)
    return sorted(places, key=lambda x: x["id"])


def _name(places: List[Dict], named: Sequence[Dict], gazetteer=None) -> None:
    """Name each place: a place opened on Snap Map (DATA), else the nearest town in the offline GeoNames list,
    else an area viewed on Snap Map (both INFER). The Snap Map area is kept as `area` either way."""
    for pl in places:
        pl.update({"name": None, "name_basis": None, "name_from": None, "name_distance_m": None, "area": None})
        exact = area = None
        for q in named:
            d = distance_m((pl["lat"], pl["lon"]), (q["lat"], q["lon"]))
            if (q.get("kind") or "") != "map area viewed":
                if d <= NAME_DATA_M and (exact is None or d < exact[0]):
                    exact = (d, q)
            elif d <= NAME_AREA_M and (area is None or d < area[0]):
                area = (d, q)
        if area:
            pl["area"] = area[1]["place"]
        hit = gazetteer.nearest(pl["lat"], pl["lon"]) if (gazetteer is not None and not exact) else None
        if exact:
            d, q = exact
            pl.update(name=q["place"], name_basis="DATA", name_distance_m=round(d),
                      name_from=f"a place opened on Snap Map ({q.get('source') or ''})")
        elif hit:
            how = (f"inside the area of {hit['name']} in the offline GeoNames list ({hit['distance_m']:,} m from its listed centre)"
                   if hit.get("city") else f"the nearest town in the offline GeoNames list, {hit['distance_m']:,} m away")
            if hit.get("locality"):
                how += f"; nearest listed locality {hit['locality']['name']}, {hit['locality']['distance_m']:,} m"
            pl.update(name=f"near {hit['label']}", name_basis="INFER", name_distance_m=hit["distance_m"], name_from=how)
        elif area:
            d, q = area
            pl.update(name=f"near {q['place']}", name_basis="INFER", name_distance_m=round(d),
                      name_from=f"an area viewed on Snap Map ({q.get('source') or ''})")


def _place_of(points: Sequence[Dict], places: Sequence[Dict]) -> Dict:
    return {pid: pl for pl in places for pid in pl["point_ids"]}


def _iso(ms: Optional[int]) -> str:
    if not ms:
        return ""
    import datetime as dt
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _title(p: Dict) -> str:
    return (p.get("place") or p.get("kind") or "point") + (f" · {_iso(p.get('ts'))[:16].replace('T', ' ')}" if p.get("ts") else "")


def _text(s: str) -> str:
    """Google Earth renders a <description> as HTML: escape for HTML, then for XML, so evidence text is shown, not run."""
    return escape(html.escape(s or "", quote=True))


def to_kml(points: Sequence[Dict], places: Sequence[Dict], title: str = "SnapInsight places", track: bool = False) -> str:
    pts = [p for p in points if _valid(p)]
    by = _place_of(pts, places)
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<kml xmlns="http://www.opengis.net/kml/2.2">', "<Document>",
           f"<name>{escape(title)}</name>",
           "<description>Exported by SnapInsight. Times are UTC. Each point names the evidence record it comes from.</description>",
           "<Folder><name>Places</name>"]
    for pl in places:
        desc = (f"{pl['n']} point(s); first {_iso(pl['first_ts'])} last {_iso(pl['last_ts'])}; "
                + ", ".join(f"{k}: {v}" for k, v in sorted(pl["kinds"].items()))
                + (f"; name from {pl['name_from']} [{pl['name_basis']}]" if pl.get("name") else ""))
        out.append(f"<Placemark><name>{escape(pl.get('name') or 'Place %d' % pl['id'])}</name>"
                   f"<description>{_text(desc)}</description>"
                   f"<Point><coordinates>{pl['lon']:.7f},{pl['lat']:.7f},0</coordinates></Point></Placemark>")
    out.append("</Folder>")
    for kind in sorted({p.get("kind") or "unknown" for p in pts}):
        out.append(f"<Folder><name>{escape(kind)}</name>")
        for p in (x for x in pts if (x.get("kind") or "unknown") == kind):
            pl = by.get(p.get("id"))
            desc = "; ".join(x for x in (p.get("ref"), p.get("label") and f"whose: {p['label']}",
                                         p.get("accuracy") and f"accuracy {p['accuracy']} m", p.get("confidence") and f"confidence: {p['confidence']}",
                                         pl and f"place {pl['id']}" + (f" ({pl['name']})" if pl.get("name") else ""),
                                         f"source: {p.get('source') or ''}") if x)
            ts = f"<TimeStamp><when>{_iso(p['ts'])}</when></TimeStamp>" if p.get("ts") else ""
            out.append(f"<Placemark><name>{escape(_title(p))}</name>{ts}<description>{_text(desc)}</description>"
                       f"<Point><coordinates>{p['lon']:.7f},{p['lat']:.7f},0</coordinates></Point></Placemark>")
        out.append("</Folder>")
    if track:
        line = [p for p in sorted(pts, key=lambda x: x.get("ts") or 0) if p.get("ts")]
        if len(line) >= 2:
            out.append("<Placemark><name>Path in time order</name><description>Straight lines between known positions; "
                       "the route actually taken between them is not known.</description><LineString><tessellate>1</tessellate>"
                       "<coordinates>" + " ".join(f"{p['lon']:.7f},{p['lat']:.7f},0" for p in line) + "</coordinates></LineString></Placemark>")
    out += ["</Document>", "</kml>"]
    return "\n".join(out)


FIELDS = ["time_utc", "latitude", "longitude", "accuracy_m", "kind", "whose", "what", "confidence", "place_id", "place", "place_basis",
          "snap_map_area", "source"]


def _row(p: Dict, pl: Optional[Dict]) -> Dict:
    return {"time_utc": _iso(p.get("ts")), "latitude": p["lat"], "longitude": p["lon"], "accuracy_m": p.get("accuracy"),
            "kind": p.get("kind"), "whose": p.get("label"), "what": p.get("ref"), "confidence": p.get("confidence"),
            "place_id": pl["id"] if pl else None, "place": (pl or {}).get("name") or p.get("place"),
            "place_basis": (pl or {}).get("name_basis"), "snap_map_area": (pl or {}).get("area"), "source": p.get("source")}


def to_geojson(points: Sequence[Dict], places: Sequence[Dict]) -> str:
    pts = [p for p in points if _valid(p)]
    by = _place_of(pts, places)
    feats = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [p["lon"], p["lat"]]},
              "properties": _row(p, by.get(p.get("id")))} for p in pts]
    return json.dumps({"type": "FeatureCollection", "features": feats}, ensure_ascii=False, indent=1)


def _cell(v):
    """A text cell a spreadsheet would read as a formula (=, +, -, @, tab, CR first) is prefixed with an apostrophe."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def to_csv(points: Sequence[Dict], places: Sequence[Dict]) -> str:
    pts = [p for p in points if _valid(p)]
    by = _place_of(pts, places)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS)
    w.writeheader()
    for p in pts:
        w.writerow({k: _cell(v) for k, v in _row(p, by.get(p.get("id"))).items()})
    return buf.getvalue()


# ---------------------------------------------------------------------------------------------- together
OWNER_KINDS = {"memory", "own capture", "device last location", "device (lens feed request)"}   # where the owner's own phone was
TOGETHER_WINDOW_MS = 3 * 3_600_000
_SENDER = __import__("re").compile(r"snap sender \(([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\)")


def _who(p: Dict) -> Optional[str]:
    """Whose position a point is: 'owner', a sender's user id, or None (a viewed map area, an unknown sender)."""
    if (p.get("kind") or "") in OWNER_KINDS:
        return "owner"
    if (p.get("kind") or "").startswith("received snap"):
        m = _SENDER.search(p.get("label") or "")
        return m.group(1) if m else None
    return None


def together(points: Sequence[Dict], places: Sequence[Dict], window_ms: int = TOGETHER_WINDOW_MS) -> List[Dict]:
    """Times two or more people were at the same place: their positions (the owner's own captures, and the capture
    positions of snaps they sent) fall in one place within `window_ms` of each other. Basis INFER: a capture position
    says where a person's phone was when they took that picture."""
    by_id = {p.get("id"): p for p in points}
    out = []
    for pl in places:
        pres = sorted(((by_id[i]["ts"], _who(by_id[i]), i) for i in pl["point_ids"]
                       if i in by_id and by_id[i].get("ts") and _who(by_id[i])), key=lambda x: x[0])
        k = 0
        while k < len(pres):
            group, j = [pres[k]], k + 1
            while j < len(pres) and pres[j][0] - group[-1][0] <= window_ms:
                group.append(pres[j])
                j += 1
            who = {w for _, w, _ in group}
            if len(who) >= 2:
                people = [{"who": w, "points": sum(1 for _, x, _ in group if x == w)} for w in sorted(who, key=lambda x: (x != "owner", x))]
                out.append({"place_id": pl["id"], "place": pl.get("name"), "lat": pl["lat"], "lon": pl["lon"],
                            "start": group[0][0], "end": group[-1][0], "people": people,
                            "point_ids": [i for _, _, i in group], "basis": "INFER",
                            "why": "Their positions fall in the same place within "
                                   f"{window_ms // 3_600_000} hours of each other: the owner's own captures and the capture "
                                   "positions of snaps each sender took."})
            k = j
    return sorted(out, key=lambda g: g["start"], reverse=True)


def movements(points: Sequence[Dict], places: Sequence[Dict], who: str) -> List[Dict]:
    """Every known position of one person ('owner' or a user id), oldest first, each with its place."""
    by = _place_of(points, places)
    out = []
    for p in points:
        if _valid(p) and _who(p) == who:
            pl = by.get(p.get("id")) or {}
            out.append(dict(p, place_id=pl.get("id"), place_name=pl.get("name"), place_basis=pl.get("name_basis")))
    return sorted(out, key=lambda x: (x.get("ts") or 0, x.get("id") or 0))


# ---------------------------------------------------------------------------------------------- venue labels
def venue_visits(rows: Sequence[Dict], owner_id: Optional[str]) -> List[Dict]:
    """Snaps that carry a venue filter or place sticker. The label is stored with the snap (DATA); Snapchat offers a
    venue's filter to people at that venue, so the label puts the sender there when they made the snap (INFER)."""
    out = []
    last = {}                                   # one snap sent to many chats at once is one visit
    for r in sorted(rows, key=lambda r: (r.get("created_ts") or 0, r.get("id") or 0)):
        for p in r.get("place_stickers") or []:
            if not p.get("name"):
                continue
            sender = r.get("sender_id")
            who = "owner" if owner_id and sender == owner_id else sender
            key = (who, p.get("place_ref") or p["name"])
            prev = last.get(key)
            if prev and r.get("created_ts") and prev["ts"] and r["created_ts"] - prev["ts"] <= 2000:
                prev["sent_to"] += 1
                prev["message_ids"].append(r.get("id"))
                continue
            v = {"who": who, "ts": r.get("created_ts"), "name": p["name"], "place_ref": p.get("place_ref"),
                 "message_id": r.get("id"), "message_ids": [r.get("id")], "sent_to": 1, "conv_id": r.get("conv_id"),
                 "recovery_status": r.get("recovery_status"), "source": r.get("source"),
                 "basis": "DATA", "presence_basis": "INFER", "kind": "venue label on a snap"}
            last[key] = v
            out.append(v)
    return sorted(out, key=lambda v: (v["ts"] or 0, v["message_id"] or 0))


def venue_together(visits: Sequence[Dict], window_ms: int = TOGETHER_WINDOW_MS) -> List[Dict]:
    """Two or more people using the same venue's label within `window_ms`: at that venue together (INFER)."""
    by: Dict[str, List[Dict]] = {}
    for v in visits:
        if v.get("who") and v.get("ts"):
            by.setdefault(v.get("place_ref") or v["name"], []).append(v)
    out = []
    for key, vs in by.items():
        vs.sort(key=lambda v: v["ts"])
        k = 0
        while k < len(vs):
            group, j = [vs[k]], k + 1
            while j < len(vs) and vs[j]["ts"] - group[-1]["ts"] <= window_ms:
                group.append(vs[j])
                j += 1
            who = {v["who"] for v in group}
            if len(who) >= 2:
                out.append({"place": group[0]["name"], "place_ref": key, "start": group[0]["ts"], "end": group[-1]["ts"],
                            "people": [{"who": w, "points": sum(1 for v in group if v["who"] == w)} for w in sorted(who, key=lambda x: (x != "owner", x))],
                            "message_ids": [v["message_id"] for v in group], "basis": "INFER",
                            "why": f"Each of them sent a snap carrying the label of {group[0]['name']} within "
                                   f"{window_ms // 3_600_000} hours of each other; Snapchat offers a venue's label to people at the venue."})
            k = j
    return sorted(out, key=lambda g: g["start"], reverse=True)
