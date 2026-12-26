#!/usr/bin/env python3
"""
Stories, Discover, Snap Map and locations: readers for
  * Stories (main.db Story / StorySnap / Snap / MobStoryMetadata / PostableStory / SendToLastSnapRecipients ...)
  * Discover / Spotlight consumption (simple_db_helper.db PlaybackSnapView, StoryInteractionSignals, ...)
  * Snap Map + every location artifact (feature DB ShareLocationPreferences..., files/mbgl-offline.db,
    files/MixerLocationStore.proto, creativetools.platform.db FeedTree, arroyo.db snap capture location,
    memories.db memories_snap lat/lon)

Every function takes `root` = path of a com.snapchat.android folder (or a scratch tree laid out identically)
and returns list[dict]; every dict carries `_source` ('relpath:table:rowid' or 'relpath:offset').

SQLite databases are NEVER opened in place: the db + -wal + -shm are copied to a private temp dir first.
Standard library only.
"""
import atexit
import base64
import datetime as _dt
import json
import urllib.parse
import logging
import math
import os
import re
import shutil
import sqlite3
import struct
import sys
import tempfile
import xml.etree.ElementTree as ET
import zlib

OWNER_ID = None  # optional: set to the account owner's user id to flag "mine" rows

# ----------------------------------------------------------------------------------------------------------
# generic helpers
# ----------------------------------------------------------------------------------------------------------
_TMP = None
_COPIES = {}


def _tmpdir():
    global _TMP
    if _TMP is None:
        _TMP = tempfile.mkdtemp(prefix='snap_sml_')
        atexit.register(lambda: shutil.rmtree(_TMP, ignore_errors=True))
    return _TMP


def _copy_db(root, relpath):
    """Copy db (+ -wal/-shm/-journal) into a private temp dir; return temp path or None."""
    key = (os.path.abspath(root), relpath)
    if key in _COPIES:
        return _COPIES[key]
    src = os.path.join(root, *relpath.split('/'))
    if not os.path.isfile(src):
        _COPIES[key] = None
        return None
    d = os.path.join(_tmpdir(), str(len(_COPIES)))
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, os.path.basename(src))
    shutil.copy2(src, dst)
    for suf in ('-wal', '-shm', '-journal'):
        if os.path.isfile(src + suf):
            shutil.copy2(src + suf, dst + suf)
    _COPIES[key] = dst
    return dst


class _Row(sqlite3.Row):
    """A row in which a column the table does not have reads as None.  Snapchat adds columns from version to
    version; an extraction made by an older version must still give every row it holds."""

    def __getitem__(self, key):
        try:
            return super().__getitem__(key)
        except IndexError:
            if isinstance(key, str):
                return None
            raise


def _connect(root, relpath):
    p = _copy_db(root, relpath)
    if not p:
        return None
    c = sqlite3.connect(p)
    c.row_factory = _Row
    return c


def _columns(c, table):
    return [r[1] for r in c.execute('pragma table_info("%s")' % table.replace('"', '""'))]


def _first_column(c, table, names):
    """The first of ``names`` this version of the table has, or None."""
    have = set(_columns(c, table))
    return next((n for n in names if n in have), None)


# the time a story snap is shown under: the column newer versions have, else when it was posted or made
STORY_SNAP_TIME = ('displayTimestamp', 'postedTimestamp', 'creationTimestamp')


def _tables(c):
    return {r[0] for r in c.execute("select name from sqlite_master where type='table'")}


def _iso_ms(v):
    try:
        v = int(v)
        if v <= 0 or v > 4102444800000:  # > 2100-01-01 => sentinel / not a time
            return None
        return _dt.datetime.fromtimestamp(v / 1000.0, _dt.timezone.utc).isoformat(timespec='milliseconds')
    except Exception:
        return None


def _iso_s(v):
    try:
        v = int(v)
        if v <= 0 or v > 4102444800:
            return None
        return _dt.datetime.fromtimestamp(v, _dt.timezone.utc).isoformat()
    except Exception:
        return None


def _rowdict(r, skip_blobs=True):
    d = {}
    for k in r.keys():
        v = r[k]
        if isinstance(v, bytes):
            if skip_blobs:
                d[k + '_len'] = len(v)
                continue
            v = v.hex()
        d[k] = v
    return d


# ---- schema-less protobuf decoder (from scratch/pb.py, extended) ----
def _varint(b, i):
    r = 0
    s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7f) << s
        s += 7
        if c < 0x80:
            return r, i
        if s > 70:  # a varint is at most 10 bytes; refuse longer runs (also keeps decoding linear)
            raise ValueError('varint too long')


def pb_decode(b, depth=0, maxdepth=10):
    """-> list of (field, type, value[, raw]) ; type in v|64|32|b|m ; None if not a protobuf"""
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
                if i + 8 > len(b):
                    return None
                out.append((f, '64', int.from_bytes(b[i:i + 8], 'little')))
                i += 8
            elif wt == 5:
                if i + 4 > len(b):
                    return None
                out.append((f, '32', int.from_bytes(b[i:i + 4], 'little')))
                i += 4
            elif wt == 2:
                ln, i = _varint(b, i)
                d = b[i:i + ln]
                i += ln
                if i > len(b):
                    return None
                sub = pb_decode(d, depth + 1) if (depth < maxdepth and ln > 0) else None
                if sub:
                    out.append((f, 'm', sub, d))
                else:
                    out.append((f, 'b', d))
            else:
                return None
        return out
    except Exception:
        return None


def _f64(u):
    return struct.unpack('<d', struct.pack('<Q', u))[0]


def _f32(u):
    return struct.unpack('<f', struct.pack('<I', u))[0]


def _sint64(u):
    return u - (1 << 64) if u >= (1 << 63) else u


def pb_get(msg, path):
    """all sub-messages (decoded lists) at a field path, e.g. [4,4,11,25]"""
    cur = [msg]
    for p in path:
        nxt = []
        for m in cur:
            for e in m or []:
                if e[0] == p and e[1] == 'm':
                    nxt.append(e[2])
        cur = nxt
    return cur


def pb_first(msg, field, typ=None):
    for e in msg or []:
        if e[0] == field and (typ is None or e[1] == typ):
            return e
    return None


def pb_str(e):
    if e is None:
        return None
    raw = e[3] if e[1] == 'm' else e[2]
    if isinstance(raw, (bytes, bytearray)):
        try:
            return raw.decode('utf-8')
        except Exception:
            return raw.hex()
    return raw


def _uuid_from_2xfixed64(m):
    """Snap UUID proto {1: fixed64 msb, 2: fixed64 lsb}"""
    a = pb_first(m, 1, '64')
    b = pb_first(m, 2, '64')
    if not a or not b:
        return None
    h = '%016x%016x' % (a[2], b[2])
    return '%s-%s-%s-%s-%s' % (h[0:8], h[8:12], h[12:16], h[16:20], h[20:32])


# ---- minimal SQLite record carver (for freelist / unallocated / stale WAL frames) ----
def _sq_varint(b, i):
    r = 0
    for k in range(9):
        c = b[i]
        i += 1
        if k == 8:
            return (r << 8) | c, i
        r = (r << 7) | (c & 0x7f)
        if c < 0x80:
            return r, i
    return r, i


def _sq_len(t):
    if t in (0, 8, 9):
        return 0
    if t in (1, 2, 3, 4):
        return t
    if t == 5:
        return 6
    if t in (6, 7):
        return 8
    if t >= 12:
        return (t - 12) // 2
    return None


def _sq_val(t, b):
    if t == 0:
        return None
    if t == 8:
        return 0
    if t == 9:
        return 1
    if 1 <= t <= 6:
        return int.from_bytes(b, 'big', signed=True)
    if t == 7:
        return struct.unpack('>d', b)[0]
    if t >= 13 and t % 2:
        return b.decode('utf-8', 'replace')
    return b


def _sq_parse_record_at(buf, st, ncols):
    """parse a record whose header starts at `st`; returns (types, values, end) or None"""
    hl, i = _sq_varint(buf, st)
    if hl < ncols or hl > 9 * ncols + 2:
        return None
    end = st + hl
    types = []
    while i < end:
        t, i = _sq_varint(buf, i)
        types.append(t)
    if i != end or len(types) != ncols:
        return None
    off = end
    vals = []
    for t in types:
        n = _sq_len(t)
        if n is None or off + n > len(buf):
            return None
        vals.append(_sq_val(t, buf[off:off + n]))
        off += n
    return types, vals, end


