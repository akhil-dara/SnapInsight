"""Ingest orchestrator: evidence folder -> case database.

Stages run in a fixed order; each is isolated so a failure in one parser is
recorded (with traceback) in the case log and never stops the others.
"""
from __future__ import annotations

import importlib
import json
import os
import time
import traceback
from typing import Callable, Dict, List, Optional

from . import __version__
from .case import Case, jdump, now_iso
from .evidence import AccessTracker, build_manifest, find_app_root, manifest_digest, mark_parsed

STAGES = [
    ("account", "Account owner & device"),
    ("messaging", "Conversations & messages (+ recovery)"),
    ("people", "Friends & social graph"),
    ("calls", "Voice & video calls"),
    ("media", "Media cache, files & attribution"),
    ("memories", "Memories"),
    ("stories", "Stories, Discover & Spotlight"),
    ("location", "Snap Map & locations"),
    ("activity", "Notifications, usage, settings & web data"),
    ("recovery", "Deleted-record recovery (all databases)"),
    ("timeline", "Unified timeline"),
]


class Context:
    def __init__(self, root: str, case: Case, options: Dict, logger: Callable[[str], None]):
        self.root = root
        self.case = case
        self.options = options
        self.owner_id: Optional[str] = None
        self._log = logger
        self.notes: List[str] = []
        self.files: Dict[str, Dict] = {}
        self.tracker: Optional[AccessTracker] = None     # set by run() while a stage is active

    def log(self, msg: str):
        self.notes.append(msg)
        self._log(msg)

    def path(self, rel: str) -> Optional[str]:
        p = os.path.join(self.root, *rel.split("/"))
        if not os.path.exists(p):
            return None
        if self.tracker is not None:
            self.tracker.note_rel(rel)
        return p

    def glob(self, prefix: str) -> List[str]:
        return sorted(r for r in self.files if r.startswith(prefix))


