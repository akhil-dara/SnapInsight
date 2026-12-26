"""My Eyes Only: the private vault inside Memories.

What the phone stores (``memories.db``, table ``memories_meo_confidential``; older app versions kept the same three
values in a preferences file as ``meo_hashed_passcode``, ``meo_master_key`` and ``meo_master_iv``):

* ``hashed_passcode``: bcrypt (``$2a$``, cost 6) of the passcode.  The app offers four digits, or a passphrase of at
  least 16 characters with a letter and a number.  The app compares it on the phone; no server is asked.
* ``master_key`` and ``master_key_iv``: an AES-256 key and a 16-byte IV, in base64.  They are not wrapped by the
  passcode: changing the passcode leaves them as they are.  The passcode gates the screen, not the keys.

Each vault item's own key and IV (``memories_snap.encrypted_media_key`` and ``encrypted_media_iv``) are encrypted with
the master key and IV (AES-256-CBC, PKCS#7).  Where the app also kept the item's key in the clear
(``media_key``, ``media_iv``) the two can be compared, which the Memories stage does for every item.

A record that was replaced (new passcode) or deleted (vault reset) can remain in the main file, in the write-ahead
log or in released space; ``find_records`` reports every copy with the file, page or frame, and offset it stands at.

Nothing in this module uses the network or writes to the evidence.
"""
from __future__ import annotations

import base64
import binascii
import hmac
import os
import re
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

HASH = re.compile(rb"\$2[abxy]\$(\d\d)\$[./A-Za-z0-9]{53}")
# the hash, then (when intact) the key and IV as the app writes them: base64, each usually followed by a line break
RECORD = re.compile(rb"(\$2[abxy]\$\d\d\$[./A-Za-z0-9]{53})(?:([A-Za-z0-9+/]{43}=)\n?([A-Za-z0-9+/]{22}==)\n?)?")
PREF_NAMES = ("meo_hashed_passcode", "meo_master_key", "meo_master_iv")
PASSPHRASE_RULE = "a passphrase of at least 16 characters with a letter and a number"
MAX_COST = 12                       # the app writes 6; anything far above it is not this app's record and would not finish


# --------------------------------------------------------------------------- bcrypt, built in
_ALPHABET = b"./ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_INDEX = {c: i for i, c in enumerate(_ALPHABET)}
_INITIAL: Optional[Tuple[List[int], List[List[int]]]] = None
_INITIAL_LOCK = threading.Lock()