SLP_COLS = ['_id', 'syncStatus', 'version', 'ghostModeEnabled', 'ghostModeExpiration', 'backgroundSharingEnabled',
            'shareUsageData', 'audience', 'whitelistFriendIds', 'blacklistFriendIds',
            'ghostModeExpirationInClientTime', 'ghostModeDuration', 'isOnboarded', 'liveSessions',
            'pauseAllLiveSessions', 'pauseAllLiveSessionsExpiration', 'pauseAllLiveSessionsExpirationInClientTime',
            'pauseAllLiveSessionsDuration', 'isUpgradedToLiveOnly', 'onboardedToSimplified']


def carve_share_location_prefs(buf):
    """carve ShareLocationPreferences records (anchor: 'SYNCED'/'UNSYNCED' = column 2)"""
    out = []
    for m in re.finditer(rb'(?:UN)?SYNCED', buf):
        pos = m.start()
        slen = m.end() - m.start()
        for st in range(max(0, pos - 64), pos):
            try:
                p = _sq_parse_record_at(buf, st, len(SLP_COLS))
            except Exception:
                p = None
            if not p:
                continue
            types, vals, end = p
            if types[0] != 0 or types[1] != 13 + 2 * slen or end != pos or vals[7] not in LOCATION_AUDIENCE:
                continue
            out.append((st, dict(zip(SLP_COLS, vals))))
            break
    return out


class _DictRow(dict):
    def keys(self):
        return list(super().keys())


MAX_INFLATE = 8 * 1024 * 1024


class _TooBig(ValueError):
    pass


def _inflate(data, limit=MAX_INFLATE):
    """zlib-decompress with an output cap; raises ValueError when the output would exceed it."""
    do = zlib.decompressobj()
    out = do.decompress(data, limit + 1)
    if len(out) > limit or do.unconsumed_tail:
        raise _TooBig('decompressed data exceeds %d bytes' % limit)
    return out


# ---- slippy-map tile math ----
MAX_ZOOM = 30


def _check_tile(x, y, z):
    try:
        ok = all(math.isfinite(float(v)) for v in (x, y, z)) and 0 <= z <= MAX_ZOOM
    except (TypeError, ValueError, OverflowError):
        ok = False
    if not ok:
        raise ValueError('invalid tile coordinates %r,%r,%r' % (x, y, z))


def tile_bbox(z, x, y):
    _check_tile(x, y, z)
    n = 2.0 ** z

    def lat(yy):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * yy / n))))
    return {'west': x / n * 360.0 - 180.0, 'east': (x + 1) / n * 360.0 - 180.0,
            'north': lat(y), 'south': lat(y + 1)}


def tilexy_to_latlon(x, y, z):
    """fractional tile coordinates -> (lat, lon)"""
    _check_tile(x, y, z)
    n = 2.0 ** z
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lat, lon


# ---- WAL replay: yields a temp db image for every committed transaction in the (valid) WAL ----
MAX_WAL_COMMITS = 500             # committed states replayed per database
MAX_WAL_TOTAL_BYTES = 512_000_000  # total bytes of state images written per database


