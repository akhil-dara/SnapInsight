"""Evidence intake: locate the app folder, hash every file, classify it.

The evidence folder is only ever *read*.  Every file is hashed (SHA-256 and
MD5) before any parser runs so the case records exactly what was examined;
``verify()`` re-hashes later to prove nothing changed.
"""
from __future__ import annotations

import hashlib
import time
import os
import re
import shutil
from typing import Dict, Iterator, List, Optional, Tuple

PKG = "com.snapchat.android"

MAGIC = [
    (b"SQLite format 3\x00", "sqlite"), (b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpeg"),
    (b"GIF8", "gif"), (b"PK\x03\x04", "zip"), (b"\x1f\x8b", "gzip"), (b"<?xml", "xml"),
    (b"\x28\xb5\x2f\xfd", "zstd"), (b"OggS", "ogg"), (b"#!AMR", "amr"), (b"ID3", "mp3"),
    (b"\x1aE\xdf\xa3", "webm"), (b"\x37\x7f\x06\x82", "sqlite-wal"), (b"\x37\x7f\x06\x83", "sqlite-wal"),
    (b"glTF", "gltf"), (b"\x00\x01\x00\x00\x00", "font"), (b"OTTO", "font"), (b"wOFF", "font"),
    (b"wOF2", "font"), (b"bplist", "bplist"),
]


def sniff(head: bytes) -> str:
    for m, n in MAGIC:
        if head.startswith(m):
            return n
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:4] == b"RIFF":
        return "riff"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        return "heic" if brand in (b"heic", b"heix", b"mif1", b"msf1") else "mp4"
    if head[:1] in (b"{", b"["):
        return "json"
    if head[:1] == b"\x0a":
        return "protobuf?"
    return "unknown"


MEDIA_TYPES = {"jpeg", "png", "webp", "gif", "mp4", "heic", "mp3", "ogg", "amr", "webm"}


def find_app_root(path: str) -> Optional[str]:
    """Accept the app folder itself or any parent of data/data/<pkg>."""
    path = os.path.abspath(path)
    if os.path.basename(path.rstrip("\\/")) == PKG and os.path.isdir(path):
        return path
    for cand in (os.path.join(path, PKG), os.path.join(path, "data", "data", PKG),
                 os.path.join(path, "data", PKG), os.path.join(path, "files", "data", "data", PKG)):
        if os.path.isdir(cand):
            return cand
    for root, dirs, _ in os.walk(path):
        if PKG in dirs:
            return os.path.join(root, PKG)
        if root.count(os.sep) - path.count(os.sep) > 6:
            dirs[:] = []
    if os.path.isdir(os.path.join(path, "databases")) and os.path.isdir(os.path.join(path, "shared_prefs")):
        return path
    return None


CATEGORY_RULES = [
    (r"^databases/arroyo\.db", "Messaging (arroyo)"),
    (r"^databases/main\.db", "Friends / stories (main)"),
    (r"^databases/memories\.db", "Memories"),
    (r"^databases/native_content_manager/", "Media cache index"),
    (r"^files/native_content_manager/", "Media cache files"),
    (r"^files/file_manager/memories", "Memories media"),
    (r"^files/file_manager/", "App file manager"),
    (r"^files/bloops/", "Bloops / AI selfies"),
    (r"^files/streaming/", "Streamed media (ExoPlayer)"),
    (r"^databases/(core|lock_screen/core)\.db", "Account & config (core)"),
    (r"^databases/client_notifications\.db", "Notifications"),
    (r"^databases/rtus\.db", "RTUS telemetry"),
    (r"^databases/journal\.db", "Disk-cache journal"),
    (r"^databases/simple_db_helper\.db", "Discover / Spotlight"),
    (r"^databases/feature", "Features (map, lenses, ...)"),
    (r"^databases/.*fidelius", "E2E keys (Fidelius)"),
    (r"^databases/[0-9a-f-]{36}/", "Search & contacts cache"),
    (r"^databases/", "Other databases"),
    (r"^files/(composer_cache|valdi_cache)/sqlite/", "UI-module databases (Valdi/Composer)"),
    (r"^files/(composer_cache|valdi_cache)/", "UI-module caches"),
    (r"^files/mbgl-offline\.db", "Snap Map tile cache"),
    (r"^files/com\.snapchat\.map/", "Snap Map styles"),
    (r"^files/blizzardv2/", "Analytics queue (Blizzard)"),
    (r"^files/.*\.proto$", "Protobuf state files"),
    (r"^files/", "Other app files"),
    (r"^shared_prefs/", "Shared preferences"),
    (r"^app_webview/", "WebView data"),
    (r"^no_backup/", "No-backup data"),
    (r"^(Perception_ml_model|portrait_mode)/", "ML models"),
]


