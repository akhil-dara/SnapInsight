"""Offline place names: the nearest town or neighbourhood in the bundled GeoNames list.

The list (snapinsight/data/places_geonames.tsv.gz, built by tools/build_gazetteer.py) ships with the
tool, so naming a coordinate never contacts a server. GeoNames data, CC BY 4.0, www.geonames.org.
A name found this way is an inference: it says which listed town is closest, not where the phone was
in any finer sense.
"""
import gzip
import math
import os
from typing import Dict, List, Optional, Tuple

BUNDLED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "places_geonames.tsv.gz")
CELL = 0.25                      # degrees; 3 x 3 cells always cover MAX_M
MAX_M = 20_000                   # farther than this from any listed town: no name


def _dist(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6_371_008.8 * math.asin(min(1.0, math.sqrt(h)))


class Gazetteer:
    def __init__(self, path: str = BUNDLED):
        self.path = path
        self._grid: Optional[Dict[Tuple[int, int], List[tuple]]] = None

    def _load(self):
        grid: Dict[Tuple[int, int], List[tuple]] = {}
        with gzip.open(self.path, "rt", encoding="utf-8") as fh:
            for line in fh:
                f = line.rstrip("\n").split("\t")
                if len(f) < 7:
                    continue
                lat, lon = float(f[1]), float(f[2])
                grid.setdefault((math.floor(lat / CELL), math.floor(lon / CELL)), []).append((lat, lon, f[0], f[3], f[4], f[5], int(f[6] or 0)))
        self._grid = grid

    def nearest(self, lat: float, lon: float, max_m: float = MAX_M) -> Optional[Dict]:
        """The name for a point. A listed place is a single point (a city's centre), so a big city is taken to
        cover a radius that grows with its population (city_reach_m); a point inside one or more such radii is
        named after the biggest of those cities, with the nearest listed locality in front when it is within
        LOCALITY_M. Otherwise the nearest listed place within max_m names it."""
        if self._grid is None:
            self._load()
        ky, kx = math.floor(lat / CELL), math.floor(lon / CELL)
        near, near_d, city, city_pop = None, max_m, None, 0
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for row in self._grid.get((ky + dy, kx + dx), ()):
                    d = _dist((lat, lon), row[:2])
                    if d <= near_d:
                        near, near_d = row, d
                    if row[6] >= CITY_POP and d <= city_reach_m(row[6]) and row[6] > city_pop:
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
        """A listed place whose name appears as whole words in the text (for example a venue label 'Vivanta Hyderabad,
        Begumpet'); the most populous such place. Names shorter than `min_len` letters never match on their own."""
        import re as _re
        if self._grid is None:
            self._load()
        if getattr(self, "_names", None) is None:
            self._names = {}
            for rows in self._grid.values():
                for row in rows:
                    k = row[2].lower()
                    if len(k) >= min_len and (k not in self._names or row[6] > self._names[k][6]):
                        self._names[k] = row
        words = _re.findall(r"[^\W\d_]+", text or "")
        best = None
        for n in (3, 2, 1):
            for i in range(len(words) - n + 1):
                row = self._names.get(" ".join(words[i:i + n]).lower())
                if row and (best is None or row[6] > best[6]):
                    best = row
        if best is None:
            return None
        plat, plon, name, code, cc, state, pop = best
        return {"name": name, "state": state, "cc": cc, "code": code, "population": pop, "lat": plat, "lon": plon,
                "label": ", ".join(x for x in (name, state, cc) if x)}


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