def wal_commit_states(root, relpath, max_db_bytes=80_000_000):
    src = os.path.join(root, *relpath.split('/'))
    wal = src + '-wal'
    if not (os.path.isfile(src) and os.path.isfile(wal)) or os.path.getsize(src) > max_db_bytes:
        return
    base = open(src, 'rb').read()
    w = open(wal, 'rb').read()
    if len(w) < 32:
        return
    magic, ver, ps, ckpt, s1, s2, c1, c2 = struct.unpack('>8I', w[:32])
    if magic not in (0x377f0682, 0x377f0683):
        return
    if not (512 <= ps <= 65536 and ps & (ps - 1) == 0):
        return  # not a valid SQLite page size
    pages = {}
    n = (len(w) - 32) // (24 + ps)
    max_pages = max(1, len(base) // ps) + n   # a state cannot sensibly be larger than the main db plus every WAL frame
    commit_no = 0
    written = 0
    d = os.path.join(_tmpdir(), 'wal_' + re.sub(r'\W', '_', relpath))
    os.makedirs(d, exist_ok=True)
    prev = None
    try:
        for i in range(n):
            off = 32 + i * (24 + ps)
            pg, dbsz, fs1, fs2 = struct.unpack('>4I', w[off:off + 16])
            if (fs1, fs2) != (s1, s2):
                break  # remaining frames belong to an older WAL generation
            pages[pg] = w[off + 24:off + 24 + ps]
            if dbsz:
                if commit_no >= MAX_WAL_COMMITS:
                    break
                dbsz = min(dbsz, max_pages)
                if written + dbsz * ps > MAX_WAL_TOTAL_BYTES:
                    break
                commit_no += 1
                img = bytearray(base[:dbsz * ps].ljust(dbsz * ps, b'\x00'))
                for p, data in pages.items():
                    if 1 <= p <= dbsz:
                        img[(p - 1) * ps:p * ps] = data
                if len(img) >= 20:
                    img[18] = 1
                    img[19] = 1  # legacy journal mode so sqlite does not look for a -wal
                path = os.path.join(d, 'state_%03d.db' % commit_no)
                with open(path, 'wb') as fh:
                    fh.write(img)
                written += len(img)
                if prev:  # the consumer has finished with the previous state by the time we resume
                    try:
                        os.remove(prev)
                    except OSError:
                        pass
                prev = path
                yield commit_no, i, path
    finally:
        if prev:
            try:
                os.remove(prev)
            except OSError:
                pass


def _wal_query_history(root, relpath, sql):
    """run sql on every committed WAL state; returns list of (commit_no, frame_idx, row-dict)"""
    out = []
    for commit_no, frame, path in wal_commit_states(root, relpath):
        c = None
        try:
            c = sqlite3.connect(path)
            c.row_factory = sqlite3.Row
            for r in c.execute(sql):
                out.append((commit_no, frame, r))
        except Exception:
            pass
        finally:
            if c is not None:
                c.close()
    return out


# ----------------------------------------------------------------------------------------------------------
# enums
# ----------------------------------------------------------------------------------------------------------
STORY_KIND = {0: 'FRIEND', 1: 'GROUP', 2: 'MY', 3: 'MY_OVERRIDDEN_PRIVACY', 4: 'OFFICIAL', 5: 'OUR',
              6: 'BUSINESS', 7: 'DISCOVER', 8: 'USER_SHARE', 9: 'THIRD_PARTY_APP', 10: 'SPOTLIGHT',
              11: 'USER_SHARE_GROUP'}                                 # defpackage/n731.java (VERIFIED)
SNAP_MEDIA_TYPE = {0: 'IMAGE', 1: 'VIDEO', 2: 'VIDEO_NO_SOUND'}      # defpackage/oxb0.java (likely mapping)
PLAYBACK_TYPE = {1: 'PUBLISHER', 2: 'DISCOVER_PUBLIC_USER', 3: 'PROMOTED_STORY'}  # defpackage/ucl0.java (VERIFIED)
LOCATION_AUDIENCE = ('FRIENDS', 'CUSTOM', 'BLACKLIST', 'NONE')        # defpackage/ob80.java (VERIFIED)
CORPUS_HINT = {16: 'publisher/show (16::publisherId#edition)', 17: 'public/creator story (DATA-ONLY)',
               18: 'public/creator story (DATA-ONLY)', 19: 'promoted/ad (19::adId)',
               26: 'friend story (isFriendStory=1)', 35: 'Spotlight snap (35::hash::ts)',
               43: 'unknown (43::)'}                                  # DATA-ONLY inference
MAPBOX_KIND = {0: 'Unknown', 1: 'Style', 2: 'Source', 3: 'Tile', 4: 'Glyphs', 5: 'SpriteImage',
               6: 'SpriteJSON', 7: 'Image', 8: 'Model(glb)'}          # Mapbox Resource::Kind (8 DATA-ONLY)


def _friend_map(c):
    m = {}
    try:
        for r in c.execute('select userId, username, displayName from Friend'):
            m[r['userId']] = (r['username'], r['displayName'])
    except Exception:
        pass
    return m


def _seq_time(v):
    """Story/StorySnap sequence numbers observed to be server epoch-seconds (DATA-ONLY)."""
    try:
        v = int(v)
        return _iso_s(v) if 1_300_000_000 <= v <= 2_100_000_000 else None
    except Exception:
        return None


# ----------------------------------------------------------------------------------------------------------
# 1. STORIES  (databases/main.db)
# ----------------------------------------------------------------------------------------------------------
MAIN = 'databases/main.db'


def stories(root):
    c = _connect(root, MAIN)
    if not c or 'Story' not in _tables(c):
        return []
    fm = _friend_map(c)
    mob = {}
    if 'MobStoryMetadata' in _tables(c):
        for r in c.execute('select * from MobStoryMetadata'):
            mob[r['storyRowId']] = r
    cnt = {}
    if 'StorySnap' in _tables(c):
        when = _first_column(c, 'StorySnap', STORY_SNAP_TIME)
        cnt = {r[0]: (r[1], r[2]) for r in c.execute(
            'select storyRowId, count(*), %s from StorySnap group by storyRowId' % ('max("%s")' % when if when else 'null'))}
    out = []
    for r in c.execute('select * from Story order by _id'):
        u = r['userId']
        un, dn = fm.get(u, (None, None))
        m = mob.get(r['_id'])
        d = {
            '_source': '%s:Story:%s' % (MAIN, r['_id']),
            'story_row_id': r['_id'], 'story_id': r['storyId'],
            'kind': r['kind'], 'kind_name': STORY_KIND.get(r['kind'], 'UNKNOWN_%s' % r['kind']),
            'group_story_type': r['groupStoryType'], 'display_name': r['displayName'],
            'user_id': u, 'friend_username': un, 'friend_display_name': dn,
            'is_owner': (OWNER_ID is not None and u == OWNER_ID) or r['kind'] in (2, 3),
            'is_postable': r['isPostable'], 'is_local': r['isLocal'], 'is_friend_of_friend': r['isFriendOfFriend'],
            'ranking_id': r['rankingId'], 'last_sync_request_id': r['lastSyncRequestId'],
            'min_sequence': r['minSequence'], 'max_sequence': r['maxSequence'],
            'last_sync_max_sequence': r['lastSyncMaxSequence'],
            'first_post_time_from_seq': _seq_time(r['minSequence']),
            'latest_post_time_from_seq': _seq_time(r['maxSequence']),
            'latest_timestamp_deprecated': _iso_ms(r['latestTimeStamp']),
            'viewed_deprecated': r['viewed'],
            'cached_story_snaps': cnt.get(r['_id'], (0, None))[0],
            'latest_cached_snap_display_time': _iso_ms(cnt.get(r['_id'], (0, None))[1]),
        }
        if m is not None:
            d.update({'mob_creator_user_id': m['creatorUserId'],
                      'mob_creator_username': fm.get(m['creatorUserId'], (None, None))[0],
                      'mob_creator_display_name': m['creatorDisplayName'],
                      'mob_created': _iso_ms(m['createTimestamp']), 'mob_display_name': m['displayName'],
                      'mob_custom_subtype': m['customStorySubtype'], 'mob_group_story_type': m['groupStoryType'],
                      'mob_member_user_ids': m['memberUserIds'], 'mob_joined': _iso_ms(m['joinedTimestampMs']),
                      'mob_moderator_user_ids': m['moderatorUserIds'], 'mob_auto_save': m['autoSaveToMemories'],
                      'mob_private_story': (1 if m['privateStoryMetadata'] else 0) if 'privateStoryMetadata' in m.keys() else None,
                      'mob_type_extra_data': (m['typeExtraData'] or b'').decode('utf-8', 'replace')
                      if isinstance(m['typeExtraData'], bytes) else m['typeExtraData']})
        out.append(d)
    return out


def _context_hint(s):
    """StorySnap.contextHint (base64 protobuf): pull venue ids and hashtags"""
    res = {'venue_ids': [], 'hashtags': []}
    try:
        m = pb_decode(base64.b64decode(s))
    except Exception:
        return res

    def walk(msg):
        for e in msg or []:
            if e[1] in ('m', 'b'):
                t = pb_str(e)
                if isinstance(t, str):
                    if re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', t):
                        if t not in res['venue_ids']:
                            res['venue_ids'].append(t)
                    elif t.startswith('#') and t not in res['hashtags']:
                        res['hashtags'].append(t)
                if e[1] == 'm':
                    walk(e[2])
    walk(m)
    return res


def story_snaps(root):
    """All cached StorySnap rows (friend stories viewed/available + own posts if any)"""
    c = _connect(root, MAIN)
    if not c or 'StorySnap' not in _tables(c):
        return []
    fm = _friend_map(c)
    out = []
    q = ('select ss.*, s.kind as _kind, s.storyId as _storyId, s.displayName as _storyName, '
         'sn.snapId as _snapId, sn.mediaId as _mediaId, sn.mediaUrl as _mediaUrl, sn.mediaKey as _mediaKey, '
         'sn.mediaIv as _mediaIv, sn.snapType as _snapType, sn.durationInMs as _dur, sn.timestamp as _snapTs '
         'from StorySnap ss left join Story s on s._id=ss.storyRowId left join Snap sn on sn._id=ss.snapRowId '
         'order by ss."%s"' % (_first_column(c, 'StorySnap', STORY_SNAP_TIME) or '_id'))
    for r in c.execute(q):
        uid = r['userId']
        ch = _context_hint(r['contextHint']) if r['contextHint'] else {'venue_ids': [], 'hashtags': []}
        kind = r['_kind']
        d = {
            '_source': '%s:StorySnap:%s' % (MAIN, r['_id']),
            'story_snap_row_id': r['_id'], 'snap_row_id': r['snapRowId'], 'client_id': r['clientId'],
            'story_row_id': r['storyRowId'], 'story_id': r['_storyId'],
            'story_kind': kind, 'story_kind_name': STORY_KIND.get(kind),
            'story_display_name': r['_storyName'],
            'poster_user_id': uid, 'poster_username': fm.get(uid, (None, None))[0] or r['username'],
            'poster_display_name': fm.get(uid, (None, None))[1] or r['displayName'],
            'is_mine': (OWNER_ID is not None and uid == OWNER_ID) or kind in (2, 3, 5, 10),
            'snap_id': r['_snapId'], 'media_id': r['_mediaId'], 'media_url': r['_mediaUrl'],
            'media_key_b64': r['_mediaKey'], 'media_iv_b64': r['_mediaIv'],
            'snap_media_type': r['_snapType'], 'snap_media_type_name': SNAP_MEDIA_TYPE.get(r['_snapType']),
            'duration_ms': r['_dur'], 'display_seconds': r['canonicalDisplayTime'],
            'snap_timestamp': _iso_ms(r['_snapTs']),
            'display_timestamp': _iso_ms(r['displayTimestamp']),
            'creation_timestamp': _iso_ms(r['creationTimestamp']),
            'posted_timestamp': _iso_ms(r['postedTimestamp']),
            'expiration_timestamp': _iso_ms(r['expirationTimestamp']),
            'sequence': r['sequence'], 'sequence_time': _seq_time(r['sequence']),
            'viewed': r['viewed'], 'caption': r['captionTextDisplay'], 'description': r['description'],
            'venue_id': r['venueId'], 'context_venue_ids': ch['venue_ids'], 'hashtags': ch['hashtags'],
            'filter_id': r['filterId'], 'encrypted_geo_logging_data': r['encryptedGeoLoggingData'],
            'multi_snap_bundle_id': r['multiSnapBundleId'], 'multi_snap_segment': r['multiSnapSegmentId'],
            'multi_snap_segment_count': r['multiSnapSegmentCount'],
            'client_status': r['clientStatus'], 'snap_source': r['snapSource'],
            'friend_view_count': r['friendViewCount'], 'other_view_count': r['otherViewCount'],
            'friend_screenshot_count': r['friendScreenshotCount'], 'other_screenshot_count': r['otherScreenshotCount'],
            'friend_screen_record_count': r['friendScreenCaptureRecordingCount'],
            'other_screen_record_count': r['otherScreenCaptureRecordingCount'],
            'friend_save_count': r['friendSnapSaveCount'], 'other_save_count': r['otherSnapSaveCount'],
            'boost_count': r['boostCount'], 'share_count': r['shareCount'],
            'spotlight_snap_status': r['spotlightSnapStatus'],
            'thumbnail_url': r['thumbnailUrl'],
        }
        out.append(d)
    return out


def my_story_snaps(root):
    """Owner's own story posts (My Story / Our Story / Spotlight) with view & screenshot counters."""
    return [d for d in story_snaps(root) if d['is_mine']]


def story_notes(root):
    """StoryNote = per-viewer view/screenshot notes for the owner's story snaps (viewer list)."""
    c = _connect(root, MAIN)
    if not c or 'StoryNote' not in _tables(c):
        return []
    fm = _friend_map(c)
    out = []
    for r in c.execute('select * from StoryNote'):
        d = _rowdict(r)
        d['_source'] = '%s:StoryNote:%s' % (MAIN, r['_id'])
        d['timestamp_iso'] = _iso_ms(r['timestamp'])
        d['viewer_username_resolved'] = fm.get(r['viewerUserId'], (None, None))[0]
        out.append(d)
    return out


def snaps(root):
    c = _connect(root, MAIN)
    if not c or 'Snap' not in _tables(c):
        return []
    linked = {r[0] for r in c.execute('select snapRowId from StorySnap')} if 'StorySnap' in _tables(c) else set()
    out = []
    for r in c.execute('select * from Snap order by timestamp'):
        d = _rowdict(r)
        d['_source'] = '%s:Snap:%s' % (MAIN, r['_id'])
        d['timestamp_iso'] = _iso_ms(r['timestamp'])
        d['snap_type_name'] = SNAP_MEDIA_TYPE.get(r['snapType'])
        d['linked_to_story_snap'] = r['_id'] in linked
        out.append(d)
    return out


def story_post_targets(root):
    """PostableStory, PostableContentDestination (owner's postable stories) + SendToLastSnapRecipients."""
    c = _connect(root, MAIN)
    if not c:
        return []
    t = _tables(c)
    out = []
    if 'PostableStory' in t:
        for r in c.execute('select * from PostableStory'):
            d = _rowdict(r)
            d.update({'_source': '%s:PostableStory:%s' % (MAIN, r['_id']), 'artifact': 'PostableStory',
                      'last_action': _iso_ms(r['lastActionTimestamp']),
                      'most_recent_post': _iso_ms(r['mostRecentPostTimestamp']),
                      'created': _iso_ms(r['creationTimestamp'])})
            out.append(d)
    if 'PostableContentDestination' in t:
        for r in c.execute('select * from PostableContentDestination'):
            d = _rowdict(r)
            d.update({'_source': '%s:PostableContentDestination:%s' % (MAIN, r['_id']),
                      'artifact': 'PostableContentDestination', 'story_kind_name': STORY_KIND.get(r['storyKind'])})
            out.append(d)
    if 'SendToLastSnapRecipients' in t:
        for r in c.execute('select * from SendToLastSnapRecipients order by selectionTimestamp'):
            d = _rowdict(r)
            d.update({'_source': '%s:SendToLastSnapRecipients:%s' % (MAIN, r['_id']),
                      'artifact': 'SendToLastSnapRecipients', 'selection_time': _iso_ms(r['selectionTimestamp']),
                      'story_kind_name': STORY_KIND.get(r['storyKind']) if r['storyKind'] is not None else None})
            out.append(d)
    return out


def public_user_story_views(root):
    """main.db PublicUserStory: public profiles whose stories were consumed (ad pacing) + snap timestamps"""
    c = _connect(root, MAIN)
    if not c or 'PublicUserStory' not in _tables(c):
        return []
    out = []
    for r in c.execute('select * from PublicUserStory'):
        ts = [x for x in (r['snapTimestamps'] or '').split(',') if x.strip()]
        out.append({'_source': '%s:PublicUserStory:%s' % (MAIN, r['_id']), 'profile_id': r['profileId'],
                    'last_ad_time': _iso_ms(r['lastAdTimestamp']),
                    'content_consumed_after_last_ad': r['contentConsumedAfterLastAd'],
                    'snap_timestamps': [_iso_ms(x) for x in ts]})
    return out


# ----------------------------------------------------------------------------------------------------------
# 2. DISCOVER / SPOTLIGHT  (databases/simple_db_helper.db)
# ----------------------------------------------------------------------------------------------------------
SDB = 'databases/simple_db_helper.db'


def discover_views(root):
    """PlaybackSnapView = Discover/Spotlight/public-story snaps the user actually played."""
    c = _connect(root, SDB)
    if not c or 'PlaybackSnapView' not in _tables(c):
        return []
    dss = {}
    if 'DiscoverStorySnap' in _tables(c):
        for r in c.execute('select rawSnapId, storyId, displayName, title, creatorUserId, featureType, '
                           'compositeStoryId, creationTimestampMs, mediaUrl, snapSource, description '
                           'from DiscoverStorySnap'):
            dss.setdefault(r['rawSnapId'], r)
    out = []
    for r in c.execute('select * from PlaybackSnapView order by viewStartTimestampMillis'):
        m = dss.get(r['snapId'])
        sid = r['storyId'] or ''
        corpus = None
        if '::' in sid:
            try:
                corpus = int(sid.split('::')[0])
            except ValueError:
                pass
        out.append({
            '_source': '%s:PlaybackSnapView:%s' % (SDB, r['_id']),
            'type': r['type'], 'type_name': PLAYBACK_TYPE.get(r['type']),
            'snap_id': r['snapId'], 'story_id': sid, 'story_corpus': corpus,
            'view_start': _iso_ms(r['viewStartTimestampMillis']), 'view_start_ms': r['viewStartTimestampMillis'],
            'view_duration_ms': r['viewDurationMillis'], 'fully_viewed': r['isFullyViewed'],
            'snap_expiration': _iso_ms(r['snapExpirationTimestampMillis']),
            'creator_display_name': m['displayName'] if m else None,
            'title': m['title'] if m else None, 'creator_user_id': m['creatorUserId'] if m else None,
            'snap_created': _iso_ms(m['creationTimestampMs']) if m else None,
            'feature_type': m['featureType'] if m else None,
            'media_url': m['mediaUrl'] if m else None,
        })
    return out


_PSV_HDR = re.compile(rb'[\x08-\x0e]\x00[\x01\x08\x09](?:[\x0d-\x7f]|[\x81-\x83][\x00-\x7f])[\x04\x05\x06]'
                      rb'[\x00-\x06\x08\x09][\x00\x04\x05\x06\x08\x09](?:[\x0d-\x7f]|[\x81-\x83][\x00-\x7f])[\x00\x01\x08\x09]',
                      re.S)


def carved_discover_views(root):
    """Deleted/older PlaybackSnapView records carved (header-anchored) from simple_db_helper.db (freelist +
    unallocated) and its -wal; only rows absent from the live table are returned."""
    c = _connect(root, SDB)
    live = set()
    if c and 'PlaybackSnapView' in _tables(c):
        live = {(r[0], r[1], r[2]) for r in c.execute(
            'select snapId, storyId, viewStartTimestampMillis from PlaybackSnapView')}
    out = []
    seen = set()
    for rel in (SDB, SDB + '-wal'):
        p = os.path.join(root, *rel.split('/'))
        if not os.path.isfile(p):
            continue
        buf = open(p, 'rb').read()
        for m in _PSV_HDR.finditer(buf):
            try:
                rec = _sq_parse_record_at(buf, m.start(), 8)
            except Exception:
                rec = None
            if not rec:
                continue
            types, v, end = rec
            if types[2] < 13 or types[2] % 2 == 0 or types[6] % 2 == 0:
                continue
            if not (isinstance(v[3], int) and 1_300_000_000_000 < v[3] < 2_000_000_000_000):
                continue
            if not isinstance(v[2], str) or not re.fullmatch(r'[A-Za-z0-9_\-:]{20,80}', v[2]):
                continue
            k = (v[2], v[6], v[3])
            if k in live or k in seen:
                continue
            seen.add(k)
            out.append({'_source': '%s:%d' % (rel, m.start()), 'state': 'carved (not in live table)',
                        'type': v[1], 'type_name': PLAYBACK_TYPE.get(v[1]), 'snap_id': v[2], 'story_id': v[6],
                        'view_start': _iso_ms(v[3]), 'view_start_ms': v[3], 'view_duration_ms': v[4],
                        'snap_expiration': _iso_ms(v[5]), 'fully_viewed': v[7]})
    out.sort(key=lambda d: d['view_start_ms'])
    return out


_SIS_TS = ['lastFavoriteTimestampSecs', 'lastUnfavoriteTimestampSecs', 'lastHideTimestampSecs',
           'shortViewsScoreTimestampSecs', 'longViewsScoreTimestampSecs', 'shortImpressionScoreTimestampSecs',
           'longImpressionsScoreTimestampSecs', 'lastUpdatedTimestampSecs', 'lastBoostTimestampSecs',
           'lastUnboostTimestampSecs', 'lastShareIntentTimestampSecs', 'lastSpotlightRepliesOpenTimestampSecs',
           'lastPublicProfileOpenTimestampSecs', 'lastReportIrrelevantTimestampSecs',
           'lastReportInappropriateTimestampSecs', 'lastSpotlightRepliesCloseTimestampSecs',
           'lastSpotlightReplySendTimestampSecs', 'lastSpotlightReplyCreateTimestampSecs']


def story_interactions(root):
    """StoryInteractionSignals (per-story engagement incl. favorite/hide/boost/share/report times)"""
    c = _connect(root, SDB)
    if not c or 'StoryInteractionSignals' not in _tables(c):
        return []
    out = []
    for r in c.execute('select * from StoryInteractionSignals order by lastUpdatedTimestampSecs'):
        d = _rowdict(r)
        d['_source'] = '%s:StoryInteractionSignals:%s' % (SDB, r['_id'])
        d['corpus_hint'] = CORPUS_HINT.get(r['corpus'])
        for k in _SIS_TS:
            if k in r.keys():
                d[k.replace('Secs', '') + '_iso'] = _iso_s(r[k])
        d['lastViewVersion_iso'] = _iso_ms(r['lastViewVersion'])
        out.append(d)
    return out


def story_preferences(root):
    c = _connect(root, SDB)
    if not c or 'StoryPreference' not in _tables(c):
        return []
    out = []
    for r in c.execute('select * from StoryPreference order by addedTimestampMs'):
        d = _rowdict(r)
        d['_source'] = '%s:StoryPreference:%s' % (SDB, r['_id'])
        d['added_iso'] = _iso_ms(r['addedTimestampMs'])
        out.append(d)
    return out


def spotlight_misc(root):
    """SnapBoostStatus (favorite/recommend/save), SpotlightRetainedCandidate, StoryCorpusSignals, LastFullSync"""
    c = _connect(root, SDB)
    if not c:
        return []
    t = _tables(c)
    out = []
    if 'SnapBoostStatus' in t:
        for r in c.execute('select * from SnapBoostStatus'):
            d = _rowdict(r)
            d.update({'_source': '%s:SnapBoostStatus:%s' % (SDB, r['_id']), 'artifact': 'SnapBoostStatus',
                      'favorited_iso': _iso_ms(r['isFavoritedUpdatedTimestampMs']),
                      'recommended_iso': _iso_ms(r['isRecommendedUpdatedTimestampMs']),
                      'saved_iso': _iso_ms(r['isSavedUpdatedTimestampMs'])})
            out.append(d)
    if 'SpotlightRetainedCandidate' in t:
        for r in c.execute('select * from SpotlightRetainedCandidate'):
            d = _rowdict(r)
            d.update({'_source': '%s:SpotlightRetainedCandidate:%s' % (SDB, r['_id']),
                      'artifact': 'SpotlightRetainedCandidate', 'retained_iso': _iso_ms(r['retainedAtMs']),
                      'expires_iso': _iso_ms(r['expiresAtMs'])})
            out.append(d)
    if 'StoryCorpusSignals' in t:
        for r in c.execute('select * from StoryCorpusSignals'):
            d = _rowdict(r)
            d.update({'_source': '%s:StoryCorpusSignals:%s' % (SDB, r['_id']), 'artifact': 'StoryCorpusSignals',
                      'corpus_hint': CORPUS_HINT.get(r['corpus'])})
            out.append(d)
    if 'LastFullSync' in t:
        for r in c.execute('select * from LastFullSync'):
            d = _rowdict(r)
            d.update({'_source': '%s:LastFullSync:%s' % (SDB, r['_id']), 'artifact': 'LastFullSync',
                      'timestamp_iso': _iso_ms(r['timestamp'])})
            out.append(d)
    return out


def discover_story_snaps(root):
    """DiscoverStorySnap cache (content offered/prefetched -- NOT proof of viewing; see discover_views)"""
    c = _connect(root, SDB)
    if not c or 'DiscoverStorySnap' not in _tables(c):
        return []
    viewed = {r[0] for r in c.execute('select snapId from PlaybackSnapView')} \
        if 'PlaybackSnapView' in _tables(c) else set()
    out = []
    for r in c.execute('select _id, storyId, rawSnapId, creationTimestampMs, expirationTimestampMs, title, '
                       'displayName, featureType, mediaType, mediaUrl, compositeStoryId, creatorUserId, venueId, '
                       'snapSource, timestamp, viewCount, shareCount, boostCount, description from DiscoverStorySnap'):
        d = _rowdict(r)
        d.update({'_source': '%s:DiscoverStorySnap:%s' % (SDB, r['_id']),
                  'created_iso': _iso_ms(r['creationTimestampMs']), 'cached_iso': _iso_ms(r['timestamp']),
                  'in_playback_history': r['rawSnapId'] in viewed})
        out.append(d)
    return out


def sqlite_freelist_stats(root, relpath=SDB):
    """Page size, page count and free pages from the header: how much of the file is deleted space."""
    p = os.path.join(root, *relpath.split('/'))
    if not os.path.isfile(p):
        return []
    with open(p, 'rb') as fh:
        h = fh.read(100)
    ps = struct.unpack('>H', h[16:18])[0]
    ps = 65536 if ps == 1 else ps
    return [{'_source': '%s:0' % relpath, 'page_size': ps, 'page_count': struct.unpack('>I', h[28:32])[0],
             'freelist_trunk': struct.unpack('>I', h[32:36])[0], 'freelist_pages': struct.unpack('>I', h[36:40])[0],
             'auto_vacuum_largest_root': struct.unpack('>I', h[52:56])[0], 'file_size': os.path.getsize(p)}]


# ----------------------------------------------------------------------------------------------------------
# 3/4. SNAP MAP  (files/mbgl-offline.db, databases/feature, shared_prefs)
# ----------------------------------------------------------------------------------------------------------
MBGL = 'files/mbgl-offline.db'


def map_tiles(root):
    """mbgl-offline.db `tiles` (base-map vector tiles) + snapzen-tailor overlay tiles stored in `resources`.
    Times: accessed/expires/modified are Unix SECONDS."""
    c = _connect(root, MBGL)
    if not c:
        return []
    out = []
    for r in c.execute('select id,url_template,pixel_ratio,z,x,y,expires,modified,etag,length(data) dl,'
                       'compressed,accessed,must_revalidate from tiles order by accessed'):
        try:
            bb = tile_bbox(r['z'], r['x'], r['y'])
            tpl = r['url_template'].split('?')[0]
        except (ValueError, TypeError, AttributeError, OverflowError):
            continue  # malformed row
        out.append({'_source': '%s:tiles:%s' % (MBGL, r['id']), 'table': 'tiles',
                    'url_template': tpl, 'z': r['z'], 'x': r['x'], 'y': r['y'],
                    **{k: round(v, 6) for k, v in bb.items()},
                    'center_lat': round((bb['north'] + bb['south']) / 2, 6),
                    'center_lon': round((bb['west'] + bb['east']) / 2, 6),
                    'accessed': _iso_s(r['accessed']), 'expires': _iso_s(r['expires']),
                    'modified': _iso_s(r['modified']), 'data_len': r['dl'], 'compressed': r['compressed']})
    rx = re.compile(r'/(\d+)/(\d+)/(\d+)/(\d+)\.(?:mvt|pbf|png)')
    for r in c.execute("select id,url,kind,expires,modified,accessed,length(data) dl from resources "
                       "where url like '%.mvt%' or url like '%/tiles/%' order by accessed"):
        m = rx.search(r['url'])
        if not m:
            continue
        z, x, y = int(m.group(2)), int(m.group(3)), int(m.group(4))
        try:
            bb = tile_bbox(z, x, y)
        except (ValueError, OverflowError):
            continue
        out.append({'_source': '%s:resources:%s' % (MBGL, r['id']), 'table': 'resources',
                    'url_template': r['url'].split('?')[0], 'z': z, 'x': x, 'y': y,
                    **{k: round(v, 6) for k, v in bb.items()},
                    'center_lat': round((bb['north'] + bb['south']) / 2, 6),
                    'center_lon': round((bb['west'] + bb['east']) / 2, 6),
                    'accessed': _iso_s(r['accessed']), 'expires': _iso_s(r['expires']),
                    'modified': _iso_s(r['modified']), 'data_len': r['dl'], 'kind': MAPBOX_KIND.get(r['kind'])})
    return out


def _decode_viewport_info(data):
    m = pb_decode(data) or []
    d = {}
    w = pb_get(m, [1])
    if w:
        e = pb_first(w[0], 1, 'v')
        t = pb_first(w[0], 2, '32')
        d['weather_condition'] = e[2] if e else None
        d['temperature_f'] = round(_f32(t[2]), 1) if t else None
    fx = pb_get(m, [2, 1])
    if fx:
        d['world_effect'] = pb_str(pb_first(fx[0], 1))
    tz = pb_get(m, [3])
    if tz:
        d['timezone'] = pb_str(pb_first(tz[0], 1))
        o = pb_first(tz[0], 2, 'v')
        d['utc_offset_s'] = _sint64(o[2]) if o else None
    loc = pb_get(m, [4])
    if loc:
        d['locality'] = pb_str(pb_first(loc[0], 1))
        lid = pb_get(loc[0], [2])
        d['locality_id'] = _uuid_from_2xfixed64(lid[0]) if lid else None
    return d


def map_viewports(root):
    """Snap Map viewport-info cache (`resources.cache_key` = 'viewport_info:<tileX>,<tileY>,<zoom>').
    Each row = a map camera position the user looked at (NOT device location)."""
    c = _connect(root, MBGL)
    if not c:
        return []
    out = []
    for r in c.execute("select id,cache_key,expires,accessed,data,compressed from resources "
                       "where cache_key like 'viewport_info:%' order by accessed"):
        try:
            x, y, z = [float(v) for v in r['cache_key'].split(':', 1)[1].split(',')]
            lat, lon = tilexy_to_latlon(x, y, z)   # validates x, y, z (finite, 0 <= z <= 30)
        except Exception:
            continue
        data = r['data'] or b''
        if r['compressed']:
            try:
                data = _inflate(data)
            except _TooBig:
                continue  # decompression bomb: skip the row
            except Exception:
                pass
        d = {'_source': '%s:resources:%s' % (MBGL, r['id']), 'tile_x': x, 'tile_y': y, 'zoom': int(z),
             'center_lat': round(lat, 6), 'center_lon': round(lon, 6),
             'accessed': _iso_s(r['accessed']), 'expires': _iso_s(r['expires']),
             'fetched_estimate': _iso_s(r['expires'] - 86400) if r['expires'] else None}
        d.update(_decode_viewport_info(data))
        out.append(d)
    return out


def map_place_profiles(root):
    """places/getPlacesProfile responses cached by the map (places the user opened on Snap Map)."""
    c = _connect(root, MBGL)
    if not c:
        return []
    out = []
    for r in c.execute("select id,cache_key,url,accessed,expires,data,compressed from resources "
                       "where url like '%getPlacesProfile%' or cache_key like 'place_service:%'"):
        data = r['data'] or b''
        if r['compressed']:
            try:
                data = _inflate(data)
            except _TooBig:
                continue  # decompression bomb: skip the row
            except Exception:
                pass
        m = pb_decode(data) or []
        p = pb_get(m, [1, 1])
        name = cat = None
        addr = []
        if p:
            name = pb_str(pb_first(p[0], 1))
            cat = pb_str(pb_first(p[0], 3))
            a = pb_get(p[0], [4])
            if a:
                addr = [pb_str(e) for e in a[0] if e[1] in ('b', 'm')]
        pts = _scan_pb_latlon(data)
        lat = sum(x[0] for x in pts) / len(pts) if pts else None
        lon = sum(x[1] for x in pts) / len(pts) if pts else None
        out.append({'_source': '%s:resources:%s' % (MBGL, r['id']),
                    'place_id': r['cache_key'].rsplit(':', 1)[-1] if r['cache_key'] else None,
                    'name': name, 'category': cat, 'address': ', '.join(x for x in addr if x),
                    'lat': round(lat, 6) if lat is not None else None,
                    'lon': round(lon, 6) if lon is not None else None, 'geometry_points': len(pts),
                    'accessed': _iso_s(r['accessed']), 'expires': _iso_s(r['expires'])})
    return out


_TAG1 = bytes([(f << 3) | 1 for f in range(1, 16)])
_PAIR = re.compile(b'([' + re.escape(_TAG1) + b'])(.{7}[\x3f\x40\xbf\xc0])([' + re.escape(_TAG1) + b'])(.{7}[\x3f\x40\xbf\xc0])', re.S)


def _scan_pb_latlon(b):
    pts = []
    for m in _PAIR.finditer(b):
        if (m.group(3)[0] >> 3) != (m.group(1)[0] >> 3) + 1:
            continue
        la = struct.unpack('<d', m.group(2))[0]
        lo = struct.unpack('<d', m.group(4))[0]
        if 1 <= abs(la) <= 85 and 1 <= abs(lo) <= 180:
            pts.append((la, lo, m.start()))
    return pts


FEATURE = 'databases/feature'


def _slp_row(r, src):
    keys = r.keys()
    aud = r['audience']
    wl = [x for x in (r['whitelistFriendIds'] or '').split(',') if x]
    bl = [x for x in (r['blacklistFriendIds'] or '').split(',') if x]
    exp_client = r['ghostModeExpirationInClientTime'] if 'ghostModeExpirationInClientTime' in keys else None
    return {'_source': src, 'artifact': 'ShareLocationPreferences', 'sync_status': r['syncStatus'],
            'version': r['version'], 'version_iso': _iso_ms(r['version']),
            'ghost_mode_enabled': r['ghostModeEnabled'], 'ghost_mode_expiration': _iso_ms(r['ghostModeExpiration']),
            'ghost_mode_expiration_client': _iso_ms(exp_client),
            'ghost_mode_duration_ms': r['ghostModeDuration'] if 'ghostModeDuration' in keys else None,
            'ghost_mode_indefinite': bool(r['ghostModeEnabled']) and (exp_client in (0, None)),
            'background_sharing_enabled': r['backgroundSharingEnabled'], 'share_usage_data': r['shareUsageData'],
            'audience': aud, 'whitelist_friend_ids': wl, 'whitelist_count': len(wl),
            'blacklist_friend_ids': bl, 'blacklist_count': len(bl),
            'is_onboarded': r['isOnboarded'] if 'isOnboarded' in keys else None,
            'live_sessions': r['liveSessions'] if 'liveSessions' in keys else None,
            'pause_all_live_sessions': r['pauseAllLiveSessions'] if 'pauseAllLiveSessions' in keys else None,
            'onboarded_to_simplified': r['onboardedToSimplified'] if 'onboardedToSimplified' in keys else None}


def location_settings(root):
    """Location-sharing settings: ShareLocationPreferences (+WAL history), LocationMutedFriends, MapBestFriend,
    MapWidgetPinnedFriend (feature DB), MapExploreReadStatus (main.db), UserLocationPermission.xml"""
    out = []
    c = _connect(root, FEATURE)
    seen = set()
    if c:
        t = _tables(c)
        if 'ShareLocationPreferences' in t:
            def key(v):
                return (v['version'], v['ghostModeEnabled'], v['audience'], v['whitelistFriendIds'],
                        v['ghostModeExpirationInClientTime'], v['ghostModeDuration'])
            for r in c.execute('select * from ShareLocationPreferences'):
                d = _slp_row(r, '%s:ShareLocationPreferences:%s' % (FEATURE, r['_id']))
                d['state'] = 'current'
                seen.add(key(r))
                out.append(d)
            for commit_no, frame, r in _wal_query_history(root, FEATURE, 'select * from ShareLocationPreferences'):
                if key(r) in seen:
                    continue
                seen.add(key(r))
                d = _slp_row(r, '%s-wal:commit%d(frame%d):ShareLocationPreferences:%s' % (FEATURE, commit_no, frame, r['_id']))
                d['state'] = 'historic (WAL commit)'
                out.append(d)
            # carve older versions from unallocated/freelist space of the db file and from all WAL frames
            for rel in (FEATURE, FEATURE + '-wal'):
                p = os.path.join(root, *rel.split('/'))
                if not os.path.isfile(p):
                    continue
                for off, vals in carve_share_location_prefs(open(p, 'rb').read()):
                    if key(vals) in seen:
                        continue
                    seen.add(key(vals))
                    d = _slp_row(_DictRow(vals), '%s:%d' % (rel, off))
                    d['state'] = 'carved (deleted/older record version)'
                    out.append(d)
        if 'LocationMutedFriends' in t:
            for r in c.execute('select * from LocationMutedFriends'):
                d = _rowdict(r)
                d.update({'_source': '%s:LocationMutedFriends:%s' % (FEATURE, r['_id']), 'artifact': 'LocationMutedFriends'})
                out.append(d)
        for tb in ('MapBestFriend', 'MapWidgetPinnedFriend'):
            if tb in t:
                for r in c.execute('select * from %s' % tb):
                    d = _rowdict(r)
                    d.update({'_source': '%s:%s:%s' % (FEATURE, tb, r['_id']), 'artifact': tb})
                    out.append(d)
    m = _connect(root, MAIN)
    if m and 'MapExploreReadStatus' in _tables(m):
        for r in m.execute('select * from MapExploreReadStatus'):
            d = _rowdict(r)
            d.update({'_source': '%s:MapExploreReadStatus:%s' % (MAIN, r['_id']), 'artifact': 'MapExploreReadStatus',
                      'last_read_iso': _iso_ms(r['lastReadTimestamp'])})
            out.append(d)
    for pref in ('shared_prefs/UserLocationPermission.xml', 'shared_prefs/MapboxSharedPreferences.xml'):
        p = os.path.join(root, *pref.split('/'))
        if os.path.isfile(p):
            try:
                for el in ET.parse(p).getroot():
                    out.append({'_source': '%s:%s' % (pref, el.get('name')), 'artifact': os.path.basename(pref),
                                'name': el.get('name'), 'value': el.text if el.text is not None else el.get('value')})
            except Exception:
                pass
    return out


# ----------------------------------------------------------------------------------------------------------
# LOCATIONS: every lat/lon found anywhere
# ----------------------------------------------------------------------------------------------------------
def _loc(src, lat, lon, ts, kind, subject, confidence, **extra):
    d = {'_source': src, 'lat': round(lat, 7), 'lon': round(lon, 7), 'timestamp': ts,
         'location_kind': kind, 'whose_location': subject, 'confidence': confidence}
    d.update(extra)
    return d


def mixer_location(root):
    rel = 'files/MixerLocationStore.proto'
    p = os.path.join(root, *rel.split('/'))
    if not os.path.isfile(p):
        return []
    m = pb_decode(open(p, 'rb').read()) or []
    la, lo, ac, tm = pb_first(m, 1, '64'), pb_first(m, 2, '64'), pb_first(m, 3, '64'), pb_first(m, 4, 'v')
    if not (la and lo):
        return []
    return [_loc('%s:0' % rel, _f64(la[2]), _f64(lo[2]), _iso_ms(tm[2]) if tm else None,
                 'device last-known location (android.location.Location: lat,lon,accuracy,time)', 'device owner',
                 'high', accuracy_m=_f64(ac[2]) if ac else None)]


def _creativetools_loc_rows(rows, src_fmt):
    out = []
    for tag, r in rows:
        m = pb_decode(r['data'] or b'') or []
        done = set()
        for ctx in pb_get(m, [4, 5, 2, 2, 1, 4, 5]):
            ll = pb_get(ctx, [3])
            if not ll:
                continue
            la, lo = pb_first(ll[0], 1, '64'), pb_first(ll[0], 2, '64')
            if not (la and lo) or (la[2], lo[2]) in done:
                continue
            done.add((la[2], lo[2]))
            tzm = pb_get(ctx, [10])
            off = pb_first(tzm[0], 1, 'v') if tzm else None
            out.append(_loc(src_fmt(tag, r), _f64(la[2]), _f64(lo[2]), _iso_ms(r['lastUpdatedTimestamp']),
                            'device location sent in creative-tools feed request (FeedTree.data 4.5.2.2.1.4.5.3)',
                            'device owner', 'medium-high',
                            request_context=r['requestContext'], country=pb_str(pb_first(ctx, 2)),
                            utc_offset_min=_sint64(off[2]) if off else None))
    return out


def creativetools_locations(root):
    rel = 'databases/creativetools.platform.db'
    out = []
    c = _connect(root, rel)
    if c and 'FeedTree' in _tables(c):
        out += _creativetools_loc_rows([(None, r) for r in c.execute('select rowid as _rid,* from FeedTree')],
                                       lambda t, r: '%s:FeedTree:%s' % (rel, r['_rid']))
    seen = {(round(x['lat'], 6), round(x['lon'], 6), x['timestamp']) for x in out}
    hist = _wal_query_history(root, rel, 'select rowid as _rid,* from FeedTree')
    for d in _creativetools_loc_rows([((cn, fr), r) for cn, fr, r in hist],
                                     lambda t, r: '%s-wal:commit%d(frame%d):FeedTree:%s' % (rel, t[0], t[1], r['_rid'])):
        k = (round(d['lat'], 6), round(d['lon'], 6), d['timestamp'])
        if k in seen:
            continue
        seen.add(k)
        d['state'] = 'historic (WAL commit)'
        out.append(d)
    return out


ARROYO = 'databases/arroyo.db'


def _snap_loc_from_msg(msg):
    """received-snap metadata: message_content 4.4.11.25 {1: altitude m?, 2: accuracy m?, 3: lat, 4: lon};
    4.4.11.17.6 = capture/creation time (ms)"""
    res = []
    for sub in pb_get(msg, [4, 4, 11]):
        for g in pb_get(sub, [25]):
            v = {e[0]: _f64(e[2]) for e in g if e[1] == '64'}
            if 3 in v and 4 in v and (v[3] or v[4]):
                cap = None
                for t in pb_get(sub, [17]):
                    e = pb_first(t, 6, 'v')
                    if e:
                        cap = e[2]
                res.append((v[3], v[4], v.get(1), v.get(2), cap))
    return res


def snap_capture_locations(root):
    """Sender capture location embedded in received snaps (arroyo.db conversation_message, content_type 0)."""
    c = _connect(root, ARROYO)
    if not c or 'conversation_message' not in _tables(c):
        return []
    out = []
    for r in c.execute('select rowid as _rid, client_conversation_id, server_message_id, creation_timestamp, '
                       'sender_id, content_type, message_content from conversation_message'):
        mc = r['message_content']
        if not mc or b'\xca\x01' not in mc:
            continue
        m = pb_decode(mc)
        for la, lo, alt, acc, cap in _snap_loc_from_msg(m):
            out.append(_loc('%s:conversation_message:%s' % (ARROYO, r['_rid']), la, lo,
                            _iso_ms(cap) or _iso_ms(r['creation_timestamp']),
                            'snap capture location in received snap metadata (msg 4.4.11.25.3/.4)',
                            'snap sender (%s)' % r['sender_id'], 'high (location) / sender attribution DATA-ONLY',
                            altitude_m=round(alt, 1) if alt is not None else None,
                            accuracy_m_hypothesis=round(acc, 1) if acc is not None else None,
                            conversation_id=r['client_conversation_id'], server_message_id=r['server_message_id'],
                            sender_id=r['sender_id'], message_created=_iso_ms(r['creation_timestamp']),
                            content_type=r['content_type']))
    return out


_SUB25 = re.compile(rb'\xca\x01([\x12-\x24])\x09', re.S)


def carved_snap_capture_locations(root, known=None):
    """Raw carve of the 4.4.11.25 location sub-message from arroyo.db + arroyo.db-wal (all frames, incl. freelist
    and stale WAL frames). Returns only points not already produced by snap_capture_locations()."""
    known = known if known is not None else {(round(x['lat'], 6), round(x['lon'], 6)) for x in snap_capture_locations(root)}
    out = []
    seen = set(known)
    for rel in (ARROYO, ARROYO + '-wal'):
        p = os.path.join(root, *rel.split('/'))
        if not os.path.isfile(p):
            continue
        b = open(p, 'rb').read()
        for m in _SUB25.finditer(b):
            ln = m.group(1)[0]
            sub = pb_decode(b[m.end() - 1:m.end() - 1 + ln])
            if not sub:
                continue
            v = {e[0]: _f64(e[2]) for e in sub if e[1] == '64'}
            if 3 not in v or 4 not in v or not (1 <= abs(v[3]) <= 85 and 1 <= abs(v[4]) <= 180):
                continue
            k = (round(v[3], 6), round(v[4], 6))
            if k in seen:
                continue
            seen.add(k)
            # look back for field 17 {6: ts} (tag 0x8a 0x01) within 200 bytes
            ts = None
            win = b[max(0, m.start() - 200):m.start()]
            j = win.rfind(b'\x8a\x01')
            if j >= 0:
                s17 = pb_decode(win[j + 3:j + 3 + win[j + 2]]) if j + 2 < len(win) else None
                e = pb_first(s17, 6, 'v') if s17 else None
                ts = _iso_ms(e[2]) if e else None
            out.append(_loc('%s:%d' % (rel, m.start()), v[3], v[4], ts,
                            'snap capture location (carved; freelist / old WAL frame)', 'snap sender (unknown)',
                            'medium (carved)', altitude_m=round(v.get(1, 0), 1)))
    return out


def memories_locations(root):
    rel = 'databases/memories.db'
    c = _connect(root, rel)
    if not c or 'memories_snap' not in _tables(c):
        return []
    out = []
    for r in c.execute('select rowid as _rid, _id, media_id, create_time, snap_capture_time, time_zone_id, '
                       'latitude, longitude from memories_snap where latitude is not null and longitude is not null '
                       'and (latitude != 0 or longitude != 0)'):
        out.append(_loc('%s:memories_snap:%s' % (rel, r['_rid']), r['latitude'], r['longitude'],
                        _iso_ms(r['snap_capture_time'] or r['create_time']),
                        'Memories snap capture location', 'device owner (saved snap)', 'high',
                        memory_id=r['_id'], media_id=r['media_id'], time_zone=r['time_zone_id']))
    return out


def _media_package_points(rows, src_fmt, state):
    out = []
    for r in rows:
        try:
            raw = r['data']
            j = json.loads(raw if isinstance(raw, str) else bytes(raw).decode('utf-8', 'replace'))
        except (TypeError, ValueError, RecursionError):
            continue
        m = j.get('media') if isinstance(j, dict) else None
        loc = (m or {}).get('capture_location') or {}
        lat, lon = loc.get('lat'), loc.get('lon')
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)) or (lat == 0 and lon == 0):
            continue
        ts = loc.get('timestamp') or (m or {}).get('capture_timestamp') or r['created_timestamp']
        d = _loc(src_fmt % r['_rid'], lat, lon, _iso_ms(ts), 'camera capture location (media package)',
                 'device owner (own capture)', 'high', accuracy_m=loc.get('horizontal_accuracy'), altitude_m=loc.get('altitude'))
        d['state'] = state
        out.append(d)
    return out