def categorize(relpath: str) -> str:
    for rx, cat in CATEGORY_RULES:
        if re.search(rx, relpath):
            return cat
    return "Other"


def _is_link(path: str) -> bool:
    """A symbolic link or a Windows junction: it points outside what was acquired, so it is never followed."""
    try:
        if os.path.islink(path):
            return True
        isj = getattr(os.path, "isjunction", None)
        return bool(isj and isj(path))
    except OSError:
        return True


def iter_files(root: str) -> Iterator[Tuple[str, str]]:
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if not _is_link(os.path.join(dp, d)))
        for f in sorted(fn):
            full = os.path.join(dp, f)
            if _is_link(full):
                continue
            yield os.path.relpath(full, root).replace("\\", "/"), full


def hash_file(full: str) -> Tuple[str, str, int, bytes]:
    sha, md = hashlib.sha256(), hashlib.md5()
    size = 0
    head = b""
    with open(full, "rb") as fh:
        first = True
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            if first:
                head = chunk[:64]
                first = False
            sha.update(chunk)
            md.update(chunk)
            size += len(chunk)
    return sha.hexdigest(), md.hexdigest(), size, head


HASH_CHUNK = 8 << 20               # 8 MB reads: the disk, not the CPU, sets the pace (SHA-256 runs near 2 GB/s)
FINGERPRINT_BYTES = 16 << 20       # first and last 16 MB identify an archive that has not changed


def sha256_file(path: str, progress=None) -> str:
    """SHA-256 of one file, streamed; ``progress(done, total)`` is called about every 2 % and at the end."""
    size = os.path.getsize(path)
    h = hashlib.sha256()
    buf = bytearray(HASH_CHUNK)
    mv = memoryview(buf)
    done, step = 0, max(HASH_CHUNK, size // 50)
    nxt = step
    with open(path, "rb", buffering=0) as fh:
        while True:
            n = fh.readinto(buf)
            if not n:
                break
            h.update(mv[:n])
            done += n
            if progress and done >= nxt:
                progress(done, size)
                nxt = done + step
    if progress:
        progress(done, size)
    return h.hexdigest()


def archive_fingerprint(path: str) -> Dict:
    """Size, modification time and SHA-256 of the first and last 16 MB: enough to recognise the same archive on
    a later run without reading all of it.  A full re-hash stays available through Verify."""
    st = os.stat(path)
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read(FINGERPRINT_BYTES))
        if st.st_size > FINGERPRINT_BYTES:
            fh.seek(max(FINGERPRINT_BYTES, st.st_size - FINGERPRINT_BYTES))
            h.update(fh.read(FINGERPRINT_BYTES))
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "head_tail_sha256": h.hexdigest()}


