"""A tiny offline place list for tests (the same format tools/build_gazetteer.py writes)."""
import gzip
import os
import tempfile

ROWS = [("Northport", -17.38, -21.54, "PPLA", "ZZ", "North Region", 6900000),       # invented towns in the open ocean
        ("Southbay", -16.51, -19.35, "PPL", "ZZ", "South Region", 1000000),
        ("Vale", 25.1, -40.5, "PPL", "ZZ", "East Region", 1200)]                  # a short common word must not match by itself


def small_gazetteer():
    from snapinsight.gazetteer import Gazetteer
    p = os.path.join(tempfile.mkdtemp(), "g.tsv.gz")
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        for r in ROWS:
            fh.write("\t".join(str(x) for x in r) + "\n")
    return Gazetteer(p)