def media_package_locations(root):
    """The owner's own camera captures: databases/media_packages media_package.data (JSON) media.capture_location
    {lat, lon, altitude, horizontal_accuracy, timestamp}. The app removes a package once the snap is sent, so most
    positions survive only in the main database file as it stood before the write-ahead log removed them: that
    version is read too (read-only, immutable) and labelled an earlier version."""
    rel = 'databases/media_packages'
    out, seen = [], set()
    c = _connect(root, rel)
    if c and 'media_package' in _tables(c):
        out += _media_package_points(c.execute('select rowid as _rid, data, created_timestamp from media_package'),
                                     rel + ':media_package:%s', 'current')
    seen = {(x['lat'], x['lon'], x['timestamp']) for x in out}
    path = os.path.join(root, *rel.split('/'))
    if os.path.isfile(path):
        try:
            m = sqlite3.connect('file:%s?mode=ro&immutable=1' % urllib.parse.quote(os.path.abspath(path).replace('\\', '/')), uri=True)
            m.row_factory = sqlite3.Row
            for d in _media_package_points(m.execute('select rowid as _rid, data, created_timestamp from media_package'),
                                           rel + ' (main file, before the WAL):media_package:%s',
                                           'earlier version (main database file; removed or rewritten in the write-ahead log)'):
                k = (d['lat'], d['lon'], d['timestamp'])
                if k not in seen:
                    seen.add(k)
                    out.append(d)
            m.close()
        except sqlite3.Error:
            pass
    return out


