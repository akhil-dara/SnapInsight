#!/usr/bin/env python3
"""
identity_friends_extract.py - Snapchat Android (14.36.1.0 / vc 334322) account-owner identity
and social-graph extractors.

Every extractor takes `root` (path to a com.snapchat.android data folder, or a scratch tree laid out
identically) and returns list[dict]. Every dict carries `_source` ('relpath:table:rowid' or
'relpath:key' / 'relpath:offset') for provenance.

SQLite databases are NEVER opened in place: the db file and its -wal / -shm / -journal side-cars are
copied to a private temp dir first (see _open_db), so the evidence is never touched.

Secrets (auth / refresh tokens, private keys, FCM tokens, wrapped keys) are masked to the first
6 characters + '...' (see mask()).

Enum sources (decompiled APK, jadx; names are r8-obfuscated):
  Friend.friendLinkType  -> defpackage/cqw.java   (verified with jadx fallback/bytecode mode)
  Friend.syncSource      -> defpackage/f4x.java   (FriendSyncSource; NOTE: jadx default output shows
                            WRONG values for this enum - the bytecode (fallback mode) gives the real
                            DB values used below)
  SuggestedFriendPlacement.suggestionPlacement -> defpackage/d3x.java
  SnapchatUserProperties.item_type -> defpackage/w891.java (value type)
  LocalConversationInteraction.interactionType -> defpackage/bz70.java
  Friend.birthday decode -> defpackage/h49.java case 3: CalendarDate((int)(v>>32), (int)v),
                            defpackage/cda.java (month is 1-based: compares Calendar.MONTH+1)
"""
import atexit
import base64
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET

# --------------------------------------------------------------------------------------------
# constants / enums
# --------------------------------------------------------------------------------------------
FRIEND_LINK_TYPE = {  # defpackage/cqw.java  (value == ordinal, verified in bytecode)
    0: 'MUTUAL', 1: 'OUTGOING', 2: 'BLOCKED', 3: 'DELETED', 4: 'FOLLOWING',
    5: 'SUGGESTED', 6: 'INCOMING', 7: 'INCOMING_FOLLOWER',
}
FRIEND_STATUS = {  # analyst-facing interpretation of friendLinkType
    0: 'mutual',
    1: 'i_added_pending',          # owner added them, they have not added back
    2: 'blocked',
    3: 'deleted',                  # friendship removed (most likely by owner) - see report
    4: 'following',
    5: 'suggested',
    6: 'added_me_pending',         # they added owner, owner has not added back
    7: 'incoming_follower',
    None: 'cached_only',           # user profile cached (group member, story, search ...), no link
}
FRIEND_SYNC_SOURCE = {  # defpackage/f4x.java (bytecode: f4x(ordinal, dbValue, priority, name))
    0: 'LEGACY_FRIEND', 1: 'PUBLIC', 2: 'ENSURE_FRIENDS', 3: 'FRIEND_SYNC', 4: 'FEED_SYNC',
    5: 'SUGGESTED_FRIEND', 6: 'DELETED', 7: 'USERNAME_CONFLICT', 8: 'FACEBOOK_FRIEND',
}
SUGGESTION_PLACEMENT = {  # defpackage/d3x.java
    0: 'STORIES_PAGE', 1: 'SENDTO_PAGE', 2: 'ADD_FRIENDS_FOOTER', 3: 'FEED_PAGE', 4: 'SEARCH_PAGE',
    5: 'SEARCH_RESULT_SECTION', 7: 'STORIES_VIEW_ALL', 8: 'REG_FIND_FRIENDS_SNAPCHATTERS',
    9: 'FEED_PAGE_HORIZONTAL', 10: 'ADD_FRIENDS_BUTTON', 11: 'SUGGESTION_WITH_ACTIVE_STORY',
    12: 'RECIPROCATION_TAKEOVER_FEED', 13: 'SUGGESTION_IN_LOCKED_LENS', 15: 'RECENTLY_FRIEND_ACTION_PAGE',
    16: 'RECIPROCATION_TAKEOVER_CAMERA', 17: 'STORIES_INLINE', 18: 'UNIFIED_PUBLIC_PROFILE',
    19: 'REGISTRATION',
}
USER_PROP_VALUE_TYPE = {0: 'INT', 1: 'LONG', 2: 'FLOAT', 3: 'DOUBLE', 4: 'STRING', 5: 'BOOLEAN', 6: 'ITEM'}  # w891
LOCAL_CONV_INTERACTION = {  # defpackage/bz70.java
    0: 'SHOW_CHAT_DELETION_EXPLAINER_ONE_ON_ONE', 1: 'PIN_CONVERSATION', 2: 'SHOW_CHAT_DELETION_EXPLAINER_GROUP',
}
# core.db SnapUserStore group 'CoreData' property numbers -> meaning.  DATA-ONLY: inferred from the
# values (the property-number enum was not recoverable from the obfuscated APK).
COREDATA_FIELD_GUESS = {
    '1': 'username', '2': 'display_name', '3': 'birthday (YYYY-MM-DD)', '4': 'email',
    '7': 'phone (E.164)', '8': 'country_code', '12': 'bitmoji_avatar_id', '13': 'bitmoji_selfie_id',
    '17': 'timestamp_ms (matches account creation)', '18': 'country_code (2)', '20': 'username (2)',
}
SPECIAL_ACCOUNTS = {'teamsnapchat': 'Team Snapchat (official)', 'snapchatai': 'My AI (chatbot)'}

SECRET_KEY_RE = re.compile(r'token|auth|secret|password|refresh|beta|iwek|blockstore|records|caid|cache'
                           r'|pixel|encrypted|said', re.I)

# --------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------
_TMP = None
_COPIES = {}


def _tmpdir():
    global _TMP
    if _TMP is None:
        _TMP = tempfile.mkdtemp(prefix='snap_idf_')
        atexit.register(lambda: shutil.rmtree(_TMP, ignore_errors=True))
    return _TMP


def _open_db(root, rel):
    """Copy db + -wal/-shm/-journal to a temp dir and open the COPY. Returns None if missing."""
    src = os.path.join(root, *rel.split('/'))
    if not os.path.isfile(src):
        return None
    key = (os.path.abspath(root), rel)
    if key not in _COPIES:
        d = os.path.join(_tmpdir(), str(len(_COPIES)))
        os.makedirs(d, exist_ok=True)
        dst = os.path.join(d, os.path.basename(src))
        shutil.copy2(src, dst)
        for sfx in ('-wal', '-shm', '-journal'):
            if os.path.isfile(src + sfx):
                shutil.copy2(src + sfx, dst + sfx)
        _COPIES[key] = dst
    con = sqlite3.connect(_COPIES[key])
    con.row_factory = sqlite3.Row
    con.text_factory = lambda b: b.decode('utf-8', 'replace')
    return con


