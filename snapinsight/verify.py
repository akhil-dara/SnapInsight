"""Re-hash the evidence folder and compare it with the intake manifest."""
from __future__ import annotations

import json
import os
import sqlite3

from .case import Case
from .evidence import hash_file, manifest_digest


def verify(case_path: str) -> bool:
    con = sqlite3.connect(f"file:{case_path}?mode=ro", uri=True)
    root = con.execute("select value from meta where key='evidence_root'").fetchone()[0]
    expected = dict(con.execute("select relpath, sha256 from evidence_files"))
    src = con.execute("select value from meta where key='evidence_source'").fetchone()
    seal = (con.execute("select value from meta where key='evidence_seal_sha256'").fetchone() or [None])[0]
    hashed = [r[0] for r in con.execute("select detail from custody where action='evidence-hashed' order by seq")]
    con.close()
    # The manifest lives in the case database, so it is only trusted when it still produces the seal that the
    # hash-chained custody log recorded at intake (the chain itself is checked against its anchor file below).
    logged_seals = []
    for d in hashed:
        try:
            logged_seals.append(json.loads(d).get("seal_sha256"))
        except (ValueError, AttributeError):
            pass
    now_seal = manifest_digest([{"relpath": r, "sha256": h} for r, h in expected.items()])
    seal_ok = bool(seal) and now_seal == seal and (not logged_seals or seal in logged_seals)
    c = Case(case_path)
    chain_ok = c.verify_custody()
    entries, head = c.custody_head()
    anchor = c.anchor_status()               # taken before the verification is logged: logging back-fills a missing anchor
    c.close()
    archive_ok = None
    archive_hashed = False
    if src and src[0]:
        info = json.loads(src[0])
        if os.path.isfile(info.get("archive", "")) and not info.get("sha256"):
            print(f"Source archive: {info['archive']}")
            print("  not hashed at intake (not chosen by the examiner); only the extracted working folder is checked")
        elif os.path.isfile(info.get("archive", "")):
            import time
            from .evidence import sha256_file
            print(f"Source archive: {info['archive']} ({os.path.getsize(info['archive']):,} bytes), re-hashing in full…", flush=True)
            t0, last = time.time(), [-10]

            def progress(done, total):
                pct = done * 100 // max(total, 1)
                if pct >= last[0] + 10 or done == total:
                    last[0] = pct
                    rate = done / max(time.time() - t0, 1e-6) / 1e6
                    print(f"  {pct}% ({rate:,.0f} MB/s)", flush=True)
            archive_ok = sha256_file(info["archive"], progress) == info.get("sha256")
            archive_hashed = True
            print("  SHA-256 " + ("matches the value recorded at intake" if archive_ok else "DIFFERS from the value recorded at intake"))
        else:
            print(f"Source archive: {info.get('archive')} is not reachable now; only the extracted working folder is checked")
    changed, missing, extra = [], [], []
    seen = set()
    for dp, _, fn in os.walk(root):
        for f in fn:
            full = os.path.join(dp, f)
            rel = os.path.relpath(full, root).replace("\\", "/")
            seen.add(rel)
            if rel not in expected:
                extra.append(rel)
                continue
            if hash_file(full)[0] != expected[rel]:
                changed.append(rel)
    missing = [r for r in expected if r not in seen]
    ok = not (changed or missing or extra) and archive_ok is not False and seal_ok and chain_ok
    print(f"Evidence root : {root}")
    print(f"Files expected: {len(expected)}  changed: {len(changed)}  missing: {len(missing)}  new: {len(extra)}")
    for label, lst in (("CHANGED", changed), ("MISSING", missing), ("NEW", extra)):
        for r in lst[:50]:
            print(f"  {label}: {r}")
    print("Intake seal   : " + ("matches the intake manifest and the custody log" if seal_ok else
                                "DOES NOT MATCH: the intake manifest in the case file was changed after intake"))
    print("Custody log   : " + ("intact" if chain_ok else "BROKEN: entries were changed, removed or rewritten") +
          f" ({entries} entries, last {head[:16]}…; note these to pin the log as it stands)")
    print("Custody anchor: " + anchor["state"].upper() + ". " + anchor["sentence"])
    if ok and archive_hashed:
        verdict = "VERIFIED — evidence identical to intake (source archive and extracted files)"
    elif ok and src and src[0]:
        verdict = "VERIFIED — working folder only: extracted files identical to intake; the source archive was not re-hashed"
    elif ok:
        verdict = "VERIFIED — evidence identical to intake"
    else:
        verdict = "MISMATCH — evidence or case record differs from intake"
    print("RESULT: " + verdict)
    c = Case(case_path)
    c.custody("verify", {"ok": ok, "changed": len(changed), "missing": len(missing), "new": len(extra),
                         "archive_sha256_matches": archive_ok, "seal_matches": seal_ok, "custody_intact": chain_ok,
                         "custody_anchor": anchor["state"]})
    if anchor["state"] == "missing":
        after = c.anchor_status()
        print("Custody anchor now: " + after["state"].upper() + ". " + after["sentence"])
    c.close()
    return ok
