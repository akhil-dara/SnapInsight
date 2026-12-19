"""A tiny offline place list for tests (the same format tools/build_gazetteer.py writes)."""
import gzip
import os
import tempfile

ROWS = [("Hyderabad", 17.38405, 78.45636, "PPLA", "IN", "Telangana", 6993262),
        ("Vijayawada", 16.50745, 80.64660, "PPL", "IN", "Andhra Pradesh", 1048240),
        ("Ghat", 25.1, 82.5, "PPL", "IN", "Uttar Pradesh", 1200)]       # a short common word must not match by itself


def small_gazetteer():
    from snapinsight.gazetteer import Gazetteer
    p = os.path.join(tempfile.mkdtemp(), "g.tsv.gz")
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        for r in ROWS:
            fh.write("\t".join(str(x) for x in r) + "\n")
    return Gazetteer(p)