def _table_exists(con, name):
    return con.execute("select 1 from sqlite_master where type in ('table','view') and name=?",
                       (name,)).fetchone() is not None


def mask(v, keep=6):
    if v is None:
        return None
    s = v if isinstance(v, str) else (v.hex() if isinstance(v, (bytes, bytearray)) else str(v))
    if len(s) <= keep:
        return s
    return s[:keep] + '...'


def iso_ms(v):
    try:
        if v is None or int(v) <= 0:
            return None
        return _dt.datetime.fromtimestamp(int(v) / 1000, _dt.timezone.utc).isoformat(timespec='milliseconds')
    except (ValueError, OverflowError, OSError):
        return None


def iso_s(v):
    try:
        if v is None or int(v) <= 0:
            return None
        return _dt.datetime.fromtimestamp(int(v), _dt.timezone.utc).isoformat(timespec='seconds')
    except (ValueError, OverflowError, OSError):
        return None


def decode_birthday(v):
    """Friend.birthday: (month << 32) | day, month 1-based (h49.java / cda.java)."""
    if v is None or v == 0:
        return None, None, None
    m, d = int(v) >> 32, int(v) & 0xFFFFFFFF
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return m, d, None
    return m, d, '%02d-%02d' % (m, d)


# minimal schema-less protobuf decoder (from scratch/pb.py)
def _varint(b, i):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7f) << s
        s += 7
        if c < 0x80:
            return r, i
        if s > 70:  # a varint is at most 10 bytes; refuse longer runs (also keeps decoding linear)
            raise ValueError('varint too long')


def pb_decode(b, depth=0, maxdepth=8):
    out = []
    i = 0
    try:
        while i < len(b):
            key, i = _varint(b, i)
            f, wt = key >> 3, key & 7
            if f == 0:
                return None
            if wt == 0:
                v, i = _varint(b, i)
                out.append((f, 'v', v))
            elif wt == 1:
                out.append((f, '64', int.from_bytes(b[i:i + 8], 'little')))
                i += 8
            elif wt == 5:
                out.append((f, '32', int.from_bytes(b[i:i + 4], 'little')))
                i += 4
            elif wt == 2:
                ln, i = _varint(b, i)
                d = b[i:i + ln]
                i += ln
                if i > len(b):
                    return None
                sub = pb_decode(d, depth + 1) if depth < maxdepth and ln > 0 else None
                if sub:
                    out.append((f, 'm', sub, d))
                else:
                    out.append((f, 'b', d))
            else:
                return None
        return out
    except Exception:
        return None


def _pb_first(msg, *path):
    """Return raw bytes/int at a field path (first occurrence)."""
    cur = msg
    for n, f in enumerate(path):
        hit = None
        for e in cur or []:
            if e[0] == f:
                hit = e
                break
        if hit is None:
            return None
        if n == len(path) - 1:
            return hit[3] if hit[1] == 'm' else hit[2]
        if hit[1] != 'm':
            return None
        cur = hit[2]
    return None


def _uuids_from_blob(b):
    if not b or len(b) % 16:
        return []
    return [str(uuid.UUID(bytes=bytes(b[i:i + 16]))) for i in range(0, len(b), 16)]


def _read_prefs(root, name):
    p = os.path.join(root, 'shared_prefs', name)
    if not os.path.isfile(p):
        return None
    try:
        tree = ET.parse(p)
    except ET.ParseError:
        return None
    out = []
    for el in tree.getroot():
        k = el.get('name')
        if el.tag == 'string':
            v = el.text or ''
        elif el.tag == 'set':
            v = [c.text for c in el]
        else:
            v = el.get('value')
            if el.tag in ('long', 'int'):
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    pass
            elif el.tag == 'boolean':
                v = (v == 'true')
        out.append((k, el.tag, v))
    return out


def get_owner_id(root):
    for k, _t, v in _read_prefs(root, 'user_session_shared_pref.xml') or []:
        if k == 'key_user_id' and v:
            return v
    con = _open_db(root, 'databases/arroyo.db')
    if con is not None and _table_exists(con, 'required_values'):
        r = con.execute("select value from required_values where key='USERID'").fetchone()
        if r:
            return r[0]
    return None


# --------------------------------------------------------------------------------------------
# 1. account owner identity
# --------------------------------------------------------------------------------------------
def extract_core_snap_user_store(root):
    """core.db SnapUserStore: duplex-synced CoreData / UserScore property values of the owner."""
    rel = 'databases/core.db'
    con = _open_db(root, rel)
    out = []
    if con is None or not _table_exists(con, 'SnapUserStore'):
        return out
    for r in con.execute('select rowid as rid, * from SnapUserStore order by _id'):
        k = pb_decode(r['itemKey']) or []
        group = _pb_first(k, 1, 1)
        uid = _pb_first(k, 1, 2)
        prop = _pb_first(k, 3, 2)
        val = None
        vtype = None
        for c in ('intVal', 'realVal', 'booleanVal', 'textVal'):
            if r[c] is not None:
                val, vtype = r[c], c
                break
        blob_map = None
        if r['blobVal'] is not None:
            vtype = 'blobVal'
            m = pb_decode(r['blobVal']) or []
            blob_map = {}
            for e in m:  # repeated field 2 = {1: "<prop no>", 2: {typed value}}
                if e[0] != 2 or e[1] != 'm':
                    continue
                pk = _pb_first(e[2], 1)
                pv = _pb_first(e[2], 2)
                pk = pk.decode('utf-8', 'replace') if isinstance(pk, (bytes, bytearray)) else pk
                vv = pb_decode(pv) if isinstance(pv, (bytes, bytearray)) else None
                simple = None
                if vv:
                    for f in vv:
                        if f[1] in ('v', '32', '64'):
                            simple = f[2]
                        elif f[1] in ('b', 'm'):
                            raw = f[3] if f[1] == 'm' else f[2]
                            try:
                                simple = raw.decode('utf-8')
                            except UnicodeDecodeError:
                                simple = raw.hex()
                        break
                blob_map[pk] = simple
            val = json.dumps(blob_map, ensure_ascii=False)
        out.append({
            '_source': '%s:SnapUserStore:%s' % (rel, r['rid']),
            'property_no': str(r['_id']),
            'group': group.decode() if isinstance(group, bytes) else group,
            'owner_user_id': uid.decode() if isinstance(uid, bytes) else uid,
            'store': prop.decode() if isinstance(prop, bytes) else prop,
            'value_column': vtype,
            'value': val,
            'meaning_guess': COREDATA_FIELD_GUESS.get(str(r['_id'])) if group == b'CoreData' else
            ('user_score_counter' if group == b'UserScore' else None),
        })
    return out