def _human(n: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return f"{n:,.0f} {unit}" if unit == "bytes" else f"{n:,.1f} {unit}"
        n /= 1000.0
    return str(n)


def _duration(sec: float) -> str:
    sec = int(sec)
    if sec < 90:
        return f"{sec} s"
    if sec < 5400:
        return f"{round(sec / 60)} min"
    return f"{sec // 3600} h {round(sec % 3600 / 60)} min"


class _Cancelled(Exception):
    pass


class ArchiveHashJob:
    """Hashes the whole archive on a background thread while the app's folder is unpacked and analysed."""

    def __init__(self, path: str, log=lambda m: None):
        import threading
        self.path, self.log = path, log
        self.sha: Optional[str] = None
        self.error: Optional[str] = None
        self.size = os.path.getsize(path)
        self.started = time.time()
        self.seconds: Optional[float] = None
        self._last = -1
        self._cancelled = False
        self._thread = threading.Thread(target=self._run, name="archive-hash", daemon=True)
        self._thread.start()

    def _progress(self, done: int, total: int):
        if self._cancelled:
            raise _Cancelled()
        pct = done * 100 // max(total, 1)
        if pct < self._last + 10 and done < total:
            return
        self._last = pct
        el = max(time.time() - self.started, 1e-6)
        rate = done / el
        left = (total - done) / rate if rate and done < total else 0
        self.log(f"[archive hash] {_human(done)} of {_human(total)} ({pct}%), {rate / 1e6:,.0f} MB/s"
                 + (f", about {_duration(left)} left" if left else ""))

    def _run(self):
        try:
            self.sha = sha256_file(self.path, self._progress)
        except OSError as e:
            self.error = str(e)
        except _Cancelled:
            self.error = "stopped: the extraction did not complete"
        self.seconds = round(time.time() - self.started, 1)

    def cancel(self):
        """Stop hashing (the extraction it ran beside was abandoned)."""
        self._cancelled = True

    def running(self) -> bool:
        return self._thread.is_alive()

    def wait(self) -> Optional[str]:
        self._thread.join()
        return self.sha


def build_manifest(root: str, progress=None, workers: int = 4) -> List[Dict]:
    """Hash every file (parallel reads; hashlib releases the GIL on large buffers)."""
    from concurrent.futures import ThreadPoolExecutor
    files = list(iter_files(root))

    def one(item):
        rel, full = item
        sha, md, size, head = hash_file(full)
        return {"relpath": rel, "size": size, "sha256": sha, "md5": md,
                "magic": sniff(head), "category": categorize(rel)}

    out = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, r in enumerate(ex.map(one, files)):
            out.append(r)
            if progress and i % 250 == 0:
                progress(i, len(files), r["relpath"])
    return out


def manifest_digest(manifest: List[Dict]) -> str:
    """Single SHA-256 over the sorted (relpath, sha256) list — a seal for the whole folder."""
    h = hashlib.sha256()
    for r in sorted(manifest, key=lambda r: r["relpath"]):
        h.update(f"{r['relpath']}\t{r['sha256']}\n".encode("utf-8"))
    return h.hexdigest()


# ---------------------------------------------------------------------------
# coverage: which files a stage actually opened
# ---------------------------------------------------------------------------
_SIDECARS = ("-wal", "-shm", "-journal")
_trackers: List["AccessTracker"] = []
_hook_installed = False


def _audit(event, args):
    """Process-wide audit hook; does nothing unless an AccessTracker is active."""
    if not _trackers:
        return
    try:
        if event == "open":
            p = args[0]
        elif event == "sqlite3.connect":
            p = args[0]
        elif event == "shutil.copyfile":
            p = args[0]
        else:
            return
        for t in list(_trackers):
            t.note(p)
    except Exception:                       # a hook must never break the stage it watches
        pass


class AccessTracker:
    """Collects the evidence files that code opened while it was active (``with AccessTracker(root, files): ...``).

    The parsers read evidence through several routes (``ctx.path``, helper modules handed the root folder, database
    copies), so the tracker listens at the Python audit layer for ``open`` / ``sqlite3.connect`` / ``shutil.copyfile``
    on a path under the evidence root; a file counts as parsed when it is in the intake manifest and was opened for
    reading.  A database's -wal / -shm / -journal files count with it (SQLite reads them itself, below Python)."""

    def __init__(self, root: str, files):
        self.root = os.path.normcase(os.path.abspath(root)).rstrip("\\/") + os.sep
        self.files = files                  # relpath -> manifest entry (anything supporting ``in``)
        self.touched: set = set()
        self._fold = {os.path.normcase(r): r for r in files}   # a case-insensitive file system hands paths back in any case

    def __enter__(self):
        global _hook_installed
        if not _hook_installed:
            import sys
            sys.addaudithook(_audit)
            _hook_installed = True
        _trackers.append(self)
        return self

    def __exit__(self, *exc):
        try:
            _trackers.remove(self)
        except ValueError:
            pass
        return False

    def note_rel(self, rel: str):
        if rel in self.files:
            self.touched.add(rel)
            for suf in _SIDECARS:
                if rel + suf in self.files:
                    self.touched.add(rel + suf)

    def note(self, path):
        if isinstance(path, bytes):
            try:
                path = os.fsdecode(path)
            except Exception:
                return
        elif isinstance(path, os.PathLike):
            path = os.fspath(path)
        if not isinstance(path, str) or not path:
            return
        if path.startswith("file:"):
            from urllib.parse import unquote
            path = unquote(path[5:].split("?", 1)[0])
            if len(path) > 2 and path[0] == "/" and path[2] == ":":
                path = path[1:]
        full = os.path.normcase(os.path.abspath(path))
        if full.startswith(self.root):
            rel = self._fold.get(full[len(self.root):])
            if rel is not None:
                self.note_rel(rel)


def mark_parsed(db, stage: str, relpaths) -> int:
    """Add ``stage`` to evidence_files.parsed_by for each of ``relpaths`` (a comma-separated list, no repeats)."""
    rels = sorted(set(relpaths))
    changed = 0
    for i in range(0, len(rels), 500):
        chunk = rels[i:i + 500]
        cur = dict(db.execute(f"select relpath, parsed_by from evidence_files where relpath in ({','.join('?' * len(chunk))})", chunk))
        upd = []
        for rel, old in cur.items():
            have = [t for t in (old or "").split(",") if t]
            if stage not in have:
                upd.append((",".join(have + [stage]), rel))
        db.executemany("update evidence_files set parsed_by=? where relpath=?", upd)
        changed += len(upd)
    return changed


def coverage(db) -> List[Dict]:
    """Per category: files, bytes, how many a parser opened, and the stages that did (from evidence_files.parsed_by)."""
    out: Dict[str, Dict] = {}
    for cat, size, parsed in db.execute("select category, size, parsed_by from evidence_files"):
        c = out.setdefault(cat or "Other", {"category": cat or "Other", "files": 0, "bytes": 0, "parsed": 0, "stages": {}})
        c["files"] += 1
        c["bytes"] += size or 0
        if parsed:
            c["parsed"] += 1
            for st in parsed.split(","):
                c["stages"][st] = c["stages"].get(st, 0) + 1
    return sorted(out.values(), key=lambda c: -c["bytes"])


# ---------------------------------------------------------------------------
# archive input (zip / tar / tar.gz ...), the way extraction tools usually deliver
# ---------------------------------------------------------------------------
MAX_MEMBERS = 2_000_000           # files in the app folder; a real one holds tens of thousands
MAX_EXPANSION_RATIO = 100         # extracted bytes / archive bytes; phone data (mostly media) compresses far less
EXPANSION_FLOOR = 4 << 30         # small archives may expand more; never stop below 4 GB extracted
FREE_SPACE_MARGIN = 256 << 20     # leave this much free on the case drive
_BAD = re.compile(r'[<>:"|?*\x00-\x1f]')
_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}


