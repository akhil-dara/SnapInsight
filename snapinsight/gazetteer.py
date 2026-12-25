"""Offline place names: the nearest town or neighbourhood in the bundled GeoNames list.

The list (snapinsight/data/places_geonames.tsv.gz, built by tools/build_gazetteer.py) ships with the
tool, so naming a coordinate never contacts a server. GeoNames data, CC BY 4.0, www.geonames.org.
A name found this way is an inference: it says which listed town is closest, not where the phone was
in any finer sense.
"""
import bisect
import gzip
import math
import os
import re
from typing import Dict, List, Optional, Tuple

BUNDLED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "places_geonames.tsv.gz")
CELL = 0.25                      # degrees; 3 x 3 cells always cover MAX_M
MAX_M = 20_000                   # farther than this from any listed town: no name


METRES = 6_371_008.8 * math.pi / 180      # one degree of latitude


class Gazetteer:
    """The file holds one line per place, sorted by latitude.  Reading all 170,000 lines out takes seconds on a slow
    computer and a case touches a few towns, so only the strips of the world that are asked for are read out."""

    def __init__(self, path: str = BUNDLED):
        self.path = path
        self._lines: Optional[List[str]] = None
        self._strips: Dict[int, Dict[int, List[tuple]]] = {}
        self._known: Dict[tuple, Optional[Dict]] = {}
        self._names: Optional[Dict[str, str]] = None

    def _load(self) -> List[str]:
        if self._lines is None:
            with gzip.open(self.path, "rb") as fh:
                self._lines = [x for x in fh.read().decode("utf-8").split("\n") if x.count("\t") >= 6]
        return self._lines

    def _strip(self, ky: int) -> Dict[int, List[tuple]]:
        """The places between two latitudes, by column."""
        got = self._strips.get(ky)
        if got is None:
            lines, got = self._load(), {}
            lat = lambda line: float(line.split("\t", 2)[1])
            for line in lines[bisect.bisect_left(lines, ky * CELL, key=lat):bisect.bisect_left(lines, (ky + 1) * CELL, key=lat)]:
                row = _place(line)
                got.setdefault(math.floor(row[1] / CELL), []).append(row)
            self._strips[ky] = got
        return got

    def nearest(self, lat: float, lon: float, max_m: float = MAX_M) -> Optional[Dict]:
        """The name for a point. A listed place is a single point (a city's centre), so a big city is taken to
        cover a radius that grows with its population (city_reach_m); a point inside one or more such radii is
        named after the biggest of those cities, with the nearest listed locality in front when it is within
        LOCALITY_M. Otherwise the nearest listed place within max_m names it."""
        key = (lat, lon, max_m)
        if key not in self._known:                       # many records were made at the same spot
            if len(self._known) > 50_000:
                self._known.clear()
            self._known[key] = self._nearest(lat, lon, max_m)
        got = self._known[key]
        return dict(got) if got else None

    def _nearest(self, lat: float, lon: float, max_m: float) -> Optional[Dict]:
        ky, kx = math.floor(lat / CELL), math.floor(lon / CELL)
        near, near_d, city, city_pop = None, max_m, None, 0
        la1, lo1 = math.radians(lat), math.radians(lon)
        cos1 = math.cos(la1)
        for dy in (-1, 0, 1):
            strip = self._strip(ky + dy)
            for dx in (-1, 0, 1):
                for row in strip.get(kx + dx, ()):
                    reach = city_reach_m(row[6]) if row[6] >= CITY_POP and row[6] > city_pop else 0
                    if abs(row[0] - lat) * METRES > max(near_d, reach) + 1:
                        continue                         # too far north or south already
                    la2 = math.radians(row[0])
                    h = math.sin((la2 - la1) / 2) ** 2 + cos1 * math.cos(la2) * math.sin((math.radians(row[1]) - lo1) / 2) ** 2
                    d = 2 * 6_371_008.8 * math.asin(min(1.0, math.sqrt(h)))
                    if d <= near_d:
                        near, near_d = row, d
                    if reach and d <= reach:
                        city, city_pop, city_d = row, row[6], d
        if near is None and city is None:
            return None
        pick, pick_d = (city, city_d) if city else (near, near_d)
        plat, plon, name, code, cc, state, pop = pick
        loc = None
        if city and near is not None and near is not city:
            loc = {"name": near[2], "distance_m": round(near_d)}
        label = ", ".join(x for x in (loc["name"] if loc and loc["distance_m"] <= LOCALITY_M else "", name, state, cc) if x)
        return {"name": name, "state": state, "cc": cc, "code": code, "population": pop, "lat": plat, "lon": plon,
                "label": label, "distance_m": round(pick_d), "locality": loc, "city": bool(city)}

    def find_in_text(self, text: str, min_len: int = 5) -> Optional[Dict]:
        """A listed place whose name appears as whole words in the text (for example a venue label 'Harbour Hotel
        Northport, Riverside'); the most populous such place. Names shorter than `min_len` letters never match on their own."""
        if self._names is None:
            pops, names = {}, {}
            for line in self._load():
                k, pop = line[:line.index("\t")].lower(), int(line[line.rindex("\t") + 1:] or 0)
                if len(k) >= min_len and pop > pops.get(k, -1):
                    pops[k], names[k] = pop, line
            self._names = names
        words = re.findall(r"[^\W\d_]+", text or "")
        best = None
        for n in (3, 2, 1):
            for i in range(len(words) - n + 1):
                line = self._names.get(" ".join(words[i:i + n]).lower())
                row = line and _place(line)
                if row and (best is None or row[6] > best[6]):
                    best = row
        if best is None:
            return None
        plat, plon, name, code, cc, state, pop = best
        return {"name": name, "state": state, "cc": cc, "code": code, "population": pop, "lat": plat, "lon": plon,
                "label": ", ".join(x for x in (name, state, cc) if x)}


def _place(line: str) -> tuple:
    f = line.split("\t")
    return float(f[1]), float(f[2]), f[0], f[3], f[4], f[5], int(f[6] or 0)


CITY_POP = 100_000               # a place this big is treated as an area, not a point
LOCALITY_M = 2_500               # a locality this close is named in front of its city


def city_reach_m(pop: int) -> float:
    """How far from its listed centre a city still counts as 'this city': about 18 km for 12 million people,
    13 km for 7 million, never under 5 km."""
    return max(5_000.0, 5.0 * math.sqrt(pop))


_default: Optional[Gazetteer] = None


def default() -> Optional[Gazetteer]:
    """The bundled list, or None when this copy of the tool has none."""
    global _default
    if _default is None and os.path.exists(BUNDLED):
        _default = Gazetteer(BUNDLED)
    return _default