def extract_core_user_properties(root):
    """core.db SnapchatUserProperties: numeric TypedItemKey id -> typed value (names obfuscated)."""
    rel = 'databases/core.db'
    con = _open_db(root, rel)
    out = []
    if con is None or not _table_exists(con, 'SnapchatUserProperties'):
        return out
    for r in con.execute('select rowid as rid, * from SnapchatUserProperties order by _id'):
        it = r['item_type']
        v = {1: r['intVal'], 0: r['intVal'], 2: r['realVal'], 3: r['realVal'], 4: r['textVal'],
             5: r['booleanVal']}.get(it, r['blobVal'])
        out.append({
            '_source': '%s:SnapchatUserProperties:%s' % (rel, r['rid']),
            'item_key_id': r['_id'], 'value_type': USER_PROP_VALUE_TYPE.get(it, it), 'value': v,
            'value_as_time_if_ms': iso_ms(v) if isinstance(v, int) and 1_300_000_000_000 < v < 2_000_000_000_000 else None,
            'row_version': r['row_version'], 'pw_status': r['pw_status'],
            'last_updated_time': r['last_updated_time'], 'last_updated_iso': iso_ms(r['last_updated_time']),
        })
    return out


_IDENTITY_PREF_RE = re.compile(r'^(IDENTITY~|LEGAL_AGREEMENT~|SNAPADS~(SAID|USER_AD_ID)|SPECTACLES~SPECTACLES_USER_ID'
                               r'|CORE~SAMPLING_UUID|SHAZAM~DEVICE_ID|WEBVIEW~USER_AGENT|UNLOCKABLES~LAST_KNOWN_COUNTRY'
                               r'|APP_STATE~PACKAGE_INSTALLER|NOTIFICATIONS~|GLOBAL~ACTIVE_USER_TIME|STORIES~MY_STORY_PRIVACY'
                               r'|SNAP_PRO~)')


def extract_core_identity_preferences(root):
    """core.db Preferences rows relevant to identity/session/device (tokens masked)."""
    rel = 'databases/core.db'
    con = _open_db(root, rel)
    out = []
    if con is None or not _table_exists(con, 'Preferences'):
        return out
    for r in con.execute('select rowid as rid, * from Preferences order by _id'):
        key = r['key']
        if not _IDENTITY_PREF_RE.search(key):
            continue
        v = next((r[c] for c in ('stringValue', 'longValue', 'intValue', 'booleanValue', 'doubleValue', 'floatValue')
                  if r[c] is not None), None)
        if isinstance(v, str) and re.search(r'TOKEN|AUTH|SECRET', key, re.I):
            v = mask(v)
        out.append({'_source': '%s:Preferences:%s' % (rel, r['rid']), 'key': key, 'type': r['type'], 'value': v,
                    'value_as_time_if_ms': iso_ms(v) if isinstance(v, int) and 1_300_000_000_000 < v < 2_000_000_000_000 else None})
    return out


_ID_PREF_FILES = ['user_session_shared_pref.xml', 'identity_persistent_store.xml', 'SharedPrefsOneTapLoginUserStore.xml',
                  'LoginSignupStore.xml', 'UUID_STORE.xml', 'user_session.xml.xml', 'user_scoped_identity_keys.xml',
                  'user_device_identity_keys.xml', 'fidelius_blockstore_user_records.xml',
                  'fidelius_encrypted_backup_records.xml', 'caid_user_records.xml', 'com.google.android.gms.appid.xml',
                  'com.google.android.gms.measurement.prefs.xml', 'com.google.firebase.messaging.xml',
                  'com.snapchat.android_preferences.xml']


def extract_shared_prefs_identity(root):
    """Identity / session / device keys from shared_prefs XML (secrets masked)."""
    out = []
    for fn in _ID_PREF_FILES:
        prefs = _read_prefs(root, fn)
        if prefs is None:
            continue
        for k, t, v in prefs:
            rec = {'_source': 'shared_prefs/%s:%s' % (fn, k), 'file': fn, 'key': k, 'xml_type': t}
            if fn == 'SharedPrefsOneTapLoginUserStore.xml' and k in ('OneTapLoginUsers', 'ActiveUserSession'):
                try:
                    j = json.loads(v)
                except ValueError:
                    j = None
                users = j if isinstance(j, list) else [j] if isinstance(j, dict) else []
                for i, u in enumerate(users):
                    meta = u.get('tokenMetadata') or {}
                    out.append(dict(rec, _source=rec['_source'] + '[%d]' % i, value=None, parsed={
                        'user_id': u.get('userId') or u.get('user_id'),
                        'username': meta.get('username'), 'display_name': u.get('displayName'),
                        'bitmoji_avatar_id': meta.get('bitmojiAvatarId'), 'bitmoji_selfie_id': meta.get('bitmojiSelfieId'),
                        'optin_source': u.get('optinSource'), 'tenure_seconds': u.get('tenureSeconds'),
                        'tfa_enabled': u.get('tfaEnabled'), 'password_required': u.get('passwordRequired'),
                        'token_v3': mask(u.get('tokenV3') or u.get('token')),
                        'token_v3_expiry': iso_ms(u.get('tokenV3Expiry') or u.get('token_expiry_millis')),
                        'cloud1_tl_token': mask(u.get('cloud1TlToken')),
                        'cloud1_tl_token_expiry': iso_ms(u.get('cloud1TlTokenExpiry')),
                    }))
                continue
            if fn == 'com.google.android.gms.appid.xml' and isinstance(v, str) and v.startswith('{'):
                try:
                    j = json.loads(v)
                    rec['parsed'] = {'fcm_token': mask(j.get('token')), 'appVersion': j.get('appVersion'),
                                     'timestamp': iso_ms(j.get('timestamp'))}
                    v = None
                except ValueError:
                    pass
            if isinstance(v, str) and SECRET_KEY_RE.search(k) and k not in ('LAST_LOGGED_IN_USERNAME', 'key_user_id', 'user_id'):
                v = mask(v)
            rec['value'] = v
            if isinstance(v, int) and not isinstance(v, bool):
                rec['value_as_time'] = iso_ms(v) if v > 1_300_000_000_000 else iso_s(v) if v > 1_300_000_000 else None
            out.append(rec)
    return out


