"""Schema-less protobuf decoding.

Snapchat stores most of its rich data (messages, conversation metadata, cache
claims, memories snapdocs) as protobuf blobs whose .proto files are not
shipped with the app.  This module decodes any protobuf wire-format blob into
a tree without needing a schema, and offers small helpers to pull values out
of that tree by numeric field path (e.g. ``(4, 4, 2, 1)`` for chat text).

Design rules
------------
* Never raise on malformed input: return ``None`` so callers can fall back to
  showing raw bytes (forensic data is frequently truncated or carved).
* A length-delimited field is ambiguous (string / bytes / nested message).
  We keep the raw bytes and *also* the nested decode when it parses cleanly,
  so the caller decides.  ``Field.text`` gives the UTF-8 reading when valid.
"""
from __future__ import annotations

import base64
import struct
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Iterable, Iterator, List, Optional, Sequence, Tuple, Union

WT_VARINT, WT_I64, WT_LEN, WT_SGROUP, WT_EGROUP, WT_I32 = 0, 1, 2, 3, 4, 5


def readable(s: str) -> bool:
    """Is this text, and not bytes that happen to be valid UTF-8?

    Python's isprintable() alone is too strict: emoji and many scripts contain invisible characters (joiners, direction
    marks, no-break spaces), and emoji newer than Python's Unicode tables count as unassigned.  Control characters and
    other unassigned code points do not occur in text."""
    return s.isprintable() or all(
        c.isprintable() or c in "\r\n\t" or unicodedata.category(c) in ("Cf", "Zs", "Zl", "Zp") or "\U0001F000" <= c <= "\U0001FBFF"
        for c in s)


@dataclass
class Field:
    num: int
    wt: int
    value: Union[int, bytes]
    children: Optional[List["Field"]] = None  # nested decode for WT_LEN, if it parsed

    # ---- convenient readings -------------------------------------------------
    @property
    def raw(self) -> bytes:
        return self.value if isinstance(self.value, (bytes, bytearray)) else b""

    @property
    def text(self) -> Optional[str]:
        if self.wt != WT_LEN:
            return None
        try:
            s = bytes(self.value).decode("utf-8")
        except UnicodeDecodeError:
            return None
        return s

    @property
    def is_printable_text(self) -> bool:
        s = self.text
        return bool(s) and readable(s)

    @property
    def as_uuid(self) -> Optional[str]:
        if self.wt == WT_LEN and len(self.value) == 16:
            return str(uuid.UUID(bytes=bytes(self.value)))
        return None

    @property
    def as_double(self) -> Optional[float]:
        if self.wt == WT_I64:
            return struct.unpack("<d", struct.pack("<Q", self.value))[0]
        return None

    @property
    def as_float(self) -> Optional[float]:
        if self.wt == WT_I32:
            return struct.unpack("<f", struct.pack("<I", self.value))[0]
        return None

    @property
    def as_sint(self) -> Optional[int]:
        if self.wt == WT_VARINT:
            v = self.value
            return (v >> 1) ^ -(v & 1)
        return None

    @property
    def as_int64(self) -> Optional[int]:
        if self.wt == WT_VARINT:
            v = self.value
            return v - (1 << 64) if v >= (1 << 63) else v
        return None


def _varint(buf: bytes, i: int) -> Tuple[int, int]:
    result = 0
    shift = 0
    n = len(buf)
    while True:
        if i >= n:
            raise ValueError("truncated varint")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if b < 0x80:
            return result, i
        shift += 7
        if shift > 70:
            raise ValueError("varint too long")


def decode(buf: bytes, max_depth: int = 12, _depth: int = 0) -> Optional[List[Field]]:
    """Decode a protobuf message into a list of Fields; None if not valid."""
    if not isinstance(buf, (bytes, bytearray, memoryview)):
        return None                      # an int / str / float cell (bytes(int) would allocate that many bytes)
    buf = bytes(buf)
    out: List[Field] = []
    i, n = 0, len(buf)
    try:
        while i < n:
            key, i = _varint(buf, i)
            num, wt = key >> 3, key & 7
            if num == 0 or num > 536870911:
                return None
            if wt == WT_VARINT:
                v, i = _varint(buf, i)
                out.append(Field(num, wt, v))
            elif wt == WT_I64:
                if i + 8 > n:
                    return None
                out.append(Field(num, wt, int.from_bytes(buf[i:i + 8], "little")))
                i += 8
            elif wt == WT_I32:
                if i + 4 > n:
                    return None
                out.append(Field(num, wt, int.from_bytes(buf[i:i + 4], "little")))
                i += 4
            elif wt == WT_LEN:
                ln, i = _varint(buf, i)
                if i + ln > n:
                    return None
                chunk = buf[i:i + ln]
                i += ln
                kids = None
                if _depth < max_depth and ln > 0:
                    kids = decode(chunk, max_depth, _depth + 1)
                    if kids is not None and not _plausible_message(chunk, kids):
                        kids = None
                out.append(Field(num, wt, chunk, kids))
            else:  # groups are deprecated and never seen in Snapchat data
                return None
        return out
    except ValueError:
        return None