def _safe_part(part: str) -> str:
    """A path component that every file system accepts; the change is reversible (%XX)."""
    out = _BAD.sub(lambda m: "%%%02X" % ord(m.group(0)), part)
    if out.endswith((".", " ")):
        out = out[:-1] + "%%%02X" % ord(out[-1])
    if out.split(".")[0].lower() in _RESERVED:
        out = "%" + out
    return out


def is_archive(path: str) -> bool:
    import tarfile
    import zipfile
    if not os.path.isfile(path):
        return False
    try:
        return zipfile.is_zipfile(path) or tarfile.is_tarfile(path)
    except OSError:
        return False


def _members(path: str):
    """Yield (name, size, mtime, opener) for every regular file in a zip or tar archive."""
    import tarfile
    import zipfile
    if zipfile.is_zipfile(path):
        z = zipfile.ZipFile(path)
        for i in z.infolist():
            if i.is_dir():
                continue
            mode = (i.external_attr >> 16) & 0o170000
            if mode == 0o120000:      # symbolic link stored in the zip: never followed
                continue
            import calendar
            try:
                mt = calendar.timegm(i.date_time + (0, 0, 0))
            except (ValueError, OverflowError):
                mt = None
            yield i.filename, i.file_size, mt, (lambda i=i: z.open(i))
    else:
        t = tarfile.open(path, "r:*")
        for m in t:
            if not m.isreg():          # links, devices and directories are skipped
                continue
            yield m.name, m.size, m.mtime, (lambda m=m: t.extractfile(m))


def _app_prefix(name: str) -> Optional[str]:
    parts = name.replace("\\", "/").split("/")
    if PKG in parts[:-1]:
        i = parts.index(PKG)
        return "/".join(parts[:i + 1])
    return None


