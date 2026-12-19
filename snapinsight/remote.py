"""Optional: fetch message media from Snapchat's content servers and decrypt it.

This is the only part of SnapInsight that uses the network, and it never runs
unless the examiner starts it.  Every run is written to the case's
hash-chained custody log.

What it does, and what it does not do
-------------------------------------
Each media item of a message stores (arroyo ``message_content`` 4.5[]):

* a 21-character media id,
* an AES-256 key (32 bytes) and IV (16 bytes),
* sometimes the full CDN address ``https://<host>/<bucket>/<media id>?bo=..&uc=4``.

The server object is AES-256-CBC ciphertext with PKCS#7 padding.  Proven on
the reference dataset: for 8 of 8 items that were also in the phone's cache,
the decrypted download equals the cached file (the cache keeps the padding
bytes); 24 of 24 further items (never cached, or belonging to messages already
deleted from the database) decrypted to valid JPEG / MP4 / ZIP files.

The ``bo`` query value is not a signature: it is a tiny fixed protobuf naming
the storage bucket (13 distinct values over 667 addresses), so the address can
be rebuilt from the media id when the message does not store it.  Proven on
12 of 12 items without a stored address.

The request is a plain HTTPS GET of that one object.  No account, cookie or
token is used, nothing is sent to Snapchat's messaging service, and therefore
no "opened", "viewed" or "screenshot" state changes and no receipt is produced.
Snapchat's CDN will, like any web server, see the requesting IP address.

Snapchat deletes server copies once every recipient has opened a snap and
after its retention period, so older items return 404.  Only hosts under
``sc-cdn.net`` are ever contacted and redirects are refused, because addresses
come from evidence and must not be able to steer the tool anywhere else.
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import io
import json
import os
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Callable, Dict, Iterable, List, Optional, Tuple

ALLOWED_SUFFIX = ".sc-cdn.net"
# (host, bucket path, bo value) in the order they were seen on the reference dataset
DEFAULT_BUCKETS: List[Tuple[str, str, str]] = [
    ("cf-st.sc-cdn.net", "o", "EgcyAQ9QBGAB"), ("bolt-gcdn.sc-cdn.net", "u", "EgcyAXRQBGAB"),
    ("cf-st.sc-cdn.net", "d", "EgcyAQRQBGAB"), ("bolt-gcdn.sc-cdn.net", "4", "EgcyAX5QBGAB"),
    ("bolt-gcdn.sc-cdn.net", "y", "EgcyAXhQBGAB"), ("cf-st.sc-cdn.net", "c", "EgcyAQNQBGAB"),
    ("cf-st.sc-cdn.net", "n", "EgcyAQ5QBGAB"),
]
KEEP_HEADERS = ("content-length", "content-type", "last-modified", "etag", "server", "x-cache", "via", "x-amz-cf-pop",
                "date", "age", "cache-control", "expires", "x-amz-version-id")
MAGIC = [(b"\xff\xd8\xff", "jpeg"), (b"\x89PNG", "png"), (b"PK\x03\x04", "zip"), (b"GIF8", "gif"),
         (b"OggS", "ogg"), (b"ID3", "mp3"), (b"#!AMR", "amr"), (b"\x1aE\xdf\xa3", "webm")]     # voice notes are audio
SCHEMA = """
CREATE TABLE IF NOT EXISTS remote_media(
  media_id TEXT PRIMARY KEY, status TEXT, http INTEGER, url TEXT, address_source TEXT, tried TEXT,
  fetched_utc TEXT, headers TEXT, server_last_modified TEXT, etag TEXT, etag_is_md5 INTEGER,
  cipher_size INTEGER, cipher_sha256 TEXT, plain_size INTEGER, plain_sha256 TEXT, type TEXT,
  path TEXT, members TEXT, matches_cached INTEGER, error TEXT);
