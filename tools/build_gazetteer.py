"""Build SnapInsight's offline place list from the GeoNames dump.

    python tools/build_gazetteer.py <cities1000.zip> <admin1CodesASCII.txt> [out.tsv.gz]

Source: https://download.geonames.org/export/dump/ (cities1000.zip: every populated place, and section of
one, with 1,000 or more people; admin1CodesASCII.txt: state and province names). GeoNames data is
licensed CC BY 4.0. The output keeps one line per place: name, latitude, longitude, feature code,
country code, state, population; tab-separated, gzip-compressed, sorted by latitude.
"""
import gzip
import io
import os
import sys
import zipfile

DEFAULT_OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "snapinsight", "data",
                           "places_geonames.tsv.gz")


def build(cities_zip: str, admin1_txt: str, out: str = DEFAULT_OUT) -> int:
    admin1 = {}
    for line in open(admin1_txt, encoding="utf-8"):
        parts = line.rstrip("\n").split("\t")
        if len(parts) >= 2:
            admin1[parts[0]] = parts[1]
    rows = []
    with zipfile.ZipFile(cities_zip) as z:
        name = next(n for n in z.namelist() if n.endswith(".txt"))
        for line in io.TextIOWrapper(z.open(name), encoding="utf-8"):
            f = line.rstrip("\n").split("\t")
            if len(f) < 15 or f[6] != "P":
                continue
            try:
                lat, lon = round(float(f[4]), 5), round(float(f[5]), 5)
            except ValueError:
                continue
            clean = lambda s: s.replace("\t", " ").strip()
            rows.append((lat, clean(f[1]), lon, f[7], f[8], clean(admin1.get(f"{f[8]}.{f[10]}", "")), f[14] or "0"))
    rows.sort()
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with gzip.open(out, "wt", encoding="utf-8", compresslevel=9) as fh:
        for lat, nm, lon, code, cc, st, pop in rows:
            fh.write(f"{nm}\t{lat}\t{lon}\t{code}\t{cc}\t{st}\t{pop}\n")
    return len(rows)


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) < 2:
        sys.exit(__doc__)
    print(build(*a[:3]), "places written")