def _source_path(case_dir: str) -> str:
    return os.path.join(case_dir, "evidence_extracted", "_source.json")


def _write_source(case_dir: str, info: Dict):
    import json
    with open(_source_path(case_dir), "w", encoding="utf-8") as fh:
        json.dump({k: v for k, v in info.items() if not k.startswith("_")}, fh, indent=1)


def prepare_input(path: str, case_dir: str, log=lambda m: None, hash_archive: bool = True,
                  background: bool = False) -> Tuple[Optional[str], Optional[Dict]]:
    """Folder -> the app folder inside it.  Archive -> extract ONLY the app's private folder into
    ``<case>/evidence_extracted`` (never next to the archive) and return that folder.  The archive is only read.

    The archive's SHA-256 is computed once per case: a later run that finds the same archive (same size, modified
    time and first and last 16 MB) reuses the recorded hash instead of reading it all again.  With ``background``
    the hash runs on its own thread while the caller analyses the extraction; ``finish_archive_hash`` collects it.
    With ``hash_archive=False`` the archive is not hashed (the extracted files are still hashed one by one).

    Returns ``(app_root, source_info)``; ``source_info`` is None for a plain folder."""
    import json
    path = os.path.abspath(path)
    if os.path.isdir(path):
        return find_app_root(path), None
    if not is_archive(path):
        return None, None
    dest_root = os.path.join(case_dir, "evidence_extracted")
    info_path = _source_path(case_dir)
    fp = archive_fingerprint(path)
    old = None
    if os.path.exists(info_path):
        try:
            with open(info_path, encoding="utf-8") as fh:
                old = json.load(fh)
        except (ValueError, OSError):
            old = None
    same = bool(old and old.get("fingerprint") == fp and old.get("archive") == path and os.path.isdir(os.path.join(dest_root, PKG)))
    if same and (old.get("sha256") or not hash_archive):
        if old.get("sha256"):
            log(f"Archive unchanged since it was read for this case (same size, modified time and first and last 16 MB); "
                f"reusing its extraction and the SHA-256 recorded {old.get('hashed_utc') or 'at intake'} "
                f"({old['sha256'][:16]}…). Use Verify to re-hash it in full.")
        else:
            log("Archive unchanged since it was read for this case; reusing its extraction (the whole archive is not hashed: not chosen)")
        old["hash_reused"] = bool(old.get("sha256"))
        old["hash_skipped"] = not old.get("sha256")
        return os.path.join(dest_root, PKG), old

    log(f"Reading archive {os.path.basename(path)} ({_human(fp['size'])})")
    by_prefix: Dict[str, List[str]] = {}
    total = 0
    for name, _size, _mt, _op in _members(path):        # one listing pass (a compressed tar is decompressed here once)
        total += 1
        pre = _app_prefix(name)
        if pre:
            by_prefix.setdefault(pre, []).append(name)
    prefixes = {k: len(v) for k, v in by_prefix.items()}
    if not prefixes:
        return None, {"archive": path, "sha256": None, "members": total, "error": f"no {PKG} folder inside the archive"}

    job, sha = None, None
    if hash_archive:
        if background:
            log(f"Hashing the whole archive (SHA-256) alongside the analysis; {_human(fp['size'])} to read")
            job = ArchiveHashJob(path, log)
        else:
            sha = sha256_file(path)
    if same:                                             # extraction is current; only the hash was missing
        info = dict(old, sha256=sha, hashed_utc=_utc_now() if sha else None, hash_reused=False, hash_skipped=not hash_archive)
        if job:
            info["_job"] = job
        _write_source(case_dir, info)
        log("Archive unchanged since it was read for this case; reusing its extraction")
        return os.path.join(dest_root, PKG), info

    def rank(pre: str):   # the app's private data, primary user first; external storage last
        low = "/" + pre.lower() + "/"
        internal = "/data/data/" in low or re.search(r"/(data/)?user(_de)?/\d+/", low) is not None
        external = "/android/data/" in low or "/sdcard/" in low or "/media/" in low
        primary = "/data/data/" in low or "/user/0/" in low
        return (not internal, external, not primary, -prefixes[pre])
    chosen = sorted(prefixes, key=rank)[0]
    if os.name == "nt":
        longest = max((len(n) - len(chosen) for n in by_prefix[chosen]), default=0)
        room = len(os.path.join(dest_root, PKG)) + longest
        if room > 255:
            return None, {"archive": path, "sha256": None, "members": total,
                          "error": f"the case folder path is too long for this archive on Windows (a file would need {room} characters); "
                                   "choose a case folder closer to the drive root"}
    others = {k: v for k, v in prefixes.items() if k != chosen}
    if others:
        log("Other copies of the app folder in the archive (not parsed in this case): " +
            "; ".join(f"{k} ({v} files)" for k, v in sorted(others.items())))
    if len(by_prefix[chosen]) > MAX_MEMBERS:
        return None, {"archive": path, "sha256": None, "members": total,
                      "error": f"the app folder in this archive holds {len(by_prefix[chosen]):,} files, more than the "
                               f"{MAX_MEMBERS:,} SnapInsight will extract; check that the archive is a phone extraction"}
    out_root = os.path.join(dest_root, PKG)
    os.makedirs(out_root, exist_ok=True)
    base = os.path.normpath(out_root)
    limit = max(fp["size"] * MAX_EXPANSION_RATIO, EXPANSION_FLOOR)
    renamed, n, nbytes, skipped = {}, 0, 0, 0
    written = 0

    def stop(reason: str):
        log("Extraction stopped: " + reason)
        if job:
            job.cancel()
        return None, {"archive": path, "sha256": None, "members": total, "files_extracted": n, "error": reason}
    for name, size, mtime, opener in _members(path):
        norm = name.replace("\\", "/")
        if not norm.startswith(chosen + "/"):
            continue
        rel_parts = [p for p in norm[len(chosen) + 1:].split("/") if p not in ("", ".")]
        if not rel_parts or ".." in rel_parts:
            skipped += 1            # a path that tries to leave the folder is never written
            continue
        safe_parts = [_safe_part(p) for p in rel_parts]
        target = os.path.normpath(os.path.join(out_root, *safe_parts))
        if not target.startswith(base + os.sep):
            skipped += 1
            continue
        if safe_parts != rel_parts:
            renamed["/".join(safe_parts)] = "/".join(rel_parts)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        src = opener()
        if src is None:
            skipped += 1
            continue
        if shutil.disk_usage(out_root).free < (size or 0) + FREE_SPACE_MARGIN:
            src.close()
            return stop(f"not enough free space on the case drive to extract {name.rsplit('/', 1)[-1]} "
                        f"({_human(size or 0)} needed, {_human(shutil.disk_usage(out_root).free)} free); free some space or "
                        "choose a case folder on a larger drive")
        with src, open(target, "wb") as dst:
            for ch in iter(lambda: src.read(1 << 20), b""):
                written += len(ch)
                if written > limit:
                    break
                dst.write(ch)
        if written > limit:
            return stop(f"the archive expands to more than {_human(limit)} ({MAX_EXPANSION_RATIO}× its own size); "
                        "a phone extraction does not compress that well, so the archive may be crafted to fill the disk")
        if mtime:
            try:
                os.utime(target, (mtime, mtime))
            except OSError:
                pass
        n += 1
        nbytes += size or 0
    info = {"archive": path, "archive_size": fp["size"], "sha256": sha, "members": total,
            "app_folder_in_archive": chosen, "files_extracted": n, "bytes_extracted": nbytes, "skipped": skipped,
            "other_app_folders": others, "renamed": renamed, "fingerprint": fp,
            "hashed_utc": _utc_now() if sha else None, "hash_reused": False, "hash_skipped": not hash_archive}
    _write_source(case_dir, info)
    if job:
        info["_job"] = job
    log(f"Extracted {n:,} files of {chosen} into the case folder ({skipped} skipped)")
    return out_root, info


def _utc_now() -> str:
    import datetime as _dt
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def finish_archive_hash(case_dir: str, info: Dict, log=lambda m: None) -> Dict:
    """Wait for a background archive hash and record it beside the extraction."""
    job = info.pop("_job", None)
    if not job:
        return info
    if job.running():
        log("Analysis finished; waiting for the archive hash to complete")
    job.wait()
    info["sha256"] = job.sha
    info["hash_seconds"] = job.seconds
    info["hashed_utc"] = _utc_now() if job.sha else None
    if job.error:
        info["hash_error"] = job.error
    _write_source(case_dir, info)
    return info