def extract_device_files(root):
    """files/PersistedInstallation*.json (Firebase installation), files/Snapchat/device_token_3."""
    out = []
    fdir = os.path.join(root, 'files')
    if os.path.isdir(fdir):
        for fn in sorted(os.listdir(fdir)):
            if fn.startswith('PersistedInstallation') and fn.endswith('.json'):
                try:
                    j = json.load(open(os.path.join(fdir, fn), encoding='utf-8'))
                except (OSError, ValueError, RecursionError):
                    continue
                if not isinstance(j, dict):
                    continue
                out.append({'_source': 'files/%s:0' % fn, 'artifact': 'firebase_installation', 'fid': j.get('Fid'),
                            'status': j.get('Status'), 'auth_token': mask(j.get('AuthToken')),
                            'refresh_token': mask(j.get('RefreshToken')),
                            'token_created': iso_s(j.get('TokenCreationEpochInSecs')),
                            'expires_in_secs': j.get('ExpiresInSecs')})
    p = os.path.join(root, 'files', 'Snapchat', 'device_token_3')
    if os.path.isfile(p):
        try:
            j = json.loads(open(p, 'rb').read())
            if not isinstance(j, dict):
                raise ValueError('not an object')
            out.append({'_source': 'files/Snapchat/device_token_3:0', 'artifact': 'snapchat_device_token',
                        'mId': mask(j.get('mId'), 8), 'mValue': mask(j.get('mValue')),
                        'note': 'device token present (values masked)'})
        except (ValueError, RecursionError):
            pass
    return out


def extract_main_tokens_and_notif(root):
    """main.db SnapToken (masked) and NotificationData (owner notification prefs)."""
    rel = 'databases/main.db'
    con = _open_db(root, rel)
    out = []
    if con is None:
        return out
    if _table_exists(con, 'SnapToken'):
        for r in con.execute('select rowid as rid, * from SnapToken'):
            out.append({'_source': '%s:SnapToken:%s' % (rel, r['rid']), 'artifact': 'SnapToken', 'user_id': r['userId'],
                        'access_tokens': mask(r['accessTokens']) if r['accessTokens'] else '',
                        'refresh_token': mask(r['refreshToken']),
                        'access_tokens_pb_len': len(r['accessTokensPb']) if r['accessTokensPb'] else 0})
    if _table_exists(con, 'NotificationData'):
        for r in con.execute('select rowid as rid, * from NotificationData'):
            d = dict(r)
            d.pop('rid')
            out.append(dict({'_source': '%s:NotificationData:%s' % (rel, r['rid']), 'artifact': 'NotificationData'}, **d))
    return out


def extract_arroyo_session_values(root):
    """arroyo.db key_values / required_values (LAST_LOGIN_TIMESTAMP_KEY, USERID ...)."""
    rel = 'databases/arroyo.db'
    con = _open_db(root, rel)
    out = []
    if con is None:
        return out
    con.text_factory = bytes
    for t in ('key_values', 'required_values'):
        if not _table_exists(con, t):
            continue
        for r in con.execute('select rowid as rid, key, value from %s' % t):
            k = r['key'].decode('utf-8', 'replace')
            v = r['value']
            try:
                vs = v.decode('utf-8')
                if not vs.isprintable():
                    raise UnicodeDecodeError('x', b'', 0, 1, 'np')
            except UnicodeDecodeError:
                vs = 'hex:' + v.hex()
            out.append({'_source': '%s:%s:%s' % (rel, t, r['rid']), 'key': k, 'value': vs,
                        'value_as_time': iso_ms(vs) if vs.isdigit() and len(vs) == 13 else None})
    con.text_factory = lambda b: b.decode('utf-8', 'replace')
    return out


def extract_owner_profile(root):
    """One consolidated owner record built from the sources above (each value with its source)."""
    owner = get_owner_id(root)
    prof = {'_source': 'derived', 'user_id': owner, 'fields': {}}

    def put(name, val, src):
        if val in (None, ''):
            return
        prof['fields'].setdefault(name, []).append({'value': val, 'source': src})

    for r in extract_core_snap_user_store(root):
        if r['group'] == 'CoreData' and r['value_column'] != 'blobVal' and r['meaning_guess']:
            put(r['meaning_guess'], r['value'], r['_source'])
        if r['group'] == 'CoreData' and r['property_no'] == '17':
            put('account_created_guess', iso_ms(r['value']), r['_source'])
    for k, _t, v in _read_prefs(root, 'identity_persistent_store.xml') or []:
        if k in ('LAST_LOGGED_IN_USERNAME', 'LAST_LOGGED_IN_PHONE', 'LONG_CLIENT_ID'):
            put(k.lower(), v, 'shared_prefs/identity_persistent_store.xml:' + k)
        if k in ('INSTALL_ON_DEVICE_TIMESTAMP', 'FIRST_LOGGED_IN_ON_DEVICE_TIMESTAMP', 'LONG_CLIENT_ID_DEVICE_TIMESTAMP'):
            put(k.lower(), iso_ms(v), 'shared_prefs/identity_persistent_store.xml:' + k)
    for k, _t, v in _read_prefs(root, 'LoginSignupStore.xml') or []:
        put(k.lower(), v, 'shared_prefs/LoginSignupStore.xml:' + k)
    for k, _t, v in _read_prefs(root, 'UUID_STORE.xml') or []:
        put('instance_uuid', v, 'shared_prefs/UUID_STORE.xml:' + k)
    for k, _t, v in _read_prefs(root, 'user_session_shared_pref.xml') or []:
        if k == 'BLIZZARD_AAO_ADVERTISING_INFO_ID':
            put('google_advertising_id', v, 'shared_prefs/user_session_shared_pref.xml:' + k)
    for r in extract_core_identity_preferences(root):
        if r['key'] in ('IDENTITY~LOGIN_TIMESTAMP_MILLISECONDS',):
            put('login_timestamp', iso_ms(r['value']), r['_source'])
        if r['key'] == 'IDENTITY~USER_ACTIVITY_INFO_LAST_ACTIVE_TIMESTAMP':
            put('last_active_timestamp', iso_ms(r['value']), r['_source'])
        if r['key'] == 'WEBVIEW~USER_AGENT':
            put('webview_user_agent', r['value'], r['_source'])
        if r['key'] == 'UNLOCKABLES~LAST_KNOWN_COUNTRY_CODE':
            put('last_known_country_code', r['value'], r['_source'])
        if r['key'] == 'IDENTITY~USER_QR_PATH_FROM_SNAPTAG':
            put('snapcode_qr_path', r['value'], r['_source'])
    for r in extract_arroyo_session_values(root):
        if r['key'] == 'LAST_LOGIN_TIMESTAMP_KEY':
            put('arroyo_last_login_timestamp', r['value_as_time'], r['_source'])
    for r in extract_shared_prefs_identity(root):
        p = r.get('parsed')
        if r['file'] == 'SharedPrefsOneTapLoginUserStore.xml' and p and p.get('tenure_seconds'):
            put('one_tap_tenure_seconds', p['tenure_seconds'], r['_source'])
            put('two_factor_enabled', p['tfa_enabled'], r['_source'])
    rel = 'databases/main.db'
    con = _open_db(root, rel)
    if con is not None and owner:
        r = con.execute('select rowid as rid,* from Friend where userId=?', (owner,)).fetchone()
        if r:
            s = '%s:Friend:%s' % (rel, r['rid'])
            put('display_name', r['displayName'], s)
            put('username', r['username'], s)
            put('birthday_month_day', decode_birthday(r['birthday'])[2], s)
            put('bitmoji_avatar_id', r['bitmojiAvatarId'], s)
            put('self_link_creation_ts', iso_ms(r['linkCreationTs']), s)
    return [prof]