def _pi_words(n: int) -> List[int]:
    """The first ``n`` 32-bit words of the fractional part of pi: Blowfish's starting tables."""
    bits = 32 * n + 64                                  # 64 guard bits
    one = 1 << bits

    def arctan_inverse(x: int) -> int:
        total = term = one // x
        x2, k, sign = x * x, 3, -1
        while term:
            term //= x2
            total += sign * (term // k)
            sign, k = -sign, k + 2
        return total

    frac = (16 * arctan_inverse(5) - 4 * arctan_inverse(239) - 3 * one) >> 64
    return [(frac >> (32 * (n - 1 - i))) & 0xFFFFFFFF for i in range(n)]


def _initial() -> Tuple[List[int], List[List[int]]]:
    global _INITIAL
    with _INITIAL_LOCK:
        if _INITIAL is None:
            w = _pi_words(18 + 4 * 256)
            if w[0] != 0x243F6A88 or w[1] != 0x85A308D3 or w[-1] != 0x3AC372E6:
                raise RuntimeError("Blowfish tables did not compute correctly")
            _INITIAL = (w[:18], [w[18 + 256 * i: 18 + 256 * (i + 1)] for i in range(4)])
        return _INITIAL


def _words(data: bytes, count: int) -> List[int]:
    """``count`` big-endian 32-bit words read from ``data``, which repeats as often as needed."""
    n = len(data)
    reps = data * (4 * count // n + 2)
    return list(struct.unpack(f">{count}I", reps[:4 * count]))


def _decode64(text: bytes, length: int) -> bytes:
    out, bits, acc = bytearray(), 0, 0
    for c in text:
        acc = (acc << 6) | _INDEX[c]
        bits += 6
        if bits >= 8:
            bits -= 8
            out.append((acc >> bits) & 0xFF)
    return bytes(out[:length])


def _encode64(data: bytes) -> bytes:
    out, bits, acc = bytearray(), 0, 0
    for b in data:
        acc = (acc << 8) | b
        bits += 8
        while bits >= 6:
            bits -= 6
            out.append(_ALPHABET[(acc >> bits) & 63])
    if bits:
        out.append(_ALPHABET[(acc << (6 - bits)) & 63])
    return bytes(out)


def hashpw(password: bytes, salt: bytes) -> bytes:
    """bcrypt of ``password`` with ``salt`` (``$2a$NN$`` and 22 characters; a whole hash may be given), in pure Python.

    The same result as any bcrypt library; slower by a factor of several hundred, so it is used for single checks and
    where the optional ``bcrypt`` module is absent.
    """
    m = re.match(rb"\$2[abxy]\$(\d\d)\$([./A-Za-z0-9]{22})", salt)
    if not m or not 4 <= int(m[1]) <= MAX_COST:
        raise ValueError("not a bcrypt salt this tool computes")
    cost, raw_salt = int(m[1]), _decode64(m[2], 16)
    p0, s0 = _initial()
    P = list(p0)
    S0, S1, S2, S3 = (list(x) for x in s0)
    key = (bytes(password) + b"\0")[:72]
    key_words, salt_p = _words(key, 18), _words(raw_salt, 18)
    salt_words = _words(raw_salt, 4)
    M = 0xFFFFFFFF

    def enc(L, R, P=P, S0=S0, S1=S1, S2=S2, S3=S3, M=M):
        L ^= P[0]
        R ^= ((((S0[L >> 24] + S1[(L >> 16) & 255]) ^ S2[(L >> 8) & 255]) + S3[L & 255]) & M) ^ P[1]
        L ^= ((((S0[R >> 24] + S1[(R >> 16) & 255]) ^ S2[(R >> 8) & 255]) + S3[R & 255]) & M) ^ P[2]
        R ^= ((((S0[L >> 24] + S1[(L >> 16) & 255]) ^ S2[(L >> 8) & 255]) + S3[L & 255]) & M) ^ P[3]
        L ^= ((((S0[R >> 24] + S1[(R >> 16) & 255]) ^ S2[(R >> 8) & 255]) + S3[R & 255]) & M) ^ P[4]
        R ^= ((((S0[L >> 24] + S1[(L >> 16) & 255]) ^ S2[(L >> 8) & 255]) + S3[L & 255]) & M) ^ P[5]
        L ^= ((((S0[R >> 24] + S1[(R >> 16) & 255]) ^ S2[(R >> 8) & 255]) + S3[R & 255]) & M) ^ P[6]
        R ^= ((((S0[L >> 24] + S1[(L >> 16) & 255]) ^ S2[(L >> 8) & 255]) + S3[L & 255]) & M) ^ P[7]
        L ^= ((((S0[R >> 24] + S1[(R >> 16) & 255]) ^ S2[(R >> 8) & 255]) + S3[R & 255]) & M) ^ P[8]
        R ^= ((((S0[L >> 24] + S1[(L >> 16) & 255]) ^ S2[(L >> 8) & 255]) + S3[L & 255]) & M) ^ P[9]
        L ^= ((((S0[R >> 24] + S1[(R >> 16) & 255]) ^ S2[(R >> 8) & 255]) + S3[R & 255]) & M) ^ P[10]
        R ^= ((((S0[L >> 24] + S1[(L >> 16) & 255]) ^ S2[(L >> 8) & 255]) + S3[L & 255]) & M) ^ P[11]
        L ^= ((((S0[R >> 24] + S1[(R >> 16) & 255]) ^ S2[(R >> 8) & 255]) + S3[R & 255]) & M) ^ P[12]
        R ^= ((((S0[L >> 24] + S1[(L >> 16) & 255]) ^ S2[(L >> 8) & 255]) + S3[L & 255]) & M) ^ P[13]
        L ^= ((((S0[R >> 24] + S1[(R >> 16) & 255]) ^ S2[(R >> 8) & 255]) + S3[R & 255]) & M) ^ P[14]
        R ^= ((((S0[L >> 24] + S1[(L >> 16) & 255]) ^ S2[(L >> 8) & 255]) + S3[L & 255]) & M) ^ P[15]
        L ^= ((((S0[R >> 24] + S1[(R >> 16) & 255]) ^ S2[(R >> 8) & 255]) + S3[R & 255]) & M) ^ P[16]
        return R ^ P[17], L

    def expand(words: Sequence[int], data: Optional[Sequence[int]] = None):
        for i in range(18):
            P[i] ^= words[i]
        L = R = 0
        j = 0
        for i in range(0, 18, 2):
            if data is not None:
                L ^= data[j & 3]
                R ^= data[(j + 1) & 3]
                j += 2
            L, R = enc(L, R)
            P[i], P[i + 1] = L, R
        for box in (S0, S1, S2, S3):
            for i in range(0, 256, 2):
                if data is not None:
                    L ^= data[j & 3]
                    R ^= data[(j + 1) & 3]
                    j += 2
                L, R = enc(L, R)
                box[i], box[i + 1] = L, R

    expand(key_words, salt_words)
    for _ in range(1 << cost):
        expand(key_words)
        expand(salt_p)
    block = list(struct.unpack(">6I", b"OrpheanBeholderScryDoubt"))
    for _ in range(64):
        for i in (0, 2, 4):
            block[i], block[i + 1] = enc(block[i], block[i + 1])
    return salt[:7] + m[2] + _encode64(struct.pack(">6I", *block)[:23])


# --------------------------------------------------------------------------- checking a passcode
def _fast():
    try:
        import bcrypt
        return bcrypt
    except Exception:                    # not installed, or its compiled part does not load here
        return None


def engines() -> List[str]:
    """The ways a passcode can be checked here, the fastest first."""
    return (["bcrypt module"] if _fast() else []) + ["built in"]


def _hash_bytes(hashed) -> Optional[bytes]:
    try:
        h = hashed.encode("ascii") if isinstance(hashed, str) else bytes(hashed)
    except (AttributeError, TypeError, UnicodeError):
        return None
    m = HASH.fullmatch(h)
    return h if m and 4 <= int(m[1]) <= MAX_COST else None


def cost_of(hashed) -> Optional[int]:
    h = _hash_bytes(hashed)
    return int(h[4:6]) if h else None


def _check(pw: bytes, h: bytes, engine: str) -> bool:
    if engine == "bcrypt module":
        return _fast().checkpw(pw[:72], h)
    return hmac.compare_digest(hashpw(pw, h), h)


def check(passcode: str, hashed, engine: Optional[str] = None) -> bool:
    """Is ``passcode`` the one this hash was made from?  The app hashes the UTF-8 text as typed."""
    h = _hash_bytes(hashed)
    if h is None or passcode is None:
        return False
    try:
        return bool(_check(str(passcode).encode("utf-8"), h, engine or engines()[0]))
    except Exception:
        return False


# --------------------------------------------------------------------------- which codes to try, in which order
COMMON = ("1234 1111 0000 1212 7777 1004 2000 4444 2222 6969 9999 3333 5555 6666 1122 1313 8888 4321 2001 1010 2580 0852 "
          "1379 1397 2468 1357 0123 1230 9876 1001 1221 2112 2020 1100 0011 0007 1235 1236 1984 1987 1999 0101 1231 3112 "
          "0001 9998 1478 3690 7410 8520 9630 1470 2589 3698 1245 4567 5678 6789 7890 0987 1029 1123 2233 4455").split()


def _account_numbers(values: Iterable) -> List[str]:
    out: List[str] = []
    date = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
    for v in values or ():
        s = str(v or "")
        for y, m, d in date.findall(s):
            out += [y, d + m, m + d, y[2:] + m, m + y[2:], d + y[2:], y[2:] + d]
        rest = date.sub(" ", s)
        if re.fullmatch(r"[+\d \-().]+", rest.strip() or "x"):      # a number written with separators
            rest = re.sub(r"[ \-().+]", "", rest)
        for run in re.findall(r"\d{4,}", rest):
            out += [run[-4:], run[:4]] + [run[i:i + 4] for i in range(1, len(run) - 4)]
    return out


def four_digit_candidates(account_values: Iterable = ()) -> List[Tuple[str, str]]:
    """Every four-digit code once, with why it stands where it does: numbers from the account's own details first
    (dates of birth, phone numbers, digits in names), then the codes people choose most often, then years, then the rest."""
    out: List[Tuple[str, str]] = []
    seen = set()

    def add(codes: Iterable[str], why: str):
        for c in codes:
            if len(c) == 4 and c.isdigit() and c not in seen:
                seen.add(c)
                out.append((c, why))

    add(_account_numbers(account_values), "from the account's own details")
    add(COMMON, "a commonly chosen code")
    add((str(y) for y in range(2035, 1939, -1)), "a year")
    add((f"{n:04d}" for n in range(10000)), "the remaining codes in order")
    return out


# --------------------------------------------------------------------------- searching
def search(hashed, candidates: Sequence, progress: Optional[Callable[[int, int], None]] = None,
           stop: Optional[threading.Event] = None, engine: Optional[str] = None, workers: Optional[int] = None) -> Dict:
    """Try ``candidates`` (texts, or (text, why) pairs) in order against one hash.

    Returns ``found`` (the passcode or None), ``tried`` (its position, or how many were tried), ``of``, ``basis`` (the
    why of the one found), ``cancelled``, ``seconds`` and ``engine``.  ``progress(tried, of)`` is called as it goes;
    setting ``stop`` ends it early.
    """
    cands = [c if isinstance(c, tuple) else (c, None) for c in candidates]
    engine = engine or engines()[0]
    out = {"found": None, "tried": 0, "of": len(cands), "basis": None, "cancelled": False, "seconds": 0.0, "engine": engine}
    h = _hash_bytes(hashed)
    if h is None:
        return {**out, "error": "this is not a bcrypt hash the app could have written"}
    t0 = time.monotonic()
    stop = stop or threading.Event()

    def done(index: Optional[int], tried: int) -> Dict:
        if index is not None:
            out.update(found=cands[index][0], basis=cands[index][1], tried=index + 1)
        else:
            out.update(tried=tried, cancelled=stop.is_set() and tried < len(cands))
        out["seconds"] = round(time.monotonic() - t0, 2)
        return out

    if engine != "bcrypt module" or not _fast():
        out["engine"] = "built in"
        for i, (text, _) in enumerate(cands):
            if stop.is_set():
                return done(None, i)
            hit = _check(str(text).encode("utf-8"), h, "built in")
            if progress:
                progress(i + 1, len(cands))
            if hit:
                return done(i, i + 1)
        return done(None, len(cands))

    lib = _fast()
    n = max(1, workers or min(8, (os.cpu_count() or 2) - 1))
    size, hit_event = 16, threading.Event()

    def work(start: int) -> Tuple[int, Optional[int]]:
        end = min(start + size, len(cands))
        for i in range(start, end):
            if stop.is_set() or hit_event.is_set():
                return i - start, None
            if lib.checkpw(str(cands[i][0]).encode("utf-8")[:72], h):      # releases the interpreter lock while it computes
                hit_event.set()
                return i - start + 1, i
        return end - start, None

    tried = 0
    with ThreadPoolExecutor(n) as ex:
        try:
            for count, index in ex.map(work, range(0, len(cands), size)):       # results come back in the order tried
                if index is not None:
                    return done(index, index + 1)
                tried += count
                if progress:
                    progress(tried, len(cands))
                if stop.is_set():
                    break
        finally:
            hit_event.set()                                                   # lets the workers still running end at once
            ex.shutdown(wait=True, cancel_futures=True)
    return done(None, tried)


def describe(result: Dict) -> str:
    """What a search result means, for the screen and the custody log.  Never contains the passcode."""
    found = result.get("found")
    if found:
        return "a four-digit passcode" if len(found) == 4 and found.isdigit() else f"a passphrase of {len(found)} characters"
    if result.get("cancelled"):
        return f"the search was stopped after {result.get('tried', 0):,} of {result.get('of', 0):,}"
    if result.get("of", 0) >= 10000:
        return f"not a four-digit passcode; the app's other choice is {PASSPHRASE_RULE} (16 or more), which no search covers"
    return f"none of the {result.get('of', 0):,} candidates"


# --------------------------------------------------------------------------- keys
def _b64(value, length: int) -> Optional[bytes]:
    try:
        raw = base64.b64decode("".join(str(value).split()), validate=True)
    except (binascii.Error, ValueError, TypeError):
        return None
    return raw if length is None or len(raw) == length else None


def item_key(master_key, master_key_iv, wrapped_key, wrapped_iv) -> Optional[Tuple[bytes, bytes]]:
    """A vault item's own key (32 bytes) and IV (16 bytes), unwrapped with the master key.  None when the values are
    damaged or the master key is not the one they were wrapped with (the padding then does not come out right)."""
    from .remote import aes_cbc_decrypt, unpad
    mk, miv = _b64(master_key, 32), _b64(master_key_iv, 16)
    ek, eiv = _b64(wrapped_key, None), _b64(wrapped_iv, None)
    if not (mk and miv and ek and eiv) or len(ek) % 16 or len(eiv) % 16:
        return None
    try:
        (key, ok1), (iv, ok2) = unpad(aes_cbc_decrypt(mk, miv, ek)), unpad(aes_cbc_decrypt(mk, miv, eiv))
    except ValueError:
        return None
    return (key, iv) if ok1 and ok2 and len(key) == 32 and len(iv) == 16 else None


# --------------------------------------------------------------------------- every copy of the record
def _clean(v) -> Optional[str]:
    if v is None:
        return None
    s = (v.decode("ascii", "replace") if isinstance(v, (bytes, bytearray)) else str(v)).strip()
    return s or None


def _scan(path: str, name: str) -> List[Tuple[Tuple, str, int]]:
    """Every record-shaped stretch of one file: ((hash, key, iv), where, rank).  ``rank`` orders the copies of the
    live record so that the one SQLite reads now comes last."""
    from .sqlite_forensics import read_header, read_wal
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return []
    out = []
    if name.endswith("-wal"):
        page_size, frames = read_wal(path)
        starts = [(f.offset, f) for f in frames]
        for m in RECORD.finditer(data):
            fr = next((f for off, f in reversed(starts) if off <= m.start() < off + (page_size or 0)), None)
            where = (f"{name}: WAL frame {fr.index} (page {fr.pgno}, {fr.generation} generation) offset 0x{m.start() - fr.offset:x}"
                     if fr else f"{name}: byte offset {m.start()} (outside any complete frame)")
            out.append((tuple(_clean(g) for g in m.groups()), where, (2 if fr and fr.generation == "current" else 1, fr.index if fr else 0)))
        return out
    ps = read_header(data[:100]).page_size if name.endswith(".db") or data[:15] == b"SQLite format 3" else 0
    for m in RECORD.finditer(data):
        where = (f"{name}: page {m.start() // ps + 1} offset 0x{m.start() % ps:x}" if ps else f"{name}: byte offset {m.start()}")
        out.append((tuple(_clean(g) for g in m.groups()), where, (0, 0)))
    return out


def _prefs(prefs_dir: Optional[str], prefs_files: Optional[Sequence[str]] = None) -> List[Tuple[Tuple, str]]:
    """Vault records in preferences files.  ``prefs_files``: exactly the files to read (an import passes the ones
    its intake recorded).  ``prefs_dir``: every preferences file of a folder that is not a link; a link points
    outside what was acquired and is never followed."""
    from .evidence import _is_link
    out = []
    if prefs_files is None:
        if not prefs_dir or not os.path.isdir(prefs_dir) or _is_link(prefs_dir):
            return out
        prefs_files = [os.path.join(prefs_dir, f) for f in sorted(os.listdir(prefs_dir))]
    import html
    for full in sorted(prefs_files):
        f = os.path.basename(full)
        try:
            if not f.endswith(".xml") or _is_link(full) or not os.path.isfile(full) or os.path.getsize(full) > 32 << 20:
                continue
            with open(full, "rb") as fh:
                text = fh.read().decode("utf-8", "replace")
        except OSError:
            continue
        if PREF_NAMES[0] not in text:
            continue
        got = {n: _clean(html.unescape(m[1])) for n in PREF_NAMES
               for m in [re.search(r'<string name="%s">([^<]*)</string>' % n, text)] if m}
        h = got.get(PREF_NAMES[0])
        if h and _hash_bytes(h):
            out.append(((h, got.get(PREF_NAMES[1]), got.get(PREF_NAMES[2])), f"shared_prefs/{f}"))
    return out


def find_records(db_path: str, prefs_dir: Optional[str] = None, prefs_files: Optional[Sequence[str]] = None) -> List[Dict]:
    """Every distinct vault record on the phone, the live one first.

    ``state``: ``live`` (the row the table holds now), ``replaced`` (an earlier record; a later one took its place),
    ``deleted`` (no row is left in the table), ``preferences`` (kept by an older app version in a preferences file).
    ``source`` is where the copy stands that SQLite reads (live) or the first copy found (others); ``locations`` lists all.
    """
    from .sqlite_forensics import open_copy
    live: Optional[Tuple] = None
    name = os.path.basename(db_path)
    if os.path.isfile(db_path):
        try:
            with open_copy(db_path) as con:
                row = con.execute("select hashed_passcode, master_key, master_key_iv from memories_meo_confidential limit 1").fetchone()
                if row:
                    live = tuple(_clean(v) for v in row)
        except Exception:               # no such table, or a file SQLite cannot read: the raw search below still runs
            live = None
    hits: List[Tuple[Tuple, str, Tuple]] = []
    for suffix in ("", "-wal", "-journal"):
        if os.path.isfile(db_path + suffix):
            hits += _scan(db_path + suffix, name + suffix)
    full = {h[0]: h for h, _, _ in hits if h[1]}             # hash -> a complete record that carries it
    records: Dict[Tuple, Dict] = {}
    for rec, where, rank in hits:
        if not rec[1] and rec[0] in full:                    # a copy whose key is gone, of a record found whole elsewhere
            rec = full[rec[0]]
        elif not rec[1] and live and rec[0] == live[0]:
            rec = live
        r = records.setdefault(rec, {"hashed_passcode": rec[0], "master_key": rec[1], "master_key_iv": rec[2],
                                     "state": None, "source": where, "locations": [], "copies": 0, "_rank": rank})
        r["locations"].append(where)
        r["copies"] += 1
        if rank > r["_rank"]:
            r["_rank"], r["latest"] = rank, where
    for rec, r in records.items():
        r["state"] = "live" if live and rec == live else ("replaced" if live else "deleted")
        if r["state"] == "live":
            r["source"] = r.pop("latest", r["source"])
        r.pop("latest", None)
        r.pop("_rank", None)
    if live and live not in records:                         # readable through SQLite although the bytes did not match the pattern
        records[live] = {"hashed_passcode": live[0], "master_key": live[1], "master_key_iv": live[2], "state": "live",
                         "source": f"{name}: table memories_meo_confidential", "locations": [f"{name}: table memories_meo_confidential"], "copies": 1}
    for rec, where in _prefs(prefs_dir, prefs_files):
        if rec in records:
            records[rec]["locations"].append(where)
            records[rec]["copies"] += 1
        else:
            records[rec] = {"hashed_passcode": rec[0], "master_key": rec[1], "master_key_iv": rec[2], "state": "preferences",
                            "source": where, "locations": [where], "copies": 1}
    order = {"live": 0, "replaced": 1, "deleted": 2, "preferences": 3}
    return sorted(records.values(), key=lambda r: order[r["state"]])
