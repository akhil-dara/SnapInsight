"""Account owner identity, device identifiers, and all shared preferences.

Secrets (session/refresh tokens, private keys) are recorded as present but
masked: the case shows the first characters only, so a report can prove the
credential existed without disclosing it.
"""
from __future__ import annotations

import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from collections import Counter
from typing import Dict, List

from ..sqlite_forensics import open_copy

SECRET_RX = re.compile(r"(token|auth|secret|password|passcode|in_beta|iwek|private|session|cookie|refresh|bearer|jwt|key_auth)", re.I)
SECRETY_VALUE = re.compile(r"^(eyJ|MIG|-----BEGIN)")


def mask(key: str, val):
    if val is None:
        return None
    s = str(val)
    if (SECRET_RX.search(key) or SECRETY_VALUE.match(s)) and len(s) > 12:
        return s[:6] + f"…[masked, {len(s)} chars]"
    return val


def read_prefs(path: str) -> List[Dict]:
    out = []
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return out
    for el in root:
        name = el.get("name")
        if el.tag == "set":
            val = [c.text for c in el]
        elif el.tag == "string":
            val = el.text or ""
        else:
            val = el.get("value")
        out.append({"key": name, "type": el.tag, "value": val})
    return out


TS_KEYS = re.compile(r"(TIMESTAMP|_TS|_TIME|timestamp|Time$|_ms$|Ms$)")