# --------------------------------------------------------------------------------------------
# 2. social graph
# --------------------------------------------------------------------------------------------
def _rows(con, rel, table, sql=None):
    if con is None or not _table_exists(con, table):
        return []
    return list(con.execute(sql or 'select rowid as rid, * from %s' % table))


def extract_combined_usernames(root):
    """main.db CombinedUsername: originalUsername (immutable key used by Friend.username) vs
    mutableUsername (current username; COALESCE(mutable, original) = usernameForSorting in view
    FriendWithUsername). encodedUsername = 'original|mutable'."""
    rel = 'databases/main.db'
    con = _open_db(root, rel)
    out = []
    for r in _rows(con, rel, 'CombinedUsername'):
        out.append({'_source': '%s:CombinedUsername:%s' % (rel, r['rid']), 'row_id': r['_id'],
                    'original_username': r['originalUsername'], 'current_username': r['mutableUsername'],
                    'encoded_username': r['encodedUsername'],
                    'username_changed': bool(r['mutableUsername']) and r['mutableUsername'] != r['originalUsername']})
    return out


def extract_friend_who_added_me(root):
    rel = 'databases/main.db'
    con = _open_db(root, rel)
    out = []
    for r in _rows(con, rel, 'FriendWhoAddedMe', 'select w.rowid as rid, w.*, f.username, f.friendLinkType '
                   'from FriendWhoAddedMe w left join Friend f on f._id=w.friendRowId'):
        out.append({'_source': '%s:FriendWhoAddedMe:%s' % (rel, r['rid']), 'user_id': r['userId'],
                    'friend_row_id': r['friendRowId'], 'username': r['username'], 'add_source': r['addSource'],
                    'added_back': bool(r['added']), 'ignored': bool(r['ignored']), 'has_viewed': bool(r['hasViewed']),
                    'impression_count': r['impressionCount'],
                    'current_link_type': FRIEND_LINK_TYPE.get(r['friendLinkType'], r['friendLinkType'])})
    return out


def extract_suggested_friends(root):
    rel = 'databases/main.db'
    con = _open_db(root, rel)
    out = []
    place = {}
    for r in _rows(con, rel, 'SuggestedFriendPlacement'):
        place.setdefault(r['friendRowId'], []).append(
            (SUGGESTION_PLACEMENT.get(r['suggestionPlacement'], r['suggestionPlacement']), r['rank']))
    for r in _rows(con, rel, 'SuggestedFriend', 'select s.rowid as rid, s.*, f.username, f.displayName '
                   'from SuggestedFriend s left join Friend f on f._id=s.friendRowId'):
        out.append({'_source': '%s:SuggestedFriend:%s' % (rel, r['rid']), 'user_id': r['userId'],
                    'friend_row_id': r['friendRowId'], 'username': r['username'], 'display_name': r['displayName'],
                    'suggestion_reason': r['suggestionReason'], 'suggestion_token': mask(r['suggestionToken'], 12),
                    'added': bool(r['added']), 'hidden': bool(r['hidden']), 'seen': bool(r['seen']),
                    'hidden_timestamp': r['hiddenTimestamp'], 'impression_count': r['impressionCount'],
                    'placements': place.get(r['friendRowId'], [])})
    for r in _rows(con, rel, 'TopSuggestedFriendV2'):
        out.append({'_source': '%s:TopSuggestedFriendV2:%s' % (rel, r['rid']), 'user_id': r['userId'],
                    'friend_row_id': r['friendId'], 'suggestion_reason': r['suggestionReason'],
                    'placements': [(SUGGESTION_PLACEMENT.get(r['suggestionPlacement'], r['suggestionPlacement']), None)],
                    'seen': bool(r['seen']), 'hidden': bool(r['hidden']), 'in_my_contacts': bool(r['isIMC']),
                    'suggestion_arrival': iso_ms(r['suggestionArrivalTimestamp']),
                    'impression_count': r['impressionCount']})
    return out


def extract_feed_streaks(root, owner=None):
    """arroyo.db feed_entry: authoritative current streak per 1:1 conversation."""
    owner = owner or get_owner_id(root)
    rel = 'databases/arroyo.db'
    con = _open_db(root, rel)
    out = []
    for r in _rows(con, rel, 'feed_entry'):
        parts = _uuids_from_blob(r['participants'])
        others = [u for u in parts if u != owner]
        out.append({'_source': '%s:feed_entry:%s' % (rel, r['rid']), 'conversation_id': r['client_conversation_id'],
                    'conversation_type': r['conversation_type'], 'conversation_title': r['conversation_title'],
                    'participants': parts, 'other_user_id': others[0] if len(others) == 1 and len(parts) == 2 else None,
                    'streak_count': r['streak_count'], 'streak_expiration': iso_ms(r['streak_expiration_timestamp_ms']),
                    'streak_expiration_ms': r['streak_expiration_timestamp_ms'],
                    'latest_expired_streak_count': r['latest_expired_streak_count'],
                    'latest_expired_streak_expiration': iso_ms(r['latest_expired_streak_expiration_timestamp_ms']),
                    'is_streak_frozen': r['is_streak_frozen'], 'is_friendlink_pending': r['is_friendlink_pending'],
                    'last_updated': iso_ms(r['last_updated_timestamp'])})
    return out


def _one_to_one_conversations(root, owner):
    """arroyo.db conversation.conversation_metadata field 3 (repeated) .1.1 = participant UUID bytes."""
    rel = 'databases/arroyo.db'
    con = _open_db(root, rel)
    res = {}
    if con is None or not _table_exists(con, 'conversation'):
        return res
    msgs = {}
    if _table_exists(con, 'conversation_message'):
        for cid, n, mn, mx in con.execute('select client_conversation_id, count(*), min(creation_timestamp), '
                                          'max(creation_timestamp) from conversation_message group by 1'):
            msgs[cid] = (n, mn, mx)
    for r in con.execute('select rowid as rid, client_conversation_id, conversation_metadata from conversation'):
        m = pb_decode(r['conversation_metadata']) or []
        ps = []
        for e in m:
            if e[0] == 3 and e[1] == 'm':
                b = _pb_first(e[2], 1, 1)
                if isinstance(b, (bytes, bytearray)) and len(b) == 16:
                    ps.append(str(uuid.UUID(bytes=bytes(b))))
        others = [u for u in ps if u != owner]
        if len(ps) == 2 and len(others) == 1:
            n = msgs.get(r['client_conversation_id'], (0, None, None))
            res.setdefault(others[0], []).append({'conversation_id': r['client_conversation_id'],
                                                  'source': '%s:conversation:%s' % (rel, r['rid']),
                                                  'message_count': n[0], 'first_msg': iso_ms(n[1]),
                                                  'last_msg': iso_ms(n[2])})
    return res