LOCATION_ERRORS = []   # "<source>: <error>" for every source locations() had to skip on the last call


def locations(root):
    """Every lat/lon point found, with source + timestamp + confidence.
    Each source is guarded separately: one failing source is recorded in LOCATION_ERRORS (and logged) and the
    points from the other sources are kept."""
    out = []
    del LOCATION_ERRORS[:]

    def guard(name, fn):
        try:
            return fn()
        except Exception as e:   # includes RecursionError / OverflowError / MemoryError-free parse failures
            LOCATION_ERRORS.append('%s: %s: %s' % (name, type(e).__name__, e))
            logging.getLogger(__name__).warning('locations: source %s failed: %r', name, e)
            return []

    out += guard('mixer_location', lambda: mixer_location(root))
    out += guard('creativetools_locations', lambda: creativetools_locations(root))
    sc = guard('snap_capture_locations', lambda: snap_capture_locations(root))
    out += sc
    out += guard('carved_snap_capture_locations', lambda: carved_snap_capture_locations(
        root, {(round(x['lat'], 6), round(x['lon'], 6)) for x in sc}))

    def viewports():
        res = []
        for v in map_viewports(root):
            if v['zoom'] >= 5:  # world-level views carry no geographic meaning
                res.append(_loc(v['_source'], v['center_lat'], v['center_lon'], v['accessed'],
                                'Snap Map viewport centre (area viewed on map, NOT device position)',
                                'map view', 'n/a (viewed area)', zoom=v['zoom'], locality=v.get('locality'),
                                timezone=v.get('timezone')))
        return res

    def places():
        res = []
        for p in map_place_profiles(root):
            if p['lat'] is not None:
                res.append(_loc(p['_source'], p['lat'], p['lon'], p['accessed'],
                                'place profile opened on Snap Map', 'place viewed', 'n/a (viewed place)', name=p['name']))
        return res

    out += guard('map_viewports', viewports)
    out += guard('map_place_profiles', places)
    out += guard('memories_locations', lambda: memories_locations(root))
    out += guard('media_package_locations', lambda: media_package_locations(root))
    return out