def parse(ctx) -> Dict:
    case = ctx.case
    st = Counter()
    case.db.execute("delete from events where category='Account'")
    acct: Dict[str, Dict] = {}

    def put(k, v, src, basis="DATA"):
        if v in (None, "", 0) or k in acct:
            return
        acct[k] = {"key": k, "value": v, "source": src, "basis": basis}

    prefs_rows = []
    for rel in ctx.glob("shared_prefs/"):
        if not rel.endswith(".xml"):
            continue
        for p in read_prefs(ctx.path(rel)):
            v = p["value"]
            human = None
            if isinstance(v, str) and TS_KEYS.search(p["key"] or "") and v.isdigit():
                n = int(v)
                human = n if n > 1e11 else (n * 1000 if n > 1e9 else None)
            prefs_rows.append({"file": rel.split("/")[-1], "key": p["key"], "type": p["type"],
                               "value": mask(p["key"] or "", v if not isinstance(v, list) else json.dumps(v)),
                               "as_time_ms": human, "_source": f"{rel}#{p['key']}"})
        case.db.execute("update evidence_files set parsed_by='account' where relpath=?", (rel,))
    st["prefs"] = len(prefs_rows)
    case.add_artifact("shared_prefs", "Shared preferences (all)", "Settings", prefs_rows,
                      "Every key in every shared_prefs XML file. Values that look like credentials are masked. "
                      "Keys ending in TIMESTAMP are also shown as times (seconds converted to ms where needed).",
                      "shared_prefs/*.xml", "DATA")
    P = {(r["file"], r["key"]): r for r in prefs_rows}
    raw = {}
    for rel in ("shared_prefs/identity_persistent_store.xml", "shared_prefs/user_session_shared_pref.xml",
                "shared_prefs/LoginSignupStore.xml", "shared_prefs/UUID_STORE.xml", "shared_prefs/SharedPrefsOneTapLoginUserStore.xml"):
        if ctx.path(rel):
            raw[rel.split("/")[-1]] = {p["key"]: p["value"] for p in read_prefs(ctx.path(rel))}
    ips = raw.get("identity_persistent_store.xml", {})
    uss = raw.get("user_session_shared_pref.xml", {})
    put("user_id", uss.get("key_user_id"), "shared_prefs/user_session_shared_pref.xml#key_user_id")
    put("username", ips.get("LAST_LOGGED_IN_USERNAME"), "shared_prefs/identity_persistent_store.xml#LAST_LOGGED_IN_USERNAME")
    put("login_username_typed", raw.get("LoginSignupStore.xml", {}).get("LOGIN_USERNAME"), "shared_prefs/LoginSignupStore.xml#LOGIN_USERNAME")
    put("phone", ips.get("LAST_LOGGED_IN_PHONE"), "shared_prefs/identity_persistent_store.xml#LAST_LOGGED_IN_PHONE")
    for k, label in (("INSTALL_ON_DEVICE_TIMESTAMP", "app_installed"), ("FIRST_LOGGED_IN_ON_DEVICE_TIMESTAMP", "first_login_on_device"),
                     ("LONG_CLIENT_ID_DEVICE_TIMESTAMP", "client_id_created")):
        v = str(ips.get(k) or "").strip()
        if not v.isdigit() or len(v) > 16:          # not a time in ms: the value is still listed under shared preferences
            continue
        put(label + "_ms", int(v), f"shared_prefs/identity_persistent_store.xml#{k}")
        case.db.execute("insert into events(ts,kind,category,title,detail,source) values(?,?,?,?,?,?)",
                        (int(v), label, "Account", label.replace("_", " ").capitalize(), k,
                         f"shared_prefs/identity_persistent_store.xml#{k}"))
    put("device_client_id", ips.get("LONG_CLIENT_ID"), "shared_prefs/identity_persistent_store.xml#LONG_CLIENT_ID")
    put("instance_uuid", raw.get("UUID_STORE.xml", {}).get("INSTANCE_UUID"), "shared_prefs/UUID_STORE.xml#INSTANCE_UUID")
    put("advertising_id", uss.get("BLIZZARD_AAO_ADVERTISING_INFO_ID"), "shared_prefs/user_session_shared_pref.xml#BLIZZARD_AAO_ADVERTISING_INFO_ID")
    one = raw.get("SharedPrefsOneTapLoginUserStore.xml", {})
    try:
        users = json.loads(one.get("OneTapLoginUsers") or "[]")
        users = [u for u in users if isinstance(u, dict)] if isinstance(users, list) else []
        for u in users:
            tm = u.get("tokenMetadata") if isinstance(u.get("tokenMetadata"), dict) else {}
            if u.get("userId") == (acct.get("user_id") or {}).get("value"):
                put("bitmoji_avatar_id", tm.get("bitmojiAvatarId"), "SharedPrefsOneTapLoginUserStore.xml#OneTapLoginUsers")
                put("display_name", tm.get("displayName"), "SharedPrefsOneTapLoginUserStore.xml#OneTapLoginUsers")
        put("one_tap_saved_logins", len(users), "SharedPrefsOneTapLoginUserStore.xml#OneTapLoginUsers")
    except (ValueError, TypeError, RecursionError):
        pass
    for k, v in uss.items():
        if SECRET_RX.search(k or ""):
            put("credential_present:" + k, mask(k, v), f"shared_prefs/user_session_shared_pref.xml#{k}")

    # messaging core values
    p = ctx.path("databases/arroyo.db")
    if p:
        try:
            with open_copy(p) as con:
                for k, v in con.execute("select key, value from required_values"):
                    if k == "USERID":
                        put("user_id", v, "databases/arroyo.db:required_values#USERID")
                for k, v in con.execute("select key, value from key_values"):
                    if k == "LAST_LOGIN_TIMESTAMP_KEY" and str(v).isdigit() and len(str(v)) <= 16:
                        put("last_login_ms", int(v), "databases/arroyo.db:key_values#LAST_LOGIN_TIMESTAMP_KEY")
                        case.db.execute("insert into events(ts,kind,category,title,detail,source) values(?,?,?,?,?,?)",
                                        (int(v), "login", "Account", "Last login (messaging core)", "", "databases/arroyo.db:key_values"))
        except sqlite3.Error as e:
            ctx.log(f"account: arroyo.db values not read ({e})")
    owner = (acct.get("user_id") or {}).get("value")
    if owner:
        ctx.owner_id = owner
    # Friend row for the owner (display name, birthday, phone as stored by the app)
    p = ctx.path("databases/main.db")
    if p and owner:
        try:
            with open_copy(p) as con:
                r = con.execute("select rowid as _rid, * from Friend where userId=?", (owner,)).fetchone()
                if r:
                    r = dict(r)
                    put("display_name", r.get("displayName"), f"databases/main.db:Friend:rowid={r['_rid']}")
                    put("username", r.get("username"), f"databases/main.db:Friend:rowid={r['_rid']}")
                    b = r.get("birthday")
                    if isinstance(b, int) and not isinstance(b, bool) and b > 0:
                        put("birthday", f"{b & 0xffffffff:02d} {_month(b >> 32)}", f"databases/main.db:Friend:rowid={r['_rid']} (month<<32|day)")
                    put("bitmoji_avatar_id", r.get("bitmojiAvatarId"), f"databases/main.db:Friend:rowid={r['_rid']}")
        except sqlite3.Error as e:
            ctx.log(f"account: owner's Friend row not read ({e})")
    # core.db SnapUserStore: the owner's own account record as synced from the server.  Its _id column is the
    # property number (the table is UNIQUE(_id, itemKey)); which number means what is established by content:
    # 3 is a YYYY-MM-DD date whose day and month equal the birthday in the owner's Friend row, 4 is an
    # e-mail address, 8 a two-letter country code, 17 a millisecond time.
    p = ctx.path("databases/core.db")
    if p and owner:
        try:
            with open_copy(p) as con:
                for r in con.execute("select rowid as rid, _id, groupKey, intVal, textVal from SnapUserStore where groupKey like ?",
                                     (f"CoreData\t{owner}%",)):
                    src = f"databases/core.db:SnapUserStore:rowid={r[0]}"
                    n, iv, tv = r[1], r[3], r[4]
                    if n == 3 and isinstance(tv, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", tv):
                        put("date_of_birth", tv, src)
                    elif n == 4 and isinstance(tv, str) and "@" in tv:
                        put("email", tv, src)
                    elif n == 8 and isinstance(tv, str) and re.fullmatch(r"[A-Z]{2}", tv):
                        put("country_code", tv, src)
                    elif n == 7 and isinstance(tv, str) and tv.startswith("+"):
                        put("phone", tv, src)
                    elif n == 17 and isinstance(iv, int) and 946684800000 < iv < 4102444800000:
                        put("account_record_time_ms", iv, src, "INFER")
        except sqlite3.Error:
            pass
    rows = list(acct.values())
    case.add_artifact("account_summary", "Account owner summary", "Account", rows,
                      "Who the device belonged to, assembled from several independent sources (each row names its source).",
                      "shared_prefs, arroyo.db, main.db", "DATA")
    st["account_fields"] = len(rows)
    case.commit()
    ctx.log(f"account: {dict(st)}")
    return dict(st)


def _month(m):
    return ["?", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][m] if 0 <= m <= 12 else f"m{m}"