def extract_fidelius(root):
    """E2E (Fidelius) identity/device key material: presence only, key bytes fingerprinted/masked."""
    out = []
    rel = 'databases/21df1dee-6606-e8a7-bfc2-f3b089b39de5_fidelius.db'
    # the fidelius db name is '<hash>_fidelius.db'; find it generically
    ddir = os.path.join(root, 'databases')
    cands = [f for f in os.listdir(ddir) if f.endswith('_fidelius.db')] if os.path.isdir(ddir) else []
    for fn in cands + ['fidelius_database.db']:
        rel = 'databases/' + fn
        con = _open_db(root, rel)
        if con is None:
            continue
        for r in _rows(con, rel, 'fidelius_friend_device_info'):
            try:
                tob = base64.b64decode(r['their_out_beta']) if r['their_out_beta'] else b''
            except (ValueError, TypeError):
                continue  # malformed base64 in this row: skip the row, keep the rest
            out.append({'_source': '%s:fidelius_friend_device_info:%s' % (rel, r['rid']),
                        'artifact': 'friend_device_key', 'user_id_encrypted': r['user_id'],
                        'their_out_beta_len': len(tob), 'their_out_beta_sha256': hashlib.sha256(tob).hexdigest()[:16],
                        'mystique_len': len(r['mystique']) if r['mystique'] else 0, 'version': r['version']})
        for r in _rows(con, rel, 'fidelius_user_identity'):
            out.append({'_source': '%s:fidelius_user_identity:%s' % (rel, r['rid']), 'artifact': 'owner_identity_key',
                        'hashed_beta': mask(r['hashed_beta'], 10),
                        'out_beta_len': len(r['out_beta'] or b''), 'in_beta_len': len(r['in_beta'] or b''),
                        'note': 'out_beta/in_beta are keystore-wrapped (encrypted) public/private identity keys',
                        'version': r['version']})
        for r in _rows(con, rel, 'fidelius_user_device_table'):
            out.append({'_source': '%s:fidelius_user_device_table:%s' % (rel, r['rid']), 'artifact': 'user_device',
                        'hashed_out_beta': mask(r['hashed_out_beta'], 10), 'database_name': r['database_name']})
    # Friend.fideliusKeys: FlatBuffer holding <version:int32><len:int32><DER SubjectPublicKeyInfo P-256>
    rel = 'databases/main.db'
    con = _open_db(root, rel)
    for r in _rows(con, rel, 'Friend', 'select rowid as rid, userId, username, fideliusKeys from Friend '
                   'where fideliusKeys is not null'):
        if not isinstance(r['fideliusKeys'], (bytes, bytearray, memoryview)):
            continue
        k = bytes(r['fideliusKeys'])
        i = k.find(b'\x30\x59\x30\x13')
        ver = int.from_bytes(k[i - 8:i - 4], 'little') if i >= 8 else None
        pk = k[i:i + 91] if i >= 0 else b''
        out.append({'_source': '%s:Friend:%s' % (rel, r['rid']), 'artifact': 'friend_identity_public_key',
                    'user_id': r['userId'], 'username': r['username'], 'key_version': ver,
                    'public_key_sha256': hashlib.sha256(pk).hexdigest() if pk else None})
    prefs = _read_prefs(root, 'user_scoped_identity_keys.xml') or []
    pd = {k: v for k, _t, v in prefs}
    if pd:
        try:
            ob = base64.b64decode(pd.get('out_beta', '')) if pd.get('out_beta') else b''
        except (ValueError, TypeError):
            ob = b''
        out.append({'_source': 'shared_prefs/user_scoped_identity_keys.xml:out_beta', 'artifact': 'owner_identity_key_prefs',
                    'user_id': pd.get('user_id'), 'version': pd.get('version'),
                    'public_key_sha256': hashlib.sha256(ob).hexdigest() if ob else None,
                    'private_key_present': bool(pd.get('in_beta')), 'in_beta': mask(pd.get('in_beta')),
                    'iwek': mask(pd.get('iwek'))})
    return out


def extract_feature_social(root):
    """feature db: Charms (friendship charms), MapBestFriend, FriendCommunities, AuraData,
    FriendBloopsDataStorage, LocationMutedFriends."""
    rel = 'databases/feature'
    con = _open_db(root, rel)
    out = []
    for r in _rows(con, rel, 'Charms'):
        out.append({'_source': '%s:Charms:%s' % (rel, r['rid']), 'artifact': 'charm', 'owner_id': r['ownerId'],
                    'owner_type': r['ownerType'], 'charm_id': r['charmId'], 'display_name': r['displayName'],
                    'description': (r['descriptionTemplate'] or '')[:120], 'source': r['source'],
                    'hidden': r['hidden'], 'unviewed': r['unviewed'], 'display_order': r['displayOrder']})
    for r in _rows(con, rel, 'MapBestFriend'):
        out.append({'_source': '%s:MapBestFriend:%s' % (rel, r['rid']), 'artifact': 'map_best_friend',
                    'user_id': r['userId'], 'ranking': r['ranking']})
    for r in _rows(con, rel, 'FriendCommunities'):
        out.append({'_source': '%s:FriendCommunities:%s' % (rel, r['rid']), 'artifact': 'friend_community',
                    'user_id': r['userId'], 'group_id': r['groupId'], 'display_name': r['displayName']})
    for r in _rows(con, rel, 'AuraData'):
        out.append({'_source': '%s:AuraData:%s' % (rel, r['rid']), 'artifact': 'aura',
                    'user_id': r['ownerID'], 'personality_profile_len': len(r['personalityProfile'] or b''),
                    'compatibility_profile_len': len(r['compatibilityProfile'] or b'')})
    for r in _rows(con, rel, 'FriendBloopsDataStorage'):
        out.append({'_source': '%s:FriendBloopsDataStorage:%s' % (rel, r['rid']), 'artifact': 'friend_bloops',
                    'user_id': r['userId'], 'gender': r['gender'], 'created': iso_ms(r['creationTimestamp'])})
    for r in _rows(con, rel, 'LocationMutedFriends'):
        out.append({'_source': '%s:LocationMutedFriends:%s' % (rel, r['rid']), 'artifact': 'location_muted_friends',
                    'user_ids': r['mutedFriendIds'], 'sync_status': r['syncStatus']})
    return out


