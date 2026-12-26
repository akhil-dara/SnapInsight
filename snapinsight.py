#!/usr/bin/env python3
"""SnapInsight — forensic analysis of acquired Snapchat for Android data.

  python snapinsight.py                              open the desktop application
  python snapinsight.py gui [case-folder]            open the desktop application on a case
  python snapinsight.py ingest <evidence-folder-or-archive> --case <case-folder>
  python snapinsight.py serve  <case-folder> [--port 8765] [--no-browser]
  python snapinsight.py verify <case-folder>       re-hash evidence against the intake manifest
  python snapinsight.py report <case-folder>       write a self-contained HTML report

The evidence folder may be the com.snapchat.android directory itself or any
folder that contains data/data/com.snapchat.android.  Nothing is ever written
to the evidence; the case folder holds everything the tool derives.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _case_db(path):
    p = path if path.endswith(".db") else os.path.join(path, "case.snapinsight.db")
    if not os.path.exists(p):
        raise SystemExit(f"No case database at {p}. Run 'ingest' first.")
    return p


def is_cli_program(executable=None):
    """True for the packaged command-line program (snapinsight-cli.exe), which shows help rather than the window."""
    name = os.path.basename(executable or sys.executable).lower()
    return name.startswith("snapinsight-cli")


def build_parser():
    from snapinsight import __version__ as version
    ap = argparse.ArgumentParser(prog="snapinsight", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"SnapInsight {version}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("ingest", help="parse an evidence folder or archive into a case")
    a.add_argument("evidence", help="the com.snapchat.android folder, any folder that contains it, or a .zip / .tar / .tar.gz / .tgz "
                                    "extraction that contains it (the archive is only read)")
    a.add_argument("--case", required=True, help="output case folder (created if missing)")
    a.add_argument("--no-recovery", action="store_true", help="skip deleted-record carving (faster)")
    a.add_argument("--deep", action="store_true",
                   help="also search very large databases (>100 MB) and the tables of content the app downloaded "
                        "(publisher stories, Discover cards, lens lists) for deleted rows; slower")
    a.add_argument("--hash-archive", action="store_true",
                   help="also SHA-256 the whole archive (once per case, alongside the analysis; a 300 GB archive takes minutes on "
                        "an SSD and up to an hour on a USB disk). Off by default: the extracted app folder is always hashed file by file")
    a.add_argument("--stages", help="comma-separated subset of stages; re-runs only those stages on an existing case")
    a.add_argument("--append", action="store_true", help="keep the existing case and its intake hashes (implied by --stages)")
    s = sub.add_parser("serve", help="open the case in the local web UI")
    s.add_argument("case")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true")
    v = sub.add_parser("verify", help="re-hash evidence and compare with the intake manifest")
    v.add_argument("case")
    fm = sub.add_parser("fetch-media", help="OPTIONAL, uses the network: fetch message media, Memories or My Eyes Only items "
                                           "from Snapchat's CDN and decrypt them")
    fm.add_argument("case")
    fm.add_argument("--scope", choices=["missing", "deleted", "all", "memories", "vault"], default="missing",
                    help="message media: missing = not cached on the phone (default); deleted = of deleted messages; all. "
                         "memories = every stored object of every saved snap; vault = the items in My Eyes Only")
    fm.add_argument("--conversation", help="only this conversation id")
    fm.add_argument("--message", type=int, help="only this message (case message id)")
    fm.add_argument("--limit", type=int, default=100, help="most media items to ask for in this run (default 100; 0 = all of them)")
    fm.add_argument("--retry-failed", action="store_true",
                    help="also ask again for items the servers no longer had, or that could not be decrypted")
    fm.add_argument("--i-understand-this-contacts-snapchat-servers", dest="ack", action="store_true",
                    help="required: confirms that the tool may send requests to *.sc-cdn.net")
    vt = sub.add_parser("vault", help="My Eyes Only: what the evidence holds about the vault, the passcode, the stored hash")
    vt.add_argument("case")
    vt.add_argument("--search", action="store_true", help="search for the passcode: every four-digit code, the likely ones first")
    vt.add_argument("--wordlist", metavar="FILE", help="try the candidates in this text file, one a line (for a passphrase)")
    vt.add_argument("--check", action="store_true", help="check a passcode you were given; it is asked for, not taken from the command line")
    vt.add_argument("--export-hash", metavar="FILE", help="save the stored hash (bcrypt) for password-recovery software; logged in custody")
    vt.add_argument("--record", type=int, help="work on this vault record only (default: every record)")
    vt.add_argument("--show", action="store_true", help="print a passcode that was found")
    r = sub.add_parser("report", help="write an offline HTML report")
    r.add_argument("case")
    r.add_argument("--out")
    rf = sub.add_parser("refresh", help="re-decode an existing case's messages from its stored message bytes (captions, shares, links, media types, voice notes, capture times)")
    rf.add_argument("case")
    x = sub.add_parser("export", help="write an HTML export package (folder or ZIP) that opens in any browser")
    x.add_argument("case")
    x.add_argument("--out", help="folder to write the package into (default: <case>/exports)")
    x.add_argument("--chats", help="comma-separated conversation IDs (default: every conversation with messages)")
    x.add_argument("--from", dest="date_from", help="first day, YYYY-MM-DD (in the chosen time zone)")
    x.add_argument("--to", dest="date_to", help="last day, YYYY-MM-DD (in the chosen time zone)")
    x.add_argument("--tz", default="+00:00", help="time zone for the pages, as an offset like +05:30 (default UTC)")
    x.add_argument("--no-media", action="store_true", help="do not copy media files")
    x.add_argument("--no-recovered", action="store_true", help="leave recovered records out")
    x.add_argument("--zip", action="store_true", help="also write a ZIP of the package")
    x.add_argument("--examiner", default="")
    return ap


def ingest_options(args):
    """Options for ingest.run from the parsed command line; the whole-archive hash is off unless asked for."""
    return {"recover": not args.no_recovery, "deep": args.deep, "append": bool(args.append or args.stages),
            "archive_hash": bool(args.hash_archive)}


def main(argv=None):
    # a console or pipe that is not UTF-8 (default on Windows) must never crash a run
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv and getattr(sys, "frozen", False) and is_cli_program():
        argv = ["--help"]
    if not argv or argv[0] == "gui":   # the desktop application is the default way to use the tool
        try:
            from snapinsight.desktop.app import run
        except ImportError as e:
            raise SystemExit(f"The desktop application needs PySide6 (pip install PySide6): {e}\n"
                             "The command-line tools still work: python snapinsight.py --help")
        return run(argv[1:])
    args = build_parser().parse_args(argv)

    if args.cmd == "ingest":
        from snapinsight import ingest
        opts = ingest_options(args)
        st = args.stages.split(",") if args.stages else None
        p = ingest.run(args.evidence, args.case, opts, logger=lambda m: print(m, flush=True), stages=st)
        how = ("Open it in SnapInsight.exe (File > Open case), or run: snapinsight-cli gui" if getattr(sys, "frozen", False)
               else "Open it with: python snapinsight.py gui")
        print(f"\nCase written: {os.path.abspath(p)}\n{how} \"{args.case}\"")
    elif args.cmd == "fetch-media":
        if not args.ack:
            raise SystemExit("This command sends requests to Snapchat's content servers (*.sc-cdn.net). They are plain downloads of\n"
                             "media objects: no account or token is used and no read receipt is produced, but the server sees this\n"
                             "computer's IP address. Add --i-understand-this-contacts-snapchat-servers to run it.")
        from snapinsight import remote
        case_dir = os.path.dirname(_case_db(args.case))
        waits = [None]

        def tell(d):
            if d["state"] == "waiting" and waits[0] != (d["why"], d["wait_s"]):
                print(f"  waiting: {d['why']}; trying again in {d['wait_s']} s", flush=True)
            waits[0] = (d["why"], d["wait_s"]) if d["state"] == "waiting" else None
        st = remote.run(case_dir, scope=args.scope, conv=args.conversation, message_id=args.message, limit=args.limit or 10 ** 9,
                        retry_failed=args.retry_failed, tell=tell,
                        progress=lambda i, n, rec: print(f"  {i}/{n}  {rec['status']:14} {rec.get('type') or '':5} {rec['media_id']}", flush=True))
        print(f"\nDownload {'finished' if st['outcome'] == 'finished' else 'stopped: ' + st['outcome']}. {st['message']}\n"
              f"{st['recovered']:,} recovered, {st['not on server']:,} no longer on the servers, {st['undecryptable']:,} not readable, {st['left']:,} left\n"
              f"Files: {os.path.join(case_dir, 'remote_media')}   (the run is in the case custody log)")
        if st["left"]:
            print("Run the same command again to ask for the rest.")
            sys.exit(3)
    elif args.cmd == "vault":
        from snapinsight import vaultcmd
        given = None
        if args.check:
            import getpass
            given = getpass.getpass("Passcode to check (not shown): ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\r\n")
        sys.exit(vaultcmd.run(_case_db(args.case), search=args.search, wordlist=args.wordlist, check=given, export_hash=args.export_hash,
                              show=args.show, record=args.record))
    elif args.cmd == "serve":
        from snapinsight.server.app import serve
        serve(_case_db(args.case), port=args.port, open_browser=not args.no_browser)
    elif args.cmd == "verify":
        from snapinsight.verify import verify
        ok = verify(_case_db(args.case))
        sys.exit(0 if ok else 2)
    elif args.cmd == "refresh":
        from snapinsight.case import Case
        from snapinsight.parsers import messaging
        case_db = os.path.join(args.case, "case.snapinsight.db") if os.path.isdir(args.case) else args.case
        c = Case(case_db)
        n = messaging.refresh(c.db)
        c.set_meta("decoder_refresh", "text-1")
        c.custody("decoder-refresh", {"rows": n, "what": "captions, shares, story replies, links, media types, voice notes and snap capture "
                                                        "times re-decoded from the stored message bytes; evidence not read"})
        c.db.commit()
        print(f"re-decoded {n} messages")
    elif args.cmd == "export":
        import datetime as _d
        import re as _re
        from snapinsight import export_package
        m = _re.fullmatch(r"([+-])(\d{1,2}):?(\d{2})", args.tz.strip())
        tzmin = (1 if not m or m.group(1) == "+" else -1) * ((int(m.group(2)) * 60 + int(m.group(3))) if m else 0)
        day = lambda s, end: int((_d.datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=_d.timezone.utc) + _d.timedelta(days=1 if end else 0)
                                   - _d.timedelta(minutes=tzmin)).timestamp() * 1000) - (1 if end else 0)
        case_db = os.path.join(args.case, "case.snapinsight.db") if os.path.isdir(args.case) else args.case
        out = args.out or os.path.join(os.path.dirname(os.path.abspath(case_db)), "exports")
        os.makedirs(out, exist_ok=True)
        res = export_package.build(case_db, out, conversations=[c for c in (args.chats or "").split(",") if c] or None,
                                   date_from=day(args.date_from, False) if args.date_from else None, date_to=day(args.date_to, True) if args.date_to else None,
                                   include_media=not args.no_media, include_recovered=not args.no_recovered, make_zip=args.zip,
                                   zone=tzmin, tz_label="UTC" if not tzmin else "UTC" + args.tz, examiner=args.examiner,
                                   progress=lambda s_: print("  " + s_, flush=True))
        print(f"Export written: {res['path']}  ({res['files']} files, {res['bytes']:,} bytes, manifest SHA-256 {res['manifest_sha256']})")
        if res.get("zip"):
            print(f"ZIP: {res['zip']}  SHA-256 {res['zip_sha256']}")
    elif args.cmd == "report":
        from snapinsight.report import write_report
        out = write_report(_case_db(args.case), args.out)
        print(f"Report written: {out}")


if __name__ == "__main__":
    main()