"""


# --------------------------------------------------------------------------- AES-256-CBC (decrypt only)
def _aes_tables():
    sbox = [0] * 256
    p = q = 1
    while True:   # generate the S-box from the field inverse (no hard-coded table to mistype)
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ ((q << 1) | (q >> 7)) & 0xFF ^ ((q << 2) | (q >> 6)) & 0xFF ^ ((q << 3) | (q >> 5)) & 0xFF ^ ((q << 4) | (q >> 4)) & 0xFF
        sbox[p] = (x ^ 0x63) & 0xFF
        if p == 1:
            break
    sbox[0] = 0x63
    inv = [0] * 256
    for i, v in enumerate(sbox):
        inv[v] = i
    return sbox, inv


_SBOX, _INV = _aes_tables()


def _xt(a):
    return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else a << 1


def _mul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = _xt(a)
        b >>= 1
    return r


_M9, _M11, _M13, _M14 = ([_mul(i, k) for i in range(256)] for k in (9, 11, 13, 14))


def _expand(key: bytes) -> List[List[int]]:
    nk = len(key) // 4
    nr = nk + 6
    w = [list(key[i:i + 4]) for i in range(0, len(key), 4)]
    rcon = 1
    for i in range(nk, 4 * (nr + 1)):
        t = list(w[i - 1])
        if i % nk == 0:
            t = [_SBOX[t[1]] ^ rcon, _SBOX[t[2]], _SBOX[t[3]], _SBOX[t[0]]]
            rcon = _xt(rcon)
        elif nk > 6 and i % nk == 4:
            t = [_SBOX[b] for b in t]
        w.append([a ^ b for a, b in zip(w[i - nk], t)])
    return [sum(w[r * 4:r * 4 + 4], []) for r in range(nr + 1)]


def _decrypt_block(block: bytes, rk: List[List[int]]) -> bytes:
    s = [b ^ k for b, k in zip(block, rk[-1])]
    for rnd in range(len(rk) - 2, -1, -1):
        # inverse ShiftRows + inverse SubBytes
        s = [_INV[s[(i - 4 * (i % 4)) % 16]] for i in range(16)]
        s = [b ^ k for b, k in zip(s, rk[rnd])]
        if rnd:
            o = []
            for c in range(0, 16, 4):
                a, b, d, e = s[c:c + 4]
                o += [_M14[a] ^ _M11[b] ^ _M13[d] ^ _M9[e], _M9[a] ^ _M14[b] ^ _M11[d] ^ _M13[e],
                      _M13[a] ^ _M9[b] ^ _M14[d] ^ _M11[e], _M11[a] ^ _M13[b] ^ _M9[d] ^ _M14[e]]
            s = o
    return bytes(s)


def aes_cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    """AES-CBC decryption without padding removal.  Uses a C library when one is installed."""
    if len(key) not in (16, 24, 32) or len(iv) != 16 or len(data) % 16:
        raise ValueError("key must be 16/24/32 bytes, IV 16 bytes, data a multiple of 16 bytes")
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        d = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        return d.update(data) + d.finalize()
    except ImportError:
        pass
    try:
        from Crypto.Cipher import AES  # pycryptodome
        return AES.new(key, AES.MODE_CBC, iv).decrypt(data)
    except ImportError:
        pass
    return _aes_cbc_decrypt_py(key, iv, data)


def _aes_cbc_decrypt_py(key: bytes, iv: bytes, data: bytes) -> bytes:
    rk = _expand(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(data), 16):
        blk = data[i:i + 16]
        out += bytes(a ^ b for a, b in zip(_decrypt_block(blk, rk), prev))
        prev = blk
    return bytes(out)


def unpad(pt: bytes) -> Tuple[bytes, bool]:
    if not pt:
        return pt, False
    n = pt[-1]
    if 1 <= n <= 16 and pt.endswith(bytes([n]) * n):
        return pt[:-n], True
    return pt, False


def sniff(b: bytes) -> str:
    for m, name in MAGIC:
        if b.startswith(m):
            return name
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "webp"
    if b[4:8] == b"ftyp":
        return "mp4"
    if len(b) >= 2 and b[0] == 0xFF and (b[1] & 0xF6) == 0xF0:      # AAC in an ADTS stream
        return "aac"
    return "unknown"


# --------------------------------------------------------------------------- the server's own time
MAX_DOWNLOAD = 512 << 20       # one encrypted object; a snap's media is far smaller
MAX_BUNDLE_MEMBER = 256 << 20  # a snap's media or overlay unpacks to far less; a larger member is recorded, not unpacked
MAX_BUNDLE_TOTAL = 512 << 20   # everything unpacked from one bundle together
UPLOAD_WINDOW_S = 300           # measured: 90 % of uploads land between 46 s before and 1 s after the message
REWRITE_AFTER_S = 86_400        # saved media later rewritten by the storage shows a Last-Modified months later


def _span(sec: float) -> str:
    sec = abs(int(round(sec)))
    if sec < 120:
        return f"{sec} s"
    if sec < 7_200:
        return f"{round(sec / 60)} min"
    if sec < 172_800:
        return f"{sec / 3600:.1f} h"
    return f"{round(sec / 86_400)} days"


def server_time_reading(last_modified: Optional[str], message_ms: Optional[int], saved: bool) -> Optional[Dict]:
    """What the server's Last-Modified header says next to the message's own time (INFER, from measurement).

    Uploads land seconds before the message is created on the phone (the media goes up first), so a Last-Modified
    within a few minutes of the message is the server's own record of the upload: a clock independent of the
    phone. Saved media on Snapchat's storage is rewritten about three months later, which moves Last-Modified."""
    import email.utils
    if not last_modified or not message_ms:
        return None
    try:
        t = email.utils.parsedate_to_datetime(last_modified).timestamp()
    except (TypeError, ValueError, IndexError):
        return None
    d = t - message_ms / 1000.0
    out = {"delta_s": int(round(d)), "basis": "INFER"}
    if -UPLOAD_WINDOW_S <= d <= UPLOAD_WINDOW_S:
        side = "before" if d < 0 else "after"
        out.update(kind="upload", text=f"Uploaded {_span(d)} {side} the message's time on the phone: the server's own record "
                                       "of the upload, independent of the phone's clock, and it agrees.")
    elif d < -UPLOAD_WINDOW_S:
        out.update(kind="earlier", text=f"Uploaded {_span(d)} before the message: the snap was probably made and uploaded "
                                        "earlier and sent later.")
    elif saved and d > REWRITE_AFTER_S:
        out.update(kind="rewritten", text=f"{_span(d)} after the message: Snapchat's storage rewrote this saved item later "
                                          "(seen on saved media about three months after sending); not the upload time.")
    else:
        out.update(kind="after", text=f"{_span(d)} after the message's time on the phone: the phone's clock may have been "
                                      "behind, or the item was stored again later. Compare with other messages from that day.")
    return out