def extract_misc_social(root):
    """Smaller main.db / core.db / composer-cache social artifacts."""
    out = []
    rel = 'databases/main.db'
    con = _open_db(root, rel)
    for r in _rows(con, rel, 'RecentlyActiveFriend'):
        out.append({'_source': '%s:RecentlyActiveFriend:%s' % (rel, r['rid']), 'artifact': 'recently_active_friend',
                    'user_id': r['userId'], 'active': bool(r['active']), 'updated': iso_ms(r['lastUpdatedTimestampMs'])})
    for r in _rows(con, rel, 'PendingFriendRequestReminderPin'):
        out.append({'_source': '%s:PendingFriendRequestReminderPin:%s' % (rel, r['rid']),
                    'artifact': 'pending_friend_request_reminder', 'user_id': r['userId'], 'rank': r['payloadRank'],
                    'impression_count': r['impressionCount']})
    for r in _rows(con, rel, 'LocalConversationInteraction'):
        out.append({'_source': '%s:LocalConversationInteraction:%s' % (rel, r['rid']),
                    'artifact': 'local_conversation_interaction', 'conversation_id': r['conversationId'],
                    'interaction': LOCAL_CONV_INTERACTION.get(r['interactionType'], r['interactionType']),
                    'timestamp': iso_ms(r['interactionTimestamp'])})
    for r in _rows(con, rel, 'SendToLastSnapRecipients'):
        out.append({'_source': '%s:SendToLastSnapRecipients:%s' % (rel, r['rid']), 'artifact': 'last_snap_recipient',
                    'key': r['key'], 'feed_kind': r['feedKind'], 'display_name': r['displayName'],
                    'selected': iso_ms(r['selectionTimestamp'])})
    for r in _rows(con, rel, 'Friendmoji'):
        out.append({'_source': '%s:Friendmoji:%s' % (rel, r['rid']), 'artifact': 'friendmoji_def',
                    'category': r['category'], 'emoji': r['emoji'], 'title': r['title']})
    for r in _rows(con, rel, 'BlacklistFriend'):
        out.append({'_source': '%s:BlacklistFriend:%s' % (rel, r['rid']), 'artifact': 'blacklist_friend',
                    'user_id': r['friendId']})
    for r in _rows(con, rel, 'IncomingFriendSyncToken'):
        out.append({'_source': '%s:IncomingFriendSyncToken:%s' % (rel, r['rid']), 'artifact': 'friend_sync_cursor',
                    'cursor': iso_ms(r['cursor']), 'last_full_sync': iso_ms(r['lastFullSyncTs'])})
    rel = 'databases/core.db'
    con = _open_db(root, rel)
    for r in _rows(con, rel, 'Preferences', "select rowid as rid, * from Preferences where key="
                   "'STORIES~MY_STORY_PRIVACY_CUSTOM_USER_BLACKLIST'"):
        try:
            ids = [d.get('a') for d in json.loads(r['stringValue'] or '[]')]
        except ValueError:
            ids = []
        for u in ids:
            out.append({'_source': '%s:Preferences:%s' % (rel, r['rid']), 'artifact': 'my_story_hidden_from',
                        'user_id': u})
    for sub in ('files/composer_cache', 'files/valdi_cache'):
        base = os.path.join(root, *sub.split('/'), 'sqlite')
        if not os.path.isdir(base):
            continue
        for uid in os.listdir(base):
            rel = '%s/sqlite/%s/send_to_suggestions.db' % (sub, uid)
            con = _open_db(root, rel)
            if con is None or not _table_exists(con, 'SendToSuggestion'):
                continue
            for r in con.execute('select s.rowid as rid, s.*, (select group_concat(user_id) from SendToSuggestionUser u '
                                 'where u.suggestion_id=s.suggestion_id) as users from SendToSuggestion s'):
                out.append({'_source': '%s:SendToSuggestion:%s' % (rel, r['rid']), 'artifact': 'send_to_suggestion',
                            'suggestion_id': r['suggestion_id'], 'source': r['source'], 'score': r['score'],
                            'created': iso_s(r['created_timestamp']),
                            'user_ids': (r['users'] or '').split(',') if r['users'] else []})
    return out