def _plausible_message(chunk: bytes, kids: List[Field]) -> bool:
    """Heuristic: reject nested decodes that are almost surely text/UUID/keys."""
    if not kids:
        return False
    # 16-byte UUIDs and 32-byte keys frequently 'decode' as garbage messages.
    if len(chunk) in (16, 32, 12) and any(k.num > 64 for k in kids):
        return False
    try:
        s = chunk.decode("utf-8")
        if s.isprintable() and len(s) >= 2:
            # Printable UTF-8 that also parses as protobuf: prefer text if the
            # decode has implausibly large field numbers.
            if any(k.num > 1000 for k in kids):
                return False
    except UnicodeDecodeError:
        pass
    if any(k.num > 20000 for k in kids):
        return False
    return True


# ---------------------------------------------------------------------------
# path helpers
# ---------------------------------------------------------------------------
Path = Sequence[int]


def find_all(fields: Optional[List[Field]], path: Path) -> List[Field]:
    """All fields matching a numeric path (repeated fields fan out)."""
    if not fields or not path:
        return []
    head, rest = path[0], path[1:]
    res: List[Field] = []
    for f in fields:
        if f.num != head:
            continue
        if not rest:
            res.append(f)
        elif f.children:
            res.extend(find_all(f.children, rest))
    return res


def first(fields: Optional[List[Field]], path: Path) -> Optional[Field]:
    r = find_all(fields, path)
    return r[0] if r else None


def get_int(fields, path, default=None):
    f = first(fields, path)
    return f.value if f is not None and f.wt in (WT_VARINT, WT_I64, WT_I32) else default


def get_text(fields, path, default=None):
    f = first(fields, path)
    if f is None:
        return default
    t = f.text
    return t if t is not None else default


def get_bytes(fields, path) -> Optional[bytes]:
    f = first(fields, path)
    return bytes(f.value) if f is not None and f.wt == WT_LEN else None


def get_uuid(fields, path) -> Optional[str]:
    f = first(fields, path)
    return f.as_uuid if f is not None else None


def uuids(fields, path) -> List[str]:
    return [u for u in (f.as_uuid for f in find_all(fields, path)) if u]


def has(fields, path) -> bool:
    return first(fields, path) is not None


def walk(fields: Optional[List[Field]], prefix: Tuple[int, ...] = ()) -> Iterator[Tuple[Tuple[int, ...], Field]]:
    for f in fields or []:
        p = prefix + (f.num,)
        yield p, f
        if f.children:
            yield from walk(f.children, p)


# ---------------------------------------------------------------------------
# rendering (for the forensic "raw protobuf" panel)
# ---------------------------------------------------------------------------
def to_tree(fields: Optional[List[Field]], max_bytes: int = 96) -> list:
    """JSON-friendly tree used by the UI's protobuf inspector."""
    out = []
    for f in fields or []:
        node = {"n": f.num}
        if f.wt == WT_VARINT:
            node.update(t="varint", v=f.value)
            if f.value > 10 ** 11 and f.value < 10 ** 13:
                node["hint"] = "epoch-ms?"
        elif f.wt == WT_I64:
            d = f.as_double
            node.update(t="fixed64", v=f.value)
            if d is not None and d == d and abs(d) < 1e7 and d != 0:
                node["double"] = d
        elif f.wt == WT_I32:
            node.update(t="fixed32", v=f.value, float=f.as_float)
        else:
            b = bytes(f.value)
            node["len"] = len(b)
            if f.children is not None and not (f.is_printable_text and len(b) > 1):
                node.update(t="message", c=to_tree(f.children, max_bytes))
            elif f.is_printable_text:
                node.update(t="string", v=f.text)
            else:
                u = f.as_uuid
                node.update(t="bytes", hex=b[:max_bytes].hex())
                if u:
                    node["uuid"] = u
                if len(b) > max_bytes:
                    node["truncated"] = True
        out.append(node)
    return out


def b64(b: Optional[bytes]) -> Optional[str]:
    return base64.b64encode(b).decode() if b else None