# --------------------------------------------------------------------------- addresses
def allowed(url: str) -> bool:
    u = urllib.parse.urlparse(url)
    return u.scheme == "https" and (u.hostname or "").endswith(ALLOWED_SUFFIX) and not u.username and u.port in (None, 443)


def learn_buckets(urls: Iterable[str]) -> List[Tuple[str, str, str]]:
    """Bucket list from the addresses this case itself stores, most frequent first, then the defaults."""
    from collections import Counter
    c: Counter = Counter()
    for url in urls:
        u = urllib.parse.urlparse(url or "")
        parts = u.path.split("/")
        bo = urllib.parse.parse_qs(u.query).get("bo", [""])[0]
        if allowed(url) and len(parts) == 3 and bo:
            c[(u.hostname, parts[1], bo)] += 1
    out = [k for k, _ in c.most_common()]
    return out + [b for b in DEFAULT_BUCKETS if b not in out]


def build_url(bucket: Tuple[str, str, str], media_id: str) -> str:
    host, letter, bo = bucket
    return f"https://{host}/{letter}/{urllib.parse.quote(media_id, safe='')}?bo={urllib.parse.quote(bo, safe='')}&uc=4"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def read_capped(r, cap: int) -> bytes:
    """Read a response body of at most ``cap`` bytes; a larger stated or actual size raises ValueError."""
    stated = (r.headers.get("Content-Length") if hasattr(r.headers, "get") else None) or ""
    if stated.strip().isdigit() and int(stated) > cap:
        raise ValueError(f"the server says the object is {int(stated):,} bytes, more than the {cap:,} allowed")
    out, n = [], 0
    while True:
        ch = r.read(min(1 << 20, cap + 1 - n))
        if not ch:
            break
        n += len(ch)
        if n > cap:
            raise ValueError(f"the object is larger than the {cap:,} bytes allowed")
        out.append(ch)
    return b"".join(out)


def _write_new(folder: str, name: str, data: bytes) -> str:
    """Write ``data`` under ``name`` without replacing anything: the same bytes already there are reused,
    different bytes get a numbered name.  Returns the name used."""
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    digest = hashlib.sha256(data).hexdigest()
    for i in range(1000):
        cand = name if i == 0 else f"{stem}~{i}.{ext}" if ext else f"{stem}~{i}"
        full = os.path.join(folder, cand)
        try:
            with open(full, "xb") as fh:
                fh.write(data)
            return cand
        except FileExistsError:
            with open(full, "rb") as fh:
                if hashlib.sha256(fh.read()).hexdigest() == digest:
                    return cand
    raise OSError(f"no free file name for {name}")


