"""Optional: fetch message media, Memories and vault items from Snapchat's content servers and decrypt them.

This is the only part of SnapInsight that uses the network, and it never runs
unless the examiner starts it.  Every run is written to the case's
hash-chained custody log.

What it does, and what it does not do
-------------------------------------
Each media item of a message stores (arroyo ``message_content`` 4.5[]):

* a 21-character media id,
* an AES-256 key (32 bytes) and IV (16 bytes),
* sometimes the full CDN address ``https://<host>/<bucket>/<media id>?bo=..&uc=4``.

The server object is AES-256-CBC ciphertext with PKCS#7 padding.  Where the
phone's cache holds the same item, the decrypted download equals the cached
file (the cache keeps the padding bytes).

The ``bo`` query value is not a signature: it is a tiny fixed protobuf naming
the storage bucket, so the address can be rebuilt from the media id when the
message does not store it.

The request is a plain HTTPS GET of that one object.  No account, cookie or
token is used, nothing is sent to Snapchat's messaging service, and therefore
no "opened", "viewed" or "screenshot" state changes and no receipt is produced.
Snapchat's CDN will, like any web server, see the requesting IP address.

Memories (the My Eyes Only vault included) are the same kind of object: ``memories.db`` stores the address of
each saved snap's media, thumbnail and overlay, and the snap's own key and IV.  For these only the stored address
is asked; none is rebuilt.  A thumbnail is a small pack (count, then length and picture for each) and is unpacked.

Snapchat deletes server copies once every recipient has opened a snap and
after its retention period, so older items return 404.  Only hosts under
``sc-cdn.net`` are ever contacted and redirects are refused, because addresses
come from evidence and must not be able to steer the tool anywhere else.
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import http.client
import io
import json
import os
import socket
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Callable, Dict, Iterable, List, Optional, Tuple

ALLOWED_SUFFIX = ".sc-cdn.net"
# (host, bucket path, bo value), the most common first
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


def thumbnail_parts(b: bytes) -> Optional[List[Tuple[int, bytes]]]:
    """The pictures inside a Memories thumbnail as the servers hold it: a little-endian count, then for each picture
    its length and its bytes.  -> [(offset, picture)], or None when the bytes are not exactly such a pack."""
    if len(b) < 12:
        return None
    count = int.from_bytes(b[:4], "little")
    if not 1 <= count <= 16:
        return None
    out, off = [], 4
    for _ in range(count):
        if off + 4 > len(b):
            return None
        n = int.from_bytes(b[off:off + 4], "little")
        off += 4
        if n < 12 or off + n > len(b) or sniff(b[off:off + n]) not in ("jpeg", "png", "webp", "gif"):
            return None
        out.append((off, b[off:off + n]))
        off += n
    return out if off == len(b) else None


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
OBJECT_SECONDS = 240.0         # one file may take this long in all
TOO_LARGE = -3                 # in place of an HTTP status: the object is larger than MAX_DOWNLOAD
ANSWERS = (200, 404, 410)      # replies that say something about the file; a refusal, a busy server or silence does not
ASK_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
MAX_DOWNLOAD = 512 << 20       # one encrypted object; a snap's media is far smaller
MAX_BUNDLE_MEMBER = 256 << 20  # a snap's media or overlay unpacks to far less; a larger member is recorded, not unpacked
MAX_BUNDLE_TOTAL = 512 << 20   # everything unpacked from one bundle together
UPLOAD_WINDOW_S = 300           # an upload normally lands within seconds before the message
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


def read_capped(r, cap: int, deadline: Optional[float] = None) -> bytes:
    """Read a whole reply of at most ``cap`` bytes.

    A larger stated or actual size raises ValueError.  A reply that ends before its stated size raises
    ConnectionError: half a file must never be taken for the file.  ``deadline`` (time.monotonic) bounds the whole
    reply, because a timeout on the socket alone never ends a reply that keeps dripping."""
    stated = ((r.headers.get("Content-Length") if hasattr(r.headers, "get") else None) or "").strip()
    size = int(stated) if stated.isdigit() else None
    if size is not None and size > cap:
        raise ValueError(f"the server says the object is {size:,} bytes, more than the {cap:,} allowed")
    read = getattr(r, "read1", r.read)
    out, n = [], 0
    while True:
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError(f"the file was still arriving after {OBJECT_SECONDS:g} seconds")
        ch = read(min(1 << 18, cap + 1 - n))
        if not ch:
            break
        n += len(ch)
        if n > cap:
            raise ValueError(f"the object is larger than the {cap:,} bytes allowed")
        out.append(ch)
    if size is not None and n < size:
        raise ConnectionError(f"the connection closed after {n:,} of {size:,} bytes")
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


def _why(e: BaseException) -> str:
    """A network error in words an examiner can act on."""
    e = getattr(e, "reason", None) if isinstance(getattr(e, "reason", None), BaseException) else e
    if isinstance(e, socket.gaierror):
        return "the server's name could not be looked up (is this computer online?)"
    if isinstance(e, ssl.SSLCertVerificationError):
        return "the server's certificate could not be verified: " + (e.verify_message or str(e))
    if isinstance(e, (ConnectionResetError, ConnectionAbortedError, http.client.RemoteDisconnected)):
        return "the server closed the connection without answering"
    return (str(e) or type(e).__name__)[:200]


def http_get(url: str, timeout: float = 30.0) -> Tuple[int, bytes, Dict[str, str]]:
    """One GET.  No cookies, no credentials, no redirects.  -> (status, body, headers); -1 when nothing answered."""
    if not allowed(url):
        return -2, b"", {"error": "address outside sc-cdn.net refused"}
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers=ASK_HEADERS)
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, read_capped(r, MAX_DOWNLOAD, time.monotonic() + OBJECT_SECONDS), {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, b"", {k.lower(): v for k, v in e.headers.items()}
    except ValueError as e:
        return TOO_LARGE, b"", {"error": str(e)}
    except Exception as e:  # network down, TLS error, timeout
        return -1, b"", {"error": _why(e)}


class Connections:
    """Asks the content servers, keeping one connection per server and worker open between questions.

    An item without a stored address is looked for in about twenty storage buckets, so most of a bulk run is short
    "not here" replies.  A new TLS connection for each would take several times as long, and is what a busy network
    drops first.  The rules are those of a single plain GET: only https addresses under sc-cdn.net, the certificate
    is checked, redirects are not followed, and no cookie, account or token is sent."""

    def __init__(self, timeout: float = 30.0, connect: Optional[Callable] = None):
        self.timeout = timeout
        self._tls = None if connect else ssl.create_default_context()
        self._connect = connect or (lambda host, t: http.client.HTTPSConnection(host, timeout=t, context=self._tls))
        self._proxy = not connect and bool(urllib.request.getproxies().get("https"))
        self._mine = threading.local()
        self._lock, self._open, self._closed = threading.Lock(), set(), False

    def get(self, url: str) -> Tuple[int, bytes, Dict[str, str]]:
        if not allowed(url):
            return -2, b"", {"error": "address outside sc-cdn.net refused"}
        u = urllib.parse.urlsplit(url)
        if self._proxy and not urllib.request.proxy_bypass(u.hostname):
            return http_get(url, self.timeout)          # a network that requires a proxy: the system's settings apply
        try:
            return self._ask(u.hostname, u.path + ("?" + u.query if u.query else ""))
        except ValueError as e:
            self._drop(u.hostname)
            return TOO_LARGE, b"", {"error": str(e)}
        except Exception as e:                          # network down, TLS error, timeout, connection lost
            self._drop(u.hostname)
            return -1, b"", {"error": _why(e)}

    def _ask(self, host: str, target: str):
        mine = self._mine.__dict__.setdefault("by_host", {})
        for _ in range(2):
            c, kept = mine.get(host), host in mine
            if c is None:
                c = mine[host] = self._connect(host, self.timeout)
                with self._lock:
                    if self._closed:
                        raise ConnectionError("the run was stopped")
                    self._open.add(c)
            try:
                c.request("GET", target, headers=ASK_HEADERS)
                r = c.getresponse()
                break
            except (ConnectionError, http.client.BadStatusLine, http.client.CannotSendRequest, ssl.SSLEOFError):
                self._drop(host)
                if not kept:
                    raise
                # a server may close a connection that was idle for a moment: ask once more on a new one
        headers = {k.lower(): v for k, v in r.headers.items()}
        if r.status == 200:
            body = read_capped(r, MAX_DOWNLOAD, time.monotonic() + OBJECT_SECONDS)
        else:
            body, rest = b"", r.read(1 << 16)
            if len(rest) == 1 << 16:                    # an unusually long error page: not worth reading to its end
                self._drop(host)
        r.close()
        return r.status, body, headers

    def _drop(self, host: str):
        c = self._mine.__dict__.get("by_host", {}).pop(host, None)
        if c is not None:
            with self._lock:
                self._open.discard(c)
            c.close()

    def close(self):
        """Close every connection, also those another thread is waiting on: a stopped run ends at once."""
        with self._lock:
            self._closed, todo, self._open = True, list(self._open), set()
        for c in todo:
            try:
                if c.sock is not None:
                    c.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()


# --------------------------------------------------------------------------- the store next to the case
class RemoteStore:
    def __init__(self, case_dir: str):
        self.case_dir = case_dir
        self.dir = os.path.join(case_dir, "remote_media")
        self.path = os.path.join(case_dir, "remote.db")

    _ready = False

    def db(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=60)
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

    def statuses(self) -> Dict[str, str]:
        """What came of every item asked for so far."""
        if not self.exists():
            return {}
        c = self.db()
        out = {r[0]: r[1] for r in c.execute("select media_id, status from remote_media")}
        c.close()
        return out

    def summary(self, exclude: Optional[Iterable[str]] = None) -> Dict:
        """What was asked for so far, by outcome and by file type.  ``exclude`` leaves items out by id: the store also
        holds the objects of saved snaps, which a page about message media must not count."""
        if not self.exists():
            return {"total": 0, "by_status": [], "by_type": []}
        skip = set(exclude or ())
        c = self.db()
        rows = [r for r in c.execute("select media_id, status, plain_size, type from remote_media") if r[0] not in skip]
        c.close()
        by_status: Dict[str, Dict] = {}
        by_type: Dict[str, int] = {}
        for _mid, status, size, kind in rows:
            e = by_status.setdefault(status, {"status": status, "n": 0, "bytes": None})
            e["n"] += 1
            if size is not None:
                e["bytes"] = (e["bytes"] or 0) + size
            if status == "recovered":
                by_type[kind] = by_type.get(kind, 0) + 1
        return {"total": len(rows), "by_status": sorted(by_status.values(), key=lambda e: -e["n"]),
                "by_type": [{"type": k, "n": n} for k, n in sorted(by_type.items(), key=lambda kv: -kv[1])]}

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
        cands.append((item["url"], item.get("address_source") or "stored in the message"))
    for b in ([] if item.get("only_stored_address") else buckets):
        u = build_url(b, mid)
        if all(u != c[0] for c in cands):
            cands.append((u, f"rebuilt from the media id (bucket {b[1]} on {b[0]})"))
    body, headers = b"", {}
    for url, how in cands:
        code, body, headers = get(url)
        if code == -2:                             # evidence named an address that is not Snapchat's: never contacted
            rec["http"], rec["error"] = rec["http"] or code, "the address stored in the message is outside sc-cdn.net and was not contacted"
            continue
        u = urllib.parse.urlparse(url)
        rec["tried"].append({"bucket": u.path.split("/")[1], "host": u.hostname, "http": code,
                             **({"tries": headers["x-tries"]} if headers.get("x-tries") else {})})
        rec["http"], rec["url"], rec["address_source"] = code, url, how
        if code == 200 or code not in ANSWERS:
            break
    rec["tried"] = json.dumps(rec["tried"])
    if rec["http"] == TOO_LARGE:
        rec["status"], rec["error"] = "undecryptable", headers.get("error")
        return rec
    if rec["http"] != 200:
        # "Not on server" is said only when every address was asked and each one answered that it has no such file.
        rec["status"] = "not on server" if rec["http"] in ANSWERS else "failed"
        if rec["status"] == "failed" and rec["http"] != -2:
            rec["error"] = headers.get("error") or f"the server refused the request (HTTP {rec['http']})"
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
    pack = thumbnail_parts(pt) if kind == "unknown" and padded else None
    if (kind == "unknown" and not pack) or not padded:
        rec["status"], rec["error"] = "undecryptable", "the decrypted bytes are not a known media type (wrong key for this object?)"
        return rec
    os.makedirs(store.dir, exist_ok=True)
    # The name keeps the readable part of the media id and adds a hash of the whole id, so two ids that clean
    # to the same text never share a file; nothing already in the folder is replaced.
    safe = ("".join(ch for ch in mid if ch.isalnum() or ch in "-_")[:48] + "-" +
            hashlib.sha256(mid.encode("utf-8", "surrogatepass")).hexdigest()[:10]).lstrip("-")
    members = []
    if pack:                # a Memories thumbnail: the file kept is the picture; sizes and hashes below are the whole object's
        kind = sniff(pack[0][1])
        rel = _write_new(store.dir, f"{safe}.{'jpg' if kind == 'jpeg' else kind}", pack[0][1])
        for n, (off, data) in enumerate(pack):
            mk = sniff(data)
            mrel = rel if n == 0 else _write_new(store.dir, f"{safe}__{n}_thumbnail.{'jpg' if mk == 'jpeg' else mk}", data)
            members.append({"name": f"thumbnail {n + 1} of {len(pack)}", "role": "thumbnail", "type": mk, "size": len(data), "path": mrel,
                            "sha256": hashlib.sha256(data).hexdigest(), "offset": off})
    else:
        rel = _write_new(store.dir, f"{safe}.{ 'jpg' if kind == 'jpeg' else kind}", pt)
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
    """Media items worth asking the server for, newest first, one row per distinct media id.

    ``scope``: ``missing`` / ``deleted`` / ``all`` for message media; ``memories`` for every stored object of every
    saved snap; ``vault`` for the objects of the snaps in My Eyes Only now."""
    if scope in MEMORY_SCOPES:
        return _memory_candidates(case_db, scope, limit, skip)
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


MEMORY_SCOPES = ("memories", "vault")


def _memory_candidates(case_db: sqlite3.Connection, scope: str, limit: int, skip: Iterable[str]) -> List[Dict]:
    if not case_db.execute("select 1 from sqlite_master where type='table' and name='memory_media'").fetchone():
        return []                                    # a case made before Memories addresses were kept
    where = "url is not null and key_b64 is not null and iv_b64 is not null"
    if scope == "vault":
        where += " and is_private=1 and coalesce(marked_deleted, 0)=0"
    skip, out, seen = set(skip), [], set()
    for r in case_db.execute(f"select object_id, key_b64, iv_b64, url, role, snap_id, captured_ts from memory_media where {where} "
                             "order by captured_ts desc, id"):
        if r[0] in seen or r[0] in skip:
            continue
        seen.add(r[0])
        out.append({"media_id": r[0], "key_b64": r[1], "iv_b64": r[2], "url": r[3], "role": r[4], "snap_id": r[5], "created_ts": r[6],
                    "file_relpath": None, "message_id": None, "only_stored_address": True, "address_source": "stored with the Memory"})
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------- one run
TRIES = 4                                    # for one address, while other questions are being answered
SILENT_TRIES = 5                             # for one address, while nothing at all is answered
PAUSES = (1, 2, 5, 10, 20, 30, 45, 60)       # seconds between tries; the last one repeats
PATIENCE, PATIENCE_FEW = 300, 45             # seconds without any answer before a run gives up (a few items: sooner)


class _Clock:
    now = staticmethod(time.monotonic)
    sleep = staticmethod(time.sleep)


class _Line:
    """The line to the servers that the workers of one run share: who may ask, when to ask again, when to give up.

    A timeout, a dropped connection or a busy server says nothing about the file that was asked for, so the question
    is asked again.  While other questions are being answered the trouble is with that one address.  When nothing is
    answered any more the connection is gone, or the server wants a pause: then everybody waits, longer each time,
    until something is answered or ``patience`` seconds have passed."""

    def __init__(self, get, clock, patience, stop, changed):
        self.get, self.clock, self.patience, self.stop, self.changed = get, clock, patience, stop, changed
        self.lock = threading.Lock()
        self.answered = self.requests = 0
        self.silent_since: Optional[float] = None
        self.round, self.open_at = 0, 0.0
        self.over: Optional[Tuple[str, str]] = None          # (outcome, sentence) once the run must end early
        self.tries = TRIES, SILENT_TRIES

    def end(self, outcome: str, sentence: str):
        with self.lock:
            self.over = self.over or (outcome, sentence)

    def _wait(self, until: Callable[[], float]) -> bool:
        """Wait until the clock reaches ``until()``; False when the run is over."""
        while True:
            if self.stop and self.stop():
                self.end("stopped", "Stopped by the examiner.")
            if self.over:
                return False
            left = until() - self.clock.now()
            if left <= 0:
                return True
            self.clock.sleep(min(left, 0.25))

    def ask(self, url: str) -> Tuple[int, bytes, Dict[str, str]]:
        """``get`` with patience: a status outside ANSWERS means that nobody answered about this file."""
        tries = alone = 0
        code, body, headers = -1, b"", {"error": "the run was stopped"}
        while self._wait(lambda: self.open_at):
            before = self.answered
            code, body, headers = self.get(url)
            tries += 1
            with self.lock:
                self.requests += 1
            if code in ANSWERS or code in (-2, TOO_LARGE):
                self._heard()
                return code, body, ({**headers, "x-tries": tries} if tries > 1 else headers)
            others = self.answered > before
            alone += others
            pause = self._missed(code, headers, others)
            if alone >= self.tries[0] or tries >= self.tries[1]:
                break
            if pause and not self._wait(lambda t=self.clock.now() + PAUSES[min(alone, len(PAUSES)) - 1]: t):
                break
        return code, body, {**headers, "x-tries": tries}

    def _heard(self):
        with self.lock:
            self.answered += 1
            waited, self.silent_since, self.round, self.open_at = self.round, None, 0, 0.0
        if waited:
            self.changed("asking", "", 0)

    def _missed(self, code: int, headers: Dict[str, str], others: bool) -> bool:
        """Note a question without an answer.  True: only this worker pauses; False: everybody does."""
        why = headers.get("error") or f"HTTP {code}"
        after = str(headers.get("retry-after") or "").strip()
        asked = min(int(after), 900) if after.isdigit() else 0
        with self.lock:
            now = self.clock.now()
            if others and not asked:
                return True
            if self.silent_since is None:
                self.silent_since = now
            silent = now - self.silent_since
            if silent < self.patience:
                if now < self.open_at:               # somebody noticed first: this pause is already running
                    return False
                wait = max(PAUSES[min(self.round, len(PAUSES) - 1)], asked)
                self.round, self.open_at = self.round + 1, now + wait
        if silent >= self.patience:
            if code == -1:
                self.end("no connection", f"No answer from Snapchat's servers for {_span(silent)}. Last error: {why}.")
            else:
                self.end("refused", f"Snapchat's servers refused the requests (HTTP {code}) for {_span(silent)}.")
        else:
            self.changed("waiting", why, wait)
        return False


def _keep_awake(on: bool):
    """While a run is going, keep Windows from going to sleep by itself: a sleeping computer downloads nothing."""
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(0x80000001 if on else 0x80000000))


def unfinished_runs(db: sqlite3.Connection) -> List[Dict]:
    """Runs whose start is in the custody log and whose end is not: the program was closed, or the PC went down."""
    started: Dict = {}
    for action, detail in db.execute("select action, detail from custody where action like 'remote-media-fetch%' order by seq"):
        d = json.loads(detail or "{}")
        if action == "remote-media-fetch-started":
            started[d.get("run")] = d
        else:
            started.pop(d.get("run"), None)
    return list(started.values())


def run(case_dir: str, scope: str = "missing", conv: Optional[str] = None, message_id: Optional[int] = None,
        limit: int = 200, delay: float = 0.2, retry_failed: bool = False, progress: Optional[Callable] = None,
        get: Optional[Callable] = None, stop: Optional[Callable[[], bool]] = None, workers: int = 6,
        tell: Optional[Callable[[Dict], None]] = None, clock=_Clock) -> Dict:
    """Ask for a batch of files, record every answer, and log the run in the case's custody chain.

    Items that got no answer in an earlier run are asked for again; items the server answered about are not, unless
    ``retry_failed``.  ``progress(n, total, record)`` is called for each item; ``tell(state)`` whenever anything a
    display shows has changed.  The result says how the run ended (``outcome``, ``message``) and how many items are
    still without an answer (``left``)."""
    from .case import Case
    case_path = os.path.join(case_dir, "case.snapinsight.db")
    ro = sqlite3.connect(f"file:{urllib.parse.quote(case_path)}?mode=ro", uri=True)
    root = (ro.execute("select value from meta where key='evidence_root'").fetchone() or [None])[0]
    store = RemoteStore(case_dir)
    skip = [m for m, s in store.statuses().items() if s == "recovered" or (s != "failed" and not retry_failed)]
    items = candidates(ro, scope, conv, message_id, limit, skip)
    buckets = learn_buckets(r[0] for r in ro.execute("select url from message_media where url is not null and url<>''"))
    ro.close()

    workers = max(1, min(int(workers or 1), 12, max(1, len(items))))
    started = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    about = {"run": os.urandom(6).hex(), "started": started, "scope": scope, "conversation": conv, "message_id": message_id,
             "hosts": sorted({b[0] for b in buckets})}
    lock = threading.Lock()
    status_of: Dict[str, str] = {}                       # what each item asked for came to
    size_of: Dict[str, int] = {}
    shown = {"state": "asking", "why": "", "wait_s": 0}

    def counts() -> Dict:
        n = {k: 0 for k in ("recovered", "not on server", "undecryptable", "failed")}
        for s in status_of.values():
            n[s] += 1
        return n

    def changed(state=None, why="", wait=0):
        with lock:
            if state:
                shown.update(state=state, why=why, wait_s=wait)
            now = {**shown, "done": len(status_of), "total": len(items), **counts(), "bytes": sum(size_of.values()),
                   "requests": line.requests}
        if tell:
            tell(now)

    connections = None if get else Connections()
    line = _Line(get or connections.get, clock, PATIENCE if len(items) > 10 else PATIENCE_FEW, stop, changed)

    def one(it) -> Optional[str]:
        cached = None
        if it.get("file_relpath") and root:
            try:
                with open(os.path.join(root, *it["file_relpath"].split("/")), "rb") as fh:
                    cached = fh.read()
            except OSError:
                cached = None
        try:
            rec = fetch_one(store, it, buckets, get=line.ask, cached_bytes=cached)
            if line.over and rec["status"] == "failed":
                return None                              # the run ended while this one was being asked for
            save(store, rec)
        except (OSError, sqlite3.Error) as e:
            line.end("error", f"The download could not be saved in the case folder: {getattr(e, 'strerror', None) or e}.")
            return None
        with lock:
            status_of[it["media_id"]] = rec["status"]
            size_of[it["media_id"]] = rec["plain_size"] or 0
            n = len(status_of)
        if progress:
            progress(n, len(items), rec)
        changed()
        if delay:
            clock.sleep(delay)
        return rec["status"]

    def ask_all(todo: List[Dict]):
        from concurrent.futures import ThreadPoolExecutor, wait
        turn = iter(todo)

        def worker():
            while not line.over:
                if stop and stop():
                    line.end("stopped", "Stopped by the examiner.")
                    return
                with lock:
                    it = next(turn, None)
                if it is None:
                    return
                one(it)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="snapinsight-fetch") as pool:
            running = {pool.submit(worker) for _ in range(workers)}
            while running:
                try:
                    finished, running = wait(running, timeout=0.3)
                    if stop and stop():
                        line.end("stopped", "Stopped by the examiner.")
                except KeyboardInterrupt:
                    finished = set()
                    line.end("stopped", "Stopped by the examiner.")
                if line.over and connections:
                    connections.close()                  # do not wait for replies nobody will use
                for f in finished:
                    if f.exception():
                        line.end("error", f"{type(f.exception()).__name__}: {f.exception()}")
                        raise f.exception()

    if not items:
        changed("asking")
        return {"outcome": "finished", "message": "Nothing left to ask for: the servers have already answered about every item in this group.",
                "items": 0, "asked": 0, **counts(), "left": 0, "bytes": 0, "requests": 0, "workers": 0, "seconds": 0.0}

    case = Case(case_path)
    t0 = time.time()
    _keep_awake(True)
    try:
        for cut in unfinished_runs(case.db):
            c = store.db()
            kept = dict(c.execute("select status, count(*) from remote_media where fetched_utc>=? group by 1", (cut.get("started") or "",)))
            c.close()
            case.custody("remote-media-fetch-interrupted", {
                "run": cut.get("run"), "started": cut.get("started"), "items": cut.get("items"), "recorded_since": kept,
                "note": "no end was logged for this run; the program was probably closed while it was running"})
        case.custody("remote-media-fetch-started", {**about, "items": len(items), "workers": workers})
        changed("asking")
        ask_all(items)
        again = [it for it in items if status_of.get(it["media_id"]) == "failed"]
        if again and not line.over:                      # a last try for what stayed without an answer
            line.tries = 2, 2
            changed("again")
            ask_all(again)
    except BaseException as e:
        line.end("error", f"{type(e).__name__}: {e}")
        raise
    finally:
        _keep_awake(False)
        if connections:
            connections.close()
        n = counts()
        left = len(items) - len(status_of) + n["failed"]
        outcome, message = line.over or ("finished", "Every item was answered." if not left else
                                         f"{left:,} item{'s' if left > 1 else ''} got no answer; the next run asks for "
                                         f"{'them' if left > 1 else 'it'} again.")
        stats = {"outcome": outcome, "message": message, "items": len(items), "asked": len(status_of), **n, "left": left,
                 "bytes": sum(size_of.values()), "requests": line.requests, "workers": workers,
                 "seconds": round(time.time() - t0, 1)}
        case.custody("remote-media-fetch", {**about, **stats,
                                            "note": "plain HTTPS GET of media objects on Snapchat's CDN; no account, token or receipt"})
        case.commit()
        case.close()
    return stats