# ----------------------------------------------------------------------------------------------------------
ALL = [stories, story_snaps, my_story_snaps, story_notes, snaps, story_post_targets, public_user_story_views,
       discover_views, carved_discover_views, story_interactions, story_preferences, spotlight_misc, discover_story_snaps,
       sqlite_freelist_stats, map_tiles, map_viewports, map_place_profiles, location_settings, locations]


def run_all(root):
    res = {}
    for fn in ALL:
        try:
            res[fn.__name__] = fn(root)
        except Exception as e:  # keep going; report
            res[fn.__name__] = [{'_source': 'ERROR', 'error': repr(e)}]
    return res


if __name__ == '__main__':
    root = sys.argv[1] if len(sys.argv) > 1 else sys.exit('usage: python -m snapinsight.parsers.ext.<module> <com.snapchat.android folder>')
    OWNER_ID = sys.argv[2] if len(sys.argv) > 2 else None
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    res = run_all(root)
    for name, rows in res.items():
        print('=' * 100)
        print('%s: %d rows' % (name, len(rows)))
        for r in rows[:2]:
            s = json.dumps(r, ensure_ascii=False, default=str)
            print('   ', s[:700] + (' ...' if len(s) > 700 else ''))
    if '--json' in sys.argv:
        out = sys.argv[sys.argv.index('--json') + 1]
        with open(out, 'w', encoding='utf-8') as fh:
            json.dump(res, fh, ensure_ascii=False, default=str, indent=1)