def http_get(url: str, timeout: float = 40.0) -> Tuple[int, bytes, Dict[str, str]]:
    """One GET.  No cookies, no credentials, no redirects.  -> (status, body, headers)."""
    if not allowed(url):
        return -2, b"", {"error": "address outside sc-cdn.net refused"}
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, read_capped(r, MAX_DOWNLOAD), {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, b"", {k.lower(): v for k, v in e.headers.items()}
    except Exception as e:  # network down, TLS error, timeout
        return -1, b"", {"error": repr(e)[:200]}


# --------------------------------------------------------------------------- the store next to the case
class RemoteStore:
    def __init__(self, case_dir: str):
        self.case_dir = case_dir
        self.dir = os.path.join(case_dir, "remote_media")
        self.path = os.path.join(case_dir, "remote.db")

    _ready = False

    def db(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        if not self._ready:              # create the tables once per store, not on every lookup
            try:
                c.executescript(SCHEMA)
            except sqlite3.OperationalError:
                # another window holds the store; if its tables already exist there is nothing to create
                if not c.execute("select 1 from sqlite_master where type='table' limit 1").fetchone():
                    raise
            self._ready = True
        return c

    def exists(self) -> bool:
        return os.path.exists(self.path)

    def get(self, media_ids: Iterable[str]) -> Dict[str, Dict]:
        ids = [m for m in media_ids if m]
        if not ids or not self.exists():
            return {}
        c = self.db()
        out = {}
        for i in range(0, len(ids), 900):
            ch = ids[i:i + 900]
            for r in c.execute(f"select * from remote_media where media_id in ({','.join('?' * len(ch))})", ch):
                out[r["media_id"]] = dict(r)
        c.close()
        return out

    def summary(self) -> Dict:
        if not self.exists():
            return {"total": 0, "by_status": [], "by_type": []}
        c = self.db()
        s = {"total": c.execute("select count(*) from remote_media").fetchone()[0],
             "by_status": [dict(r) for r in c.execute("select status, count(*) n, sum(plain_size) bytes from remote_media group by 1 order by 2 desc")],
             "by_type": [dict(r) for r in c.execute("select type, count(*) n from remote_media where status='recovered' group by 1 order by 2 desc")]}
        c.close()
        return s

    def safe_file(self, rel: str) -> Optional[str]:
        """Absolute path of a recovered file, only if the store itself lists it."""
        if not rel or not self.exists():
            return None
        c = self.db()
        ok = c.execute("select 1 from remote_media where path=? or members like ?", (rel, f'%"{rel}"%')).fetchone()
        c.close()
        full = os.path.normpath(os.path.join(self.dir, *rel.split("/")))
        if not ok or not full.startswith(os.path.normpath(self.dir) + os.sep) or not os.path.isfile(full):
            return None
        return full


def fetch_one(store: RemoteStore, item: Dict, buckets: List[Tuple[str, str, str]],
              get: Callable = http_get, cached_bytes: Optional[bytes] = None) -> Dict:
    """Fetch and decrypt one media item.  ``item``: media_id, key_b64, iv_b64, url (optional)."""
    mid = item["media_id"]
    rec = {"media_id": mid, "status": "failed", "http": None, "url": None, "address_source": None, "tried": [],
           "fetched_utc": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "headers": None,
           "server_last_modified": None, "etag": None, "etag_is_md5": None, "cipher_size": None, "cipher_sha256": None,
           "plain_size": None, "plain_sha256": None, "type": None, "path": None, "members": None, "matches_cached": None,
           "error": None}
    cands: List[Tuple[str, str]] = []
    if item.get("url"):
        cands.append((item["url"], "stored in the message"))
    for b in buckets:
        u = build_url(b, mid)
        if all(u != c[0] for c in cands):
            cands.append((u, f"rebuilt from the media id (bucket {b[1]} on {b[0]})"))
    body, headers = b"", {}
    for url, how in cands:
        code, body, headers = get(url)
        rec["tried"].append({"bucket": urllib.parse.urlparse(url).path.split("/")[1], "host": urllib.parse.urlparse(url).hostname, "http": code})
        rec["http"], rec["url"], rec["address_source"] = code, url, how
        if code == 200:
            break
        if code in (-1, -2, 429) or code >= 500:   # not an answer about this object: stop and report
            rec["error"] = headers.get("error") or f"HTTP {code}"
            break
    rec["tried"] = json.dumps(rec["tried"])
    if rec["http"] != 200:
        rec["status"] = "not on server" if rec["http"] in (403, 404, 410) else "failed"
        return rec
    rec["headers"] = json.dumps({k: v for k, v in headers.items() if k in KEEP_HEADERS})
    rec["server_last_modified"] = headers.get("last-modified")
    rec["etag"] = (headers.get("etag") or "").strip('"') or None
    rec["etag_is_md5"] = int(rec["etag"] == hashlib.md5(body).hexdigest()) if rec["etag"] else None
    rec["cipher_size"], rec["cipher_sha256"] = len(body), hashlib.sha256(body).hexdigest()
    try:
        key, iv = base64.b64decode(item["key_b64"]), base64.b64decode(item["iv_b64"])
        pt, padded = unpad(aes_cbc_decrypt(key, iv, body))
    except Exception as e:
        rec["error"] = f"could not decrypt: {e}"
        return rec
    kind = sniff(pt)
    if kind == "unknown" or not padded:
        rec["status"], rec["error"] = "undecryptable", "the decrypted bytes are not a known media type (wrong key for this object?)"
        return rec
    os.makedirs(store.dir, exist_ok=True)
    # The name keeps the readable part of the media id and adds a hash of the whole id, so two ids that clean
    # to the same text never share a file; nothing already in the folder is replaced.
    safe = ("".join(ch for ch in mid if ch.isalnum() or ch in "-_")[:48] + "-" +
            hashlib.sha256(mid.encode("utf-8", "surrogatepass")).hexdigest()[:10]).lstrip("-")
    rel = _write_new(store.dir, f"{safe}.{ 'jpg' if kind == 'jpeg' else kind}", pt)
    members = []
    if kind == "zip":   # a snap with an overlay: the media and the overlay are separate entries
        try:
            total = 0
            with zipfile.ZipFile(io.BytesIO(pt)) as z:
                for n, info in enumerate(z.infolist()[:8]):
                    role = "overlay" if info.filename.lower().startswith("overlay") else "media"
                    room = min(MAX_BUNDLE_MEMBER, MAX_BUNDLE_TOTAL - total)
                    with z.open(info) as fh:                  # the stated size is not trusted: read one byte past the limit
                        data = fh.read(room + 1) if room > 0 else b"x"
                    if len(data) > room:
                        why = (f"unpacks to more than {MAX_BUNDLE_MEMBER:,} bytes" if room == MAX_BUNDLE_MEMBER
                               else f"the bundle already unpacked {total:,} bytes, the most kept from one bundle")
                        members.append({"name": info.filename, "role": role, "type": "too large", "size": None, "path": None,
                                        "sha256": None, "note": why + "; not unpacked"})
                        continue
                    total += len(data)
                    mk = sniff(data)
                    mrel = _write_new(store.dir, f"{safe}__{n}_{role}.{'jpg' if mk == 'jpeg' else (mk if mk != 'unknown' else 'bin')}", data)
                    members.append({"name": info.filename, "role": role, "type": mk, "size": len(data), "path": mrel,
                                    "sha256": hashlib.sha256(data).hexdigest()})
        except zipfile.BadZipFile as e:
            rec["error"] = f"bundle could not be opened: {e}"
    rec.update(status="recovered", plain_size=len(pt), plain_sha256=hashlib.sha256(pt).hexdigest(), type=kind, path=rel,
               members=json.dumps(members) if members else None)
    if cached_bytes is not None:
        rec["matches_cached"] = int(cached_bytes == pt or (cached_bytes.startswith(pt) and len(cached_bytes) - len(pt) <= 16))
    return rec


def save(store: RemoteStore, rec: Dict):
    c = store.db()
    cols = list(rec.keys())
    c.execute(f"insert or replace into remote_media({','.join(cols)}) values({','.join('?' * len(cols))})", [rec[k] for k in cols])
    c.commit()
    c.close()


def candidates(case_db: sqlite3.Connection, scope: str = "missing", conv: Optional[str] = None,
               message_id: Optional[int] = None, limit: int = 200, skip: Iterable[str] = ()) -> List[Dict]:
    """Media items worth asking the server for, newest first, one row per distinct media id."""
    where = ["mm.media_id is not null", "mm.key_b64 is not null", "mm.iv_b64 is not null"]
    args: List = []
    if scope == "missing":
        where.append("mm.file_relpath is null")
    elif scope == "deleted":
        where.append("m.recovery_status<>'live'")
    if conv:
        where.append("m.conv_id=?"); args.append(conv)
    if message_id:
        where.append("m.id=?"); args.append(int(message_id))
    skip = set(skip)
    out, seen = [], set()
    q = f"""select mm.media_id, mm.key_b64, mm.iv_b64, mm.url, mm.file_relpath, m.id message_id, m.created_ts
            from message_media mm join messages m on m.id=mm.message_id where {' and '.join(where)} order by m.created_ts desc"""
    for r in case_db.execute(q, args):
        mid = r[0]
        if mid in seen or mid in skip:
            continue
        seen.add(mid)
        out.append({"media_id": mid, "key_b64": r[1], "iv_b64": r[2], "url": r[3], "file_relpath": r[4],
                    "message_id": r[5], "created_ts": r[6]})
        if len(out) >= limit:
            break
    return out


def run(case_dir: str, scope: str = "missing", conv: Optional[str] = None, message_id: Optional[int] = None,
        limit: int = 200, delay: float = 0.2, retry_failed: bool = False, progress: Optional[Callable] = None,
        get: Callable = http_get, stop: Optional[Callable[[], bool]] = None, workers: int = 6) -> Dict:
    """Fetch a batch, record every outcome, and log the run in the case's custody chain."""
    from .case import Case
    case_path = os.path.join(case_dir, "case.snapinsight.db")
    ro = sqlite3.connect(f"file:{urllib.parse.quote(case_path)}?mode=ro", uri=True)
    root = (ro.execute("select value from meta where key='evidence_root'").fetchone() or [None])[0]
    store = RemoteStore(case_dir)
    done = {}
    if store.exists():
        c = store.db()
        done = {r[0]: r[1] for r in c.execute("select media_id, status from remote_media")}
        c.close()
    skip = [m for m, s in done.items() if s in ("recovered", "not on server") or not retry_failed]
    items = candidates(ro, scope, conv, message_id, limit, skip)
    buckets = learn_buckets(r[0] for r in ro.execute("select url from message_media where url is not null and url<>''"))
    ro.close()
    stats = {"asked": 0, "recovered": 0, "not on server": 0, "failed": 0, "undecryptable": 0, "bytes": 0, "requests": 0}
    started = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Several downloads at once.  Each worker paces itself; one lock keeps the store and the counters consistent.
    # A network error or a rate-limit answer stops every worker: the server is never hammered.
    import threading
    from concurrent.futures import ThreadPoolExecutor
    lock = threading.Lock()
    halt = threading.Event()
    workers = max(1, min(int(workers or 1), 12))

    def one(it):
        if halt.is_set() or (stop and stop()):
            halt.set()
            return
        cached = None
        if it.get("file_relpath") and root:
            try:
                with open(os.path.join(root, *it["file_relpath"].split("/")), "rb") as fh:
                    cached = fh.read()
            except OSError:
                cached = None
        rec = fetch_one(store, it, buckets, get=get, cached_bytes=cached)
        with lock:
            if rec["status"] == "failed" and rec["http"] in (-1, 429):
                if not halt.is_set():
                    stats["stopped"] = rec["error"]
                halt.set()
            save(store, rec)
            stats["asked"] += 1
            stats[rec["status"]] = stats.get(rec["status"], 0) + 1
            stats["bytes"] += rec["plain_size"] or 0
            stats["requests"] += len(json.loads(rec["tried"]))
            n = stats["asked"]
        if progress:
            progress(n, len(items), rec)
        if delay:
            time.sleep(delay)

    t0 = time.time()
    if workers == 1:
        for it in items:
            one(it)
            if halt.is_set():
                break
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="snapinsight-fetch") as pool:
            list(pool.map(one, items))
    stats["workers"] = workers
    stats["seconds"] = round(time.time() - t0, 1)
    case = Case(case_path)
    case.custody("remote-media-fetch", {"started": started, "scope": scope, "conversation": conv, "message_id": message_id,
                                        "hosts": sorted({b[0] for b in buckets}), **stats,
                                        "note": "plain HTTPS GET of media objects on Snapchat's CDN; no account, token or receipt"})
    case.commit()
    case.close()
    return stats
