"""My Eyes Only from the command line.

The same steps as the My Eyes Only page, through the same code: what the evidence holds about the vault, a search for
the passcode, a check of a passcode the examiner was given, and the stored hash saved for other software.  Nothing
secret is printed unless ``--show`` is given, and every use is written to the custody log of the case.
"""
from __future__ import annotations

import os
import time
from typing import Callable, Optional

EXIT_OK, EXIT_ERROR, EXIT_NO_MATCH, EXIT_NOT_FOUND = 0, 2, 4, 5


def _status(api, out: Callable[[str], None], show: bool) -> int:
    d = api.vault({})
    if not d["records"]:
        out("My Eyes Only is not set up in this evidence: no vault record in the table, in earlier copies of it, in released "
            "space or in the preferences." if d["summary"] else
            "This case holds no My Eyes Only information. Import the evidence again with this version to look for it.")
        return EXIT_OK
    out(f"My Eyes Only: {len(d['records'])} vault record{'s' if len(d['records']) != 1 else ''}")
    for r in d["records"]:
        pc = r["passcode"]
        # plain ASCII only: a Windows console may not be able to print anything else
        out(f"\nRecord {r['id']} ({r['state']}): bcrypt, cost {r['cost']}; hash fingerprint {r['hash'].get('fingerprint', '-')}; "
            f"master key {'present' if r['master_key']['present'] else 'not recovered'}; "
            f"IV {'present' if r['master_key_iv']['present'] else 'not recovered'}")
        out(f"  where: {r['source']}" + (f" (+{r['copies'] - 1} more cop{'ies' if r['copies'] > 2 else 'y'})" if (r["copies"] or 1) > 1 else ""))
        if pc["state"] == "found":
            line = f"  passcode: found, {pc.get('kind') or 'a passcode'}"
            if pc.get("method"):
                line += f" ({pc['method']})"
            out(line)
            if show:
                out(f"  passcode value: {api.vault_reveal({'id': r['id'], 'field': 'passcode'}).get('value')}")
            else:
                out("  (add --show to print it)")
        elif pc["state"] == "not searched":
            out("  passcode: not searched (add --search)")
        else:
            out(f"  passcode: {pc['state']}" + (f": {pc['kind']}" if pc.get("kind") else ""))
    s = d["summary"]
    out(f"\nItems in the vault: {len(d['items'])}")
    if s.get("wrapped"):
        compared = (s.get("agree") or 0) + (s.get("differ") or 0)
        out(f"Item keys unwrapped with the master key: {s.get('unwrapped', 0)} of {s['wrapped']}"
            + (f"; equal to the key the app kept in the clear: {s.get('agree', 0)} of {compared}" if compared else ""))
    return EXIT_OK


def _pick(api, record: Optional[int]):
    recs = [r for r in api.vault({})["records"] if r["hash"]["present"]]
    if record is not None:
        recs = [r for r in recs if r["id"] == record]
    return recs


def _search(api, out, rec, candidates: Optional[str], engine: Optional[str]) -> bool:
    from . import vault as V
    if "bcrypt module" not in V.engines() and not candidates:
        out("The fast engine (the Python package bcrypt) is not installed: the built-in one makes about two tries a second,\n"
            "up to about an hour for all ten thousand codes. Ctrl+C stops it; `pip install bcrypt` makes it seconds.")
    res = api.vault_search({"id": rec["id"], "candidates": candidates, "engine": engine})
    if res.get("error"):
        out(f"Record {rec['id']}: {res['error']}")
        return False
    last = 0.0
    try:
        while True:
            job = api.vault_job({})
            if not job.get("running"):
                break
            if time.time() - last >= 2:
                last = time.time()
                out(f"  record {rec['id']}: tried {job['tried']:,} of {job['of']:,}" + (f" ({job['rate']:,.1f} a second)" if job.get("rate") else ""))
            time.sleep(0.1)
    except KeyboardInterrupt:            # the search ends properly: where it stopped is written to the custody log
        out("  stopping...")
        api.stop_vault_search(30)
        job = api.vault_job({})
    if job.get("outcome") == "error":
        out(f"Record {rec['id']}: the search failed: {job.get('message')}")
        return False
    if job.get("outcome") == "found":       # not where in the list, nor how long it took: the order of candidates is public
        out(f"Record {rec['id']} ({rec['state']}): found among {job['of']:,} candidates ({job['method']}, {job['engine']}): {job.get('kind') or ''}")
    else:
        took = (job.get("finished") or time.time()) - job["started"]
        out(f"Record {rec['id']} ({rec['state']}): {job['outcome']} after {job['tried']:,} of {job['of']:,} candidates in {took:.1f} s"
            f" ({job['method']}, {job['engine']}): {job.get('kind') or ''}")
    return job.get("outcome") == "found"


def run(case_db: str, *, search: bool = False, wordlist: Optional[str] = None, check: Optional[str] = None,
        export_hash: Optional[str] = None, show: bool = False, record: Optional[int] = None, engine: Optional[str] = None,
        out: Callable[[str], None] = print) -> int:
    """Run the vault command on the case at ``case_db``.  -> the process exit status."""
    from .server.app import Api
    api = Api(case_db)
    try:
        if not (search or wordlist or check is not None or export_hash):
            return _status(api, out, show)
        recs = _pick(api, record)
        if not recs:
            out("My Eyes Only is not set up in this evidence, or the record asked for does not exist: nothing to work on.")
            return EXIT_OK
        if export_hash:
            if os.path.exists(export_hash):
                out(f"{export_hash} exists already; it is not overwritten. Give another file name.")
                return EXIT_ERROR
            lines = [api.vault_reveal({"id": r["id"], "field": "hash", "purpose": "export"}).get("value") for r in recs]
            with open(export_hash, "x", encoding="ascii", newline="\n") as fh:
                fh.write("".join(line + "\n" for line in lines if line))
            out(f"Saved {len(lines)} hash{'es' if len(lines) != 1 else ''} to {export_hash}: bcrypt ($2a$), as stored, one a line, "
                f"the form password-recovery software reads. The export is in the custody log.")
            return EXIT_OK
        if check is not None:
            ok = False
            for r in recs:
                got = api.vault_check({"id": r["id"], "passcode": check, "engine": engine})
                if got.get("error"):
                    out(f"Record {r['id']}: {got['error']}")
                    continue
                out(f"Record {r['id']} ({r['state']}): the passcode {'matches' if got['match'] else 'does not match'}.")
                ok = ok or got["match"]
            return EXIT_OK if ok else EXIT_NO_MATCH
        candidates = None
        if wordlist:
            with open(wordlist, encoding="utf-8", errors="replace") as fh:
                candidates = fh.read(64 * 1024 * 1024)
            n = len({line for line in candidates.replace("\r", "").split("\n") if line})
            out(f"Trying the {n:,} candidates of {wordlist}")
        found = [_search(api, out, r, candidates, engine) for r in recs]
        if show:
            _status(api, out, True)
        return EXIT_OK if any(found) else EXIT_NOT_FOUND
    finally:
        api.db().close()