def extract_friends(root):
    """Normalized per-user record for every main.db Friend row, joined with all social-graph tables."""
    owner = get_owner_id(root)
    rel = 'databases/main.db'
    con = _open_db(root, rel)
    if con is None or not _table_exists(con, 'Friend'):
        return []
    cu = {r['_id']: r for r in _rows(con, rel, 'CombinedUsername')}
    bf = [r['friendRowId'] for r in _rows(con, rel, 'BestFriend', 'select friendRowId from BestFriend order by _id')]
    ebf = [r['friendRowId'] for r in _rows(con, rel, 'ExtendedBestFriend',
                                            'select friendRowId from ExtendedBestFriend order by _id')]
    bfpos = {r['friendRowId']: r['viewedPosition'] for r in _rows(con, rel, 'BestFriendViewedPosition')}
    fscore = {r['friendRowId']: r for r in _rows(con, rel, 'FriendScore')}
    wam = {r['friendRowId']: r for r in _rows(con, rel, 'FriendWhoAddedMe')}
    sug = {r['friendRowId']: r for r in _rows(con, rel, 'SuggestedFriend')}
    splace = {}
    for r in _rows(con, rel, 'SuggestedFriendPlacement'):
        splace.setdefault(r['friendRowId'], []).append(SUGGESTION_PLACEMENT.get(r['suggestionPlacement'],
                                                                                r['suggestionPlacement']))
    ra = {r['userId']: r for r in _rows(con, rel, 'RecentlyActiveFriend')}
    feed = {}
    for f in extract_feed_streaks(root, owner):
        if f['other_user_id']:
            feed[f['other_user_id']] = f
    convs = _one_to_one_conversations(root, owner)
    fcon = _open_db(root, 'databases/feature')
    charms, mapbf, comm = {}, {}, {}
    for r in _rows(fcon, 'databases/feature', 'Charms'):
        charms.setdefault(r['ownerId'], []).append(r['displayName'])
    for r in _rows(fcon, 'databases/feature', 'MapBestFriend'):
        mapbf[r['userId']] = r['ranking']
    for r in _rows(fcon, 'databases/feature', 'FriendCommunities'):
        comm.setdefault(r['userId'], []).append(r['displayName'])
    hidden_story = set(x['user_id'] for x in extract_misc_social(root) if x['artifact'] == 'my_story_hidden_from')

    out = []
    for r in con.execute('select rowid as rid, * from Friend order by _id'):
        rid = r['_id']
        uid = r['userId']
        lt = r['friendLinkType']
        c = cu.get(r['combinedUsernameRowId'])
        cur_un = (c['mutableUsername'] or c['originalUsername']) if c else r['username']
        status = 'self' if uid == owner else FRIEND_STATUS.get(lt, 'unknown_%s' % lt)
        bm, bd, bmmdd = decode_birthday(r['birthday'])
        srcs = ['%s:Friend:%s' % (rel, r['rid'])]
        rec = {
            '_source': srcs[0],
            'friend_row_id': rid,
            'user_id': uid,
            'username': r['username'],                       # original/immutable username (CombinedUsername.originalUsername)
            'current_username': cur_un,                      # mutableUsername if changed
            'username_changed': bool(c and c['mutableUsername'] and c['mutableUsername'] != c['originalUsername']),
            'display_name': r['displayName'],
            'server_display_name': r['serverDisplayName'],
            'friend_link_type': lt,
            'friend_link_type_name': FRIEND_LINK_TYPE.get(lt) if lt is not None else None,
            'friend_status': status,
            'special_account': SPECIAL_ACCOUNTS.get(r['username']),
            'sync_source': r['syncSource'],
            'sync_source_name': FRIEND_SYNC_SOURCE.get(r['syncSource']),
            'added_timestamp_ms': r['addedTimestamp'],       # owner -> friend
            'added_timestamp': iso_ms(r['addedTimestamp']),
            'reverse_added_timestamp_ms': r['reverseAddedTimestamp'],  # friend -> owner
            'reverse_added_timestamp': iso_ms(r['reverseAddedTimestamp']),
            'link_creation_ts': iso_ms(r['linkCreationTs']),
            'streak_length_friend_tbl': r['streakLength'],   # legacy / often stale
            'streak_expiration_friend_tbl': iso_ms(r['streakExpiration']),
            'best_friend_rank': bf.index(rid) if rid in bf else None,          # 0-based, BestFriend._id order
            'extended_best_friend_rank': ebf.index(rid) if rid in ebf else None,
            'best_friend_viewed_position': bfpos.get(rid),
            'is_pinned_best_friend': bool(r['isPinnedBestFriend']),
            'reverse_best_friend_ranking': r['reverseBestFriendRanking'],
            'friendmoji_categories': r['friendmojiCategories'],
            'birthday_raw': r['birthday'], 'birthday_month': bm, 'birthday_day': bd, 'birthday_mm_dd': bmmdd,
            'bitmoji_avatar_id': r['bitmojiAvatarId'], 'bitmoji_selfie_id': r['bitmojiSelfieId'],
            'phone': r['phone'],
            'snap_score': r['score'],
            'is_popular': r['isPopular'], 'is_official': r['isOfficial'], 'is_brand': r['isBrand'],
            'is_plus_subscriber': r['isPlusSubscriber'], 'story_muted': r['storyMuted'],
            'has_fidelius_public_key': r['fideliusKeys'] is not None,
            'my_story_hidden_from': uid in hidden_story,
        }
        if rid in fscore:
            fs = fscore[rid]
            rec['friend_score_updated'] = iso_ms(fs['lastUpdateTimestamp'])
            srcs.append('%s:FriendScore:%s' % (rel, fs['rid']))
        if rid in wam:
            w = wam[rid]
            rec.update({'added_me': True, 'added_me_source': w['addSource'], 'added_me_added_back': bool(w['added']),
                        'added_me_ignored': bool(w['ignored'])})
            srcs.append('%s:FriendWhoAddedMe:%s' % (rel, w['rid']))
        if rid in sug:
            s = sug[rid]
            rec.update({'suggestion_reason': s['suggestionReason'], 'suggestion_hidden': bool(s['hidden']),
                        'suggestion_seen': bool(s['seen']), 'suggestion_placements': splace.get(rid, [])})
            srcs.append('%s:SuggestedFriend:%s' % (rel, s['rid']))
        if uid in ra:
            rec['recently_active'] = bool(ra[uid]['active'])
            srcs.append('%s:RecentlyActiveFriend:%s' % (rel, ra[uid]['rid']))
        if uid in feed:
            f = feed[uid]
            rec.update({'feed_conversation_id': f['conversation_id'], 'streak_count': f['streak_count'],
                        'streak_expiration': f['streak_expiration'],
                        'latest_expired_streak_count': f['latest_expired_streak_count'],
                        'latest_expired_streak_expiration': f['latest_expired_streak_expiration']})
            srcs.append(f['_source'])
        if uid in convs:
            rec['one_to_one_conversations'] = [{k: v for k, v in x.items() if k != 'source'} for x in convs[uid]]
            rec['message_count'] = sum(x['message_count'] for x in convs[uid])
            srcs.extend(x['source'] for x in convs[uid])
        if uid in charms:
            rec['charms'] = sorted(set(charms[uid]))
        if uid in mapbf:
            rec['map_best_friend_rank'] = mapbf[uid]
        if uid in comm:
            rec['communities'] = comm[uid]
        rec['_sources'] = srcs
        out.append(rec)
    return out


def summarize_friend_status(friends):
    from collections import Counter
    return dict(Counter(f['friend_status'] for f in friends))


ALL_EXTRACTORS = [
    extract_owner_profile, extract_core_snap_user_store, extract_core_user_properties,
    extract_core_identity_preferences, extract_shared_prefs_identity, extract_device_files,
    extract_main_tokens_and_notif, extract_arroyo_session_values, extract_combined_usernames,
    extract_friend_who_added_me, extract_suggested_friends, extract_feed_streaks, extract_fidelius,
    extract_feature_social, extract_misc_social, extract_friends,
]


def _short(d, n=400):
    s = json.dumps(d, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[:n] + ' ...'


if __name__ == '__main__':
    root = sys.argv[1] if len(sys.argv) > 1 else sys.exit('usage: python -m snapinsight.parsers.ext.<module> <com.snapchat.android folder>')
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except AttributeError:
        pass
    print('root =', root, '| owner =', get_owner_id(root))
    for fn in ALL_EXTRACTORS:
        rows = fn(root)
        print('\n== %s: %d rows' % (fn.__name__, len(rows)))
        for r in rows[:2]:
            print('  ', _short(r))
        if fn is extract_friends:
            print('  friend_status counts:', summarize_friend_status(rows))
            print('  username_changed:', sum(1 for r in rows if r['username_changed']),
                  '| with best_friend_rank:', sum(1 for r in rows if r['best_friend_rank'] is not None),
                  '| active streaks (feed):', sum(1 for r in rows if (r.get('streak_count') or 0) > 0),
                  '| birthdays:', sum(1 for r in rows if r['birthday_mm_dd']))