def run(evidence: str, case_dir: str, options: Optional[Dict] = None,
        logger: Callable[[str], None] = print, stages: Optional[List[str]] = None) -> str:
    options = dict(options or {})
    os.makedirs(case_dir, exist_ok=True)
    from .evidence import finish_archive_hash, prepare_input
    root, source = prepare_input(evidence, case_dir, logger, hash_archive=options.get("archive_hash", False), background=True)
    if not root:
        why = (source or {}).get("error") or "it is neither a folder nor a zip / tar archive that contains one"
        raise SystemExit(f"Could not find a com.snapchat.android folder in {evidence}: {why}")
    case_path = os.path.join(case_dir, "case.snapinsight.db")
    if os.path.exists(case_path) and not options.get("append"):
        for suf in ("", "-wal", "-shm"):
            if os.path.exists(case_path + suf):
                os.remove(case_path + suf)
    case = Case(case_path)
    wanted = stages or [s for s, _ in STAGES]
    if case.custody_head()[0] == 0:               # a database with no history is a new case; anything else is being processed again
        case.custody("case-created", {"tool": "SnapInsight", "version": __version__, "evidence": root})
    else:
        case.custody("case-reprocessed", {"tool": "SnapInsight", "version": __version__, "evidence": root,
                                          "stages": [n for n, _ in STAGES if n in wanted]})
    if not case.get_meta("first_ingested_utc"):   # set once; a case that predates it takes its earliest custody entry
        case.set_meta("first_ingested_utc", case.db.execute("select ts from custody order by seq limit 1").fetchone()[0])
    if not case.get_meta("first_ingest_version"):
        first = case.db.execute("select detail from custody where action='case-created' order by seq limit 1").fetchone()
        try:
            v = json.loads(first[0]).get("version") if first else None
        except (ValueError, AttributeError):
            v = None
        case.set_meta("first_ingest_version", v or case.get_meta("tool_version") or __version__)
    case.set_meta("tool_version", __version__)
    case.set_meta("evidence_root", root)
    if source:
        case.set_meta("evidence_source", jdump({k: v for k, v in source.items() if k != "renamed" and not k.startswith("_")}))
        state = (source["sha256"] if source.get("sha256") else
                 "being computed alongside the analysis" if source.get("_job") else "not computed (not chosen by the examiner)")
        case.custody("archive-read", {"archive": source["archive"], "sha256": state, "size": source.get("archive_size"),
                                      "sha256_reused_from": source.get("hashed_utc") if source.get("hash_reused") else None,
                                      "app_folder_in_archive": source.get("app_folder_in_archive"),
                                      "files_extracted": source.get("files_extracted"), "skipped": source.get("skipped"),
                                      "renamed_for_this_file_system": len(source.get("renamed") or {})})
    case.set_meta("ingest_started", now_iso())

    # 1. hash everything before parsing anything
    t0 = time.time()
    existing = case.db.execute("select relpath,size,sha256,md5,magic,category from evidence_files").fetchall() \
        if options.get("append") else []
    if existing:
        logger("Re-using intake manifest from the existing case (append mode)")
        manifest = [dict(zip(("relpath", "size", "sha256", "md5", "magic", "category"), r)) for r in existing]
    else:
        logger("Hashing evidence (SHA-256 + MD5)…")
        manifest = build_manifest(root, progress=lambda i, n, r: logger(f"  hashed {i}/{n}") if i % 2000 == 0 else None)
    case.db.executemany("insert or replace into evidence_files(relpath,size,sha256,md5,magic,category) values(?,?,?,?,?,?)",
                        [(m["relpath"], m["size"], m["sha256"], m["md5"], m["magic"], m["category"]) for m in manifest])
    seal = manifest_digest(manifest)
    case.set_meta("evidence_seal_sha256", seal)
    case.set_meta("evidence_file_count", len(manifest))
    case.set_meta("evidence_total_bytes", sum(m["size"] for m in manifest))
    if existing:
        case.custody("evidence-manifest-reused", {"files": len(manifest), "seal_sha256": seal, "note": "files not re-read"})
    else:
        case.custody("evidence-hashed", {"files": len(manifest), "seal_sha256": seal, "seconds": round(time.time() - t0, 1)})
    case.commit()

    ctx = Context(root, case, options, logger)
    ctx.files = {m["relpath"]: m for m in manifest}
    if options.get("append"):  # a partial re-run still needs to know who the owner is
        ctx.owner_id = case.get_meta("owner_user_id")
    results = {}
    for name, title in STAGES:
        if name not in wanted:
            continue
        t = time.time()
        logger(f"▶ {title}")
        try:
            mod = importlib.import_module(f"snapinsight.parsers.{name}")
            ctx.tracker = AccessTracker(root, ctx.files)
            with ctx.tracker:
                res = mod.parse(ctx) or {}
            results[name] = {"ok": True, "seconds": round(time.time() - t, 1), "result": res}
        except Exception as e:  # never let one parser stop the case
            tb = traceback.format_exc()
            logger(f"  ✖ {name} failed: {e}")
            results[name] = {"ok": False, "seconds": round(time.time() - t, 1), "error": str(e), "traceback": tb}
        if ctx.tracker is not None:
            try:
                mark_parsed(case.db, name, ctx.tracker.touched)
            except Exception as e:            # coverage is a record about the run; it never fails the run
                logger(f"  coverage for {name} not recorded: {e}")
            ctx.tracker = None
        case.custody(f"stage:{name}", {"ok": results[name]["ok"], "seconds": results[name]["seconds"]})
    if ctx.owner_id:
        case.set_meta("owner_user_id", ctx.owner_id)
    if options.get("append"):  # keep the outcome of stages that were not re-run
        try:
            old = json.loads(case.get_meta("stage_results") or "{}")
        except ValueError:
            old = {}
        old.update(results)
        results = old
    case.set_meta("stage_results", jdump(results))
    case.set_meta("ingest_finished", now_iso())
    case.set_meta("last_processed_utc", now_iso())
    case.set_meta("last_processed_version", __version__)
    case.set_meta("ingest_log", jdump(ctx.notes))
    if source and source.get("_job"):
        source = finish_archive_hash(case_dir, source, logger)
        case.set_meta("evidence_source", jdump({k: v for k, v in source.items() if k != "renamed" and not k.startswith("_")}))
        rate = round(source["archive_size"] / 1e6 / source["hash_seconds"]) if source.get("hash_seconds") else None
        case.custody("archive-hashed", {"archive": source["archive"], "sha256": source.get("sha256"), "size": source.get("archive_size"),
                                        "seconds": source.get("hash_seconds"), "mb_per_second": rate, "error": source.get("hash_error")})
        logger(f"Archive SHA-256 {source.get('sha256') or 'could not be computed: ' + str(source.get('hash_error'))}")
    elif source and source.get("hash_skipped"):
        case.custody("archive-hash-skipped", {"archive": source["archive"], "size": source.get("archive_size"),
                                              "reason": "not chosen by the examiner; the extracted app folder is hashed file by file"})
    case.custody("ingest-finished", {"stages": {k: v["ok"] for k, v in results.items()}})
    case.close()
    return case_path
