"""Which stored values are credentials or key material, and what is shown in their place.

The evidence holds secrets: the My Eyes Only passcode hash and master key, the keys of media, session tokens,
end-to-end keys.  A forensic tool has to say that they exist and where, and must not spread them: a case file, a
report or a screenshot travels further than the evidence does.  One rule decides it for every stage and view, so a
secret cannot be masked in one place and shown in another.

A value is withheld when the column or the table is known to hold a secret, or when the value itself has the shape of
one.  What is put in its place says how much was there (``<60 characters, not shown>``): presence and size are
findings; the value is not.  The My Eyes Only page is the one place that works with a secret, masked by default, with
an explicit reveal that is written to the custody log.
"""
from __future__ import annotations

import re
from typing import Dict, Iterable, Optional

# Column names.  "key" alone is an identifier in most tables (cache key, preference key), so a key column is secret
# only when its name says what kind of key it is.
COLUMN = re.compile(
    r"token|secret|passw|passcode|credential|fidelius|master_?key|hashed_passcode|private_?key|refresh|^auth|^iwek$|"
    r"(^|_)(in|out)_beta$|mystique|encrypted_value|encrypted_?key|encr?yption_?(key|iv)|media_?(key|iv)|"
    r"^(key|iv)_b64$|encrypteduserdata", re.I)
# Tables that hold nothing but credentials: every stored value of a row is withheld.
TABLE = re.compile(r"^snaptoken$|cookies|fidelius|credential|account_keys|memories_meo_confidential|message_encryption_key", re.I)
# Values that are a credential whatever the column is called: a bcrypt hash, a signed web token, a PEM block.
VALUE = re.compile(r"^\s*(\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*|-----BEGIN [A-Z ]+-----)")
IN_BYTES = re.compile(rb"\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}")


def is_secret(table: Optional[str], column: Optional[str]) -> bool:
    """Whether ``column`` of ``table`` holds a credential or key material."""
    return bool(TABLE.search(table or "") or COLUMN.search(column or ""))


def looks_secret(value) -> bool:
    """Whether ``value`` has the shape of a credential, whatever column it is in."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bool(IN_BYTES.search(bytes(value)))
    return isinstance(value, str) and bool(VALUE.match(value))


def placeholder(value) -> str:
    """What is shown instead of a secret: its size, never its content."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes, not shown>"
    return f"<{len(str(value))} characters, not shown>"


def _empty(v) -> bool:
    return v is None or v == "" or v == b"" or (isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0)


def scrub(table: Optional[str], values: Dict) -> Dict:
    """``values`` (column -> stored value) with every credential replaced by a note of its size."""
    whole = bool(TABLE.search(table or ""))
    out = {}
    for k, v in values.items():
        if not _empty(v) and (whole or COLUMN.search(str(k)) or looks_secret(v)) and not _is_placeholder(v):
            out[k] = placeholder(v)
        else:
            out[k] = v
    return out


def _is_placeholder(v) -> bool:
    return isinstance(v, str) and v.startswith("<") and v.endswith(", not shown>")


def holds_secret(table: Optional[str], columns: Iterable[str]) -> bool:
    """Whether a row of ``table`` with these columns holds a credential (its raw bytes are then not shown)."""
    return bool(TABLE.search(table or "")) or any(COLUMN.search(str(c)) for c in columns)


def bytes_hold_secret(data: bytes, known: Iterable[bytes] = ()) -> bool:
    """Whether a window of raw bytes contains a credential: one of the ``known`` values, or the shape of one."""
    if IN_BYTES.search(data):
        return True
    return any(k and k in data for k in known)
