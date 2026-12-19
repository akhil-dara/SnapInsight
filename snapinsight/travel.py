"""Time away from home, and the app and device history.

Away periods come from the owner's own located records (Memories, own captures, the device's lens and last-known
positions), never from snaps other people sent.  Home is the country with the most of those records; a period is a
run of records outside it, split when 21 days pass with no record.  The country of a point is the offline GeoNames
place nearest to it, so the period is an inference (INFER), as its place names are.

The app and device history comes from the user-agent string Snapchat stores with each Memory
("Snapchat/<version> (<model>; Android <release>#...)"), the app's own record of the version that wrote it (DATA).
Snapchat re-writes old Memories when it migrates them, so only Memories saved the day they were captured date a version."""
from __future__ import annotations

import re
from collections import Counter
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

UA_RX = re.compile(r"Snapchat/([\d.]+)\s*\(([^;)]*);\s*Android\s+([^#;)\s]+)")
SPLIT_GAP_MS = 21 * 86_400_000
OWN_KINDS = ("memory", "own capture", "device (lens feed request)", "device last location")

COUNTRIES = {
    "AE": "United Arab Emirates", "AF": "Afghanistan", "AR": "Argentina", "AT": "Austria", "AU": "Australia", "BD": "Bangladesh",
    "BE": "Belgium", "BG": "Bulgaria", "BH": "Bahrain", "BR": "Brazil", "BT": "Bhutan", "CA": "Canada", "CH": "Switzerland",
    "CL": "Chile", "CN": "China", "CO": "Colombia", "CZ": "Czechia", "DE": "Germany", "DK": "Denmark", "EG": "Egypt",
    "ES": "Spain", "FI": "Finland", "FR": "France", "GB": "United Kingdom", "GR": "Greece", "HK": "Hong Kong", "HU": "Hungary",
    "ID": "Indonesia", "IE": "Ireland", "IL": "Israel", "IN": "India", "IQ": "Iraq", "IR": "Iran", "IS": "Iceland", "IT": "Italy",
    "JO": "Jordan", "JP": "Japan", "KE": "Kenya", "KR": "South Korea", "KW": "Kuwait", "LK": "Sri Lanka", "MA": "Morocco",
    "MV": "Maldives", "MX": "Mexico", "MY": "Malaysia", "NG": "Nigeria", "NL": "Netherlands", "NO": "Norway", "NP": "Nepal",
    "NZ": "New Zealand", "OM": "Oman", "PE": "Peru", "PH": "Philippines", "PK": "Pakistan", "PL": "Poland", "PT": "Portugal",
    "QA": "Qatar", "RO": "Romania", "RU": "Russia", "SA": "Saudi Arabia", "SE": "Sweden", "SG": "Singapore", "TH": "Thailand",
    "TR": "Türkiye", "TW": "Taiwan", "UA": "Ukraine", "US": "United States", "VN": "Vietnam", "ZA": "South Africa",
}


def country_name(cc: Optional[str]) -> str:
    return COUNTRIES.get((cc or "").upper(), cc or "unknown")


def parse_user_agent(ua: Optional[str]) -> Optional[Dict[str, str]]:
    m = UA_RX.search(ua or "")
    if not m:
        return None
    return {"app": m.group(1), "model": m.group(2).strip(), "android": m.group(3)}


def device_history(rows: Iterable[Tuple[int, int, Optional[str]]]) -> List[Dict]:
    """Each (app version, Android release, model) the Memories record.  rows: (captured ms, saved ms, user agent).
    A version is dated only by Memories saved within a day of capture (made by that app); a Memory saved long after its
    capture was re-written by a later version (Snapchat does this when it migrates Memories), so it is counted under
    "resaved" and does not date the version."""
    acc: Dict[Tuple[str, str, str], Dict] = {}
    for cap, saved, ua in rows:
        p = parse_user_agent(ua)
        if not p or not cap:
            continue
        k = (p["app"], p["android"], p["model"])
        a = acc.setdefault(k, {**p, "first_ts": None, "last_ts": None, "count": 0, "resaved": 0})
        a["count"] += 1
        if saved and abs(saved - cap) > 86_400_000:
            a["resaved"] += 1
            continue
        a["first_ts"] = cap if a["first_ts"] is None else min(a["first_ts"], cap)
        a["last_ts"] = cap if a["last_ts"] is None else max(a["last_ts"], cap)
    vkey = lambda a: (tuple(int(x) for x in a["app"].split(".") if x.isdigit()), a["android"], a["model"])
    out = sorted(acc.values(), key=vkey)
    # Versions only go up: a version seen on Memories captured before an older version was last used carries Memories
    # it re-wrote, so its range is not when it was installed.
    for i, a in enumerate(out):
        older_last = max((b["last_ts"] or 0 for b in out[:i] if vkey(b)[0] < vkey(a)[0]), default=0)
        a["out_of_order"] = bool(a["first_ts"] and older_last and a["first_ts"] < older_last)
    return out


def away_periods(points: Sequence[Dict], home: Optional[str] = None) -> Dict:
    """points: dicts with ts, cc (country code), label (place name), tz (the record's own time zone, may be empty)."""
    pts = sorted((p for p in points if p.get("ts") and p.get("cc")), key=lambda p: p["ts"])
    if not pts:
        return {"home": home, "home_name": country_name(home) if home else None, "periods": []}
    home = home or Counter(p["cc"] for p in pts).most_common(1)[0][0]
    periods: List[List[Dict]] = []
    run: List[Dict] = []
    for p in pts:
        if p["cc"] == home:
            if run:
                periods.append(run)
                run = []
            continue
        if run and p["ts"] - run[-1]["ts"] > SPLIT_GAP_MS:
            periods.append(run)
            run = []
        run.append(p)
    if run:
        periods.append(run)
    out = []
    for r in periods:
        cc = Counter(p["cc"] for p in r)
        places = Counter(p["label"] for p in r if p.get("label"))
        out.append({"start": r[0]["ts"], "end": r[-1]["ts"], "records": len(r),
                    "days": max(1, round((r[-1]["ts"] - r[0]["ts"]) / 86_400_000) + 1),
                    "countries": [{"cc": c, "name": country_name(c), "records": n} for c, n in cc.most_common()],
                    "places": [{"label": lab, "records": n} for lab, n in places.most_common(8)],
                    "time_zones": sorted({p["tz"] for p in r if p.get("tz")})})
    return {"home": home, "home_name": country_name(home), "periods": out}
