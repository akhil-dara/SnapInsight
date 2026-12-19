#!/usr/bin/env python3
"""
device_telemetry_extract.py - Snapchat Android (14.36.x) device telemetry / usage / settings extractors.

Scope: notifications, RTUS cache, Blizzard analytics queue, startup journal, conversation "turn" events,
send-to timestamps, settings (shared_prefs + core.db Preferences + misc), permissions, memories search
index, lens usage, camera-roll "screenshop" scan, WebView cookies/profiles, scheduled jobs, uploads,
misc identifier/telemetry files.

Every function takes `root` = path to a com.snapchat.android folder (or a scratch tree laid out the same)
and returns list[dict]; every dict carries `_source` ('relpath:table:rowid' or 'relpath:offset/key').
SQLite DBs are ALWAYS copied (db + -wal + -shm + -journal) to a temp dir before opening, so the
source tree is never modified.

Only stdlib is used. A schema-less protobuf decoder is embedded. Blizzard event-id -> name / field-number
-> field-name / enum tables are embedded at the bottom (generated from the decompiled APK: classes
extending defpackage.t491, `int e()` = payload id, `g(Map)` = field names, `a(Map)` = RTUS field map).
"""
import os, sys, json, sqlite3, shutil, tempfile, struct, base64, uuid, datetime, re, hashlib, collections
import xml.etree.ElementTree as ET

# ----------------------------------------------------------------------------------------------
# generic helpers
# ----------------------------------------------------------------------------------------------
UTC = datetime.timezone.utc


def iso_ms(v):
    try:
        v = int(v)
        if v <= 0:
            return None
        return datetime.datetime.fromtimestamp(v / 1000.0, UTC).isoformat()
    except Exception:
        return None


def iso_s(v):
    try:
        v = float(v)
        if v <= 0:
            return None
        return datetime.datetime.fromtimestamp(v, UTC).isoformat()
    except Exception:
        return None


def iso_webkit(v):
    try:
        v = int(v)
        if v <= 0:
            return None
        return (datetime.datetime(1601, 1, 1, tzinfo=UTC) + datetime.timedelta(microseconds=v)).isoformat()
    except Exception:
        return None


def guess_epoch(v):
    """Return (iso, unit) if an int looks like an epoch in ms or s between 2011 and 2040, else (None, None)."""
    try:
        v = int(v)
    except Exception:
        return None, None
    if 1.3e12 <= v <= 2.2e12:
        return iso_ms(v), 'ms'
    if 1.3e9 <= v <= 2.2e9:
        return iso_s(v), 's'
    return None, None


def mask(v):
    if v is None:
        return None
    s = v if isinstance(v, (str, bytes)) else str(v)
    b = s.encode('utf-8', 'replace') if isinstance(s, str) else s
    return '<masked len=%d sha256=%s>' % (len(b), hashlib.sha256(b).hexdigest()[:12])


def _p(root, rel):
    return os.path.join(root, *rel.split('/'))


class TempDB:
    """Copy a SQLite db (+ -wal/-shm/-journal) to a temp dir and open the copy read/write (never the source)."""

    def __init__(self, root, rel):
        self.root, self.rel = root, rel
        self.tmp = None
        self.conn = None

    def __enter__(self):
        src = _p(self.root, self.rel)
        if not os.path.isfile(src):
            return None
        self.tmp = tempfile.mkdtemp(prefix='sc_dt_')
        dst = os.path.join(self.tmp, 'db')
        shutil.copy2(src, dst)
        for suf in ('-wal', '-shm', '-journal'):
            if os.path.isfile(src + suf):
                shutil.copy2(src + suf, dst + suf)
        self.conn = sqlite3.connect(dst)
        self.conn.text_factory = lambda b: b.decode('utf-8', 'replace')
        return self.conn

    def __exit__(self, *a):
        try:
            if self.conn:
                self.conn.close()
        finally:
            if self.tmp:
                shutil.rmtree(self.tmp, ignore_errors=True)


def table_exists(conn, name):
    return conn.execute("select 1 from sqlite_master where type in ('table','view') and name=?", (name,)).fetchone() is not None


def rows_as_dicts(conn, sql, args=()):
    cur = conn.execute(sql, args)
    cols = [d[0] for d in cur.description]
    for r in cur:
        yield dict(zip(cols, r))


def find_user_ids(root):
    """User-id scoped folders (databases/<uuid>, files/*/sqlite/<uuid>)."""
    ids = set()
    pat = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
    d = _p(root, 'databases')
    if os.path.isdir(d):
        ids.update(x for x in os.listdir(d) if pat.match(x))
    for base in ('files/valdi_cache/sqlite', 'files/composer_cache/sqlite'):
        d = _p(root, base)
        if os.path.isdir(d):
            ids.update(x for x in os.listdir(d) if pat.match(x))
    return sorted(ids)


# ----------------------------------------------------------------------------------------------
# schema-less protobuf decoder (from scratch/pb.py, extended)
# ----------------------------------------------------------------------------------------------
MAX_FILE_BYTES = 64 * 1024 * 1024   # evidence files larger than this are truncated when read
MAX_PB_FIELDS = 200000              # max fields pb_decode will build for one top-level message


def _read_file(p, limit=None):
    """Read an evidence file, truncating (with a stderr note) at MAX_FILE_BYTES."""
    limit = MAX_FILE_BYTES if limit is None else limit
    with open(p, 'rb') as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        sys.stderr.write('device_telemetry: %s larger than %d bytes, truncated\n' % (p, limit))
        data = data[:limit]
    return data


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
        if s > 63:
            raise ValueError('varint too long')


def pb_decode(b, depth=0, maxdepth=8, _budget=None):
    """-> list of (field_no, 'v'|'32'|'64'|'b'|'m', value[, raw_bytes]) or None if not a valid message.

    A shared field budget (MAX_PB_FIELDS across nesting) bounds memory/work; exceeding it -> None."""
    if _budget is None:
        _budget = [MAX_PB_FIELDS]
    out = []
    i = 0
    try:
        while i < len(b):
            _budget[0] -= 1
            if _budget[0] < 0:
                return None
            key, i = _varint(b, i)
            f = key >> 3
            wt = key & 7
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
                l, i = _varint(b, i)
                d = b[i:i + l]
                i += l
                if i > len(b):
                    return None
                sub = pb_decode(d, depth + 1, maxdepth, _budget) if depth < maxdepth and l > 0 else None
                if sub:
                    out.append((f, 'm', sub, d))
                else:
                    out.append((f, 'b', d))
            else:
                return None
        return out
    except Exception:
        return None


def pb_get(msg, path):
    """path like '1.1.2.1' -> list of matching entries (tuples)."""
    if msg is None:
        return []
    parts = [int(x) for x in str(path).split('.')]
    cur = [('root', 'm', msg, b'')]
    for p in parts:
        nxt = []
        for e in cur:
            if e[1] != 'm':
                continue
            nxt.extend(x for x in e[2] if x[0] == p)
        cur = nxt
    return cur


def pb_bytes(e):
    return e[3] if e[1] == 'm' else (e[2] if e[1] == 'b' else None)


def pb_str(e):
    b = pb_bytes(e)
    if b is None:
        return None
    try:
        s = b.decode('utf-8')
        if s and all(ch.isprintable() or ch in '\r\n\t' for ch in s):
            return s
    except Exception:
        pass
    return None


def pb_first_str(msg, path):
    for e in pb_get(msg, path):
        s = pb_str(e)
        if s is not None:
            return s
    return None


def pb_first_int(msg, path):
    for e in pb_get(msg, path):
        if e[1] in ('v', '32', '64'):
            return e[2]
    return None


def pb_uuid16(msg, path):
    for e in pb_get(msg, path):
        b = pb_bytes(e)
        if b is not None and len(b) == 16:
            return str(uuid.UUID(bytes=b))
    return None


def pb_all_strings(msg, out=None):
    if out is None:
        out = []
    for e in msg or []:
        if e[1] == 'm':
            s = pb_str(e)
            if s is not None and len(s) >= 3 and not any(ord(c) < 32 for c in s):
                out.append(s)
            pb_all_strings(e[2], out)
        elif e[1] == 'b':
            s = pb_str(e)
            if s is not None:
                out.append(s)
    return out


def f64(v):
    return struct.unpack('<d', struct.pack('<Q', v))[0]


def f32(v):
    return struct.unpack('<f', struct.pack('<I', v))[0]


# ----------------------------------------------------------------------------------------------
# 1. Notifications  (client_notifications.db Notifications + main.db DisplayedNotification)
# ----------------------------------------------------------------------------------------------
NOTIFICATION_SOURCE = ['MAINAPPPROVIDER', 'EXTENSIONPROVIDER', 'DUPLEX', 'MAINAPPRECOVERY', 'REDRIVE', 'REMINDER']
# com/snapchat/client/notifications/NotificationSource.java (djinni, ordinal order) - VERIFIED vs json client_side_receive_source


def _decode_sdn(b64):
    """sdn_data = base64 protobuf. Layout (DATA-ONLY, consistent across 9 types):
       1.1.2.1 title (usually sender display name), 1.1.2.2 body (rendered, may include emoji),
       1.1.3.1/1.1.3.2 = alternative (non-emoji) title/body, 1.1.4 accent colour,
       2.1.1 = conversation id (16-byte UUID), 3.8.3.1 = arroyo server message id (snap/chat),
       3.2.1.2/3.2.1.3 = memories flashback title/subtitle, 4.1.1 = subject user id, 4.1.2 = subject display name."""
    out = {}
    try:
        msg = pb_decode(base64.b64decode(b64))
    except Exception:
        msg = None
    if not msg:
        return out
    out['title'] = pb_first_str(msg, '1.1.2.1') or pb_first_str(msg, '1.1.3.1')
    out['body'] = pb_first_str(msg, '1.1.2.2') or pb_first_str(msg, '1.1.3.2')
    out['conversation_id_pb'] = pb_uuid16(msg, '2.1.1')
    mid = pb_first_int(msg, '3.8.3.1')
    out['message_id_pb'] = mid
    fb_t = pb_first_str(msg, '3.2.1.2')
    if fb_t:
        out['memory_title'] = fb_t
        out['memory_subtitle'] = pb_first_str(msg, '3.2.1.3')
    out['subject_user_id'] = pb_first_str(msg, '4.1.1')
    out['subject_display_name'] = pb_first_str(msg, '4.1.2')
    links = sorted({s for s in pb_all_strings(msg) if s.startswith(('snapchat://', 'https://link.snapchat.com'))})
    out['deeplinks'] = links
    return out


def extract_notifications(root):
    out = []
    displayed = {}
    with TempDB(root, 'databases/main.db') as m:
        if m is not None and table_exists(m, 'DisplayedNotification'):
            for r in rows_as_dicts(m, 'select _id,notificationId,type,timestamp,category from DisplayedNotification'):
                displayed[r['notificationId']] = r
    arroyo_ids = None
    with TempDB(root, 'databases/arroyo.db') as a:
        if a is not None and table_exists(a, 'conversation_message'):
            arroyo_ids = set((c, s) for c, s in a.execute(
                'select client_conversation_id, server_message_id from conversation_message'))
    seen = set()
    with TempDB(root, 'databases/client_notifications.db') as c:
        if c is not None and table_exists(c, 'Notifications'):
            for r in rows_as_dicts(c, 'select rowid as _rowid,* from Notifications order by timestamp'):
                try:
                    j = json.loads(r['json'] or '{}')
                except Exception:
                    j = {}
                try:
                    dt = json.loads(j.get('dt_data') or '{}')
                except Exception:
                    dt = {}
                sdn = _decode_sdn(j['sdn_data']) if j.get('sdn_data') else {}
                conv = j.get('arroyo_convo_id') or r.get('groupingConversationId')
                msgid = j.get('arroyo_message_id')
                in_arroyo = None
                if arroyo_ids is not None and msgid and conv:
                    try:
                        in_arroyo = (conv, int(msgid)) in arroyo_ids
                    except ValueError:
                        in_arroyo = None
                d = displayed.get(r['notificationId'])
                seen.add(r['notificationId'])
                src = r['source']
                out.append({
                    'notification_id': r['notificationId'],
                    'type': r['type'],
                    'pns_type': dt.get('dt_pns_type'),
                    'sender_origin': dt.get('dt_sender_origin'),
                    'growth_type': dt.get('dt_g_type'),
                    'server_sent_ts': iso_ms(r['timestamp']),
                    'received_ts': iso_ms(r['receiveTimestampMs']),
                    'announced_ts': iso_ms(r['latestAnnounceTimestampMs']),
                    'displayed_ts': iso_ms(d['timestamp']) if d else None,
                    'displayed_category_raw': d['category'] if d else None,
                    'category_raw': r['category'], 'state_raw': r['state'],
                    'source': NOTIFICATION_SOURCE[src] if isinstance(src, int) and 0 <= src < len(NOTIFICATION_SOURCE) else src,
                    'suppression_reason_raw': r.get('suppressionReason'),
                    'redrive_attempts': r['redriveAttemptCount'],
                    'conversation_id': conv,
                    'arroyo_message_id': msgid,
                    'message_present_in_arroyo': in_arroyo,
                    'title': sdn.get('title') or j.get('sender'),
                    'body': sdn.get('body') or (j.get('local_message') or None),
                    'subject_user_id': sdn.get('subject_user_id') or j.get('sender_userid'),
                    'subject_display_name': sdn.get('subject_display_name') or j.get('sender'),
                    'memory_title': sdn.get('memory_title'), 'memory_subtitle': sdn.get('memory_subtitle'),
                    'deeplinks': ';'.join(sdn.get('deeplinks') or []),
                    'payload_encrypted': 'sealed_envelope' in j,
                    'cold_start': j.get('client_side_is_cold_start'),
                    'n_key': j.get('n_key'),
                    'push_session_id': dt.get('sessionId'),
                    '_source': 'databases/client_notifications.db:Notifications:%s' % r['_rowid'],
                    '_source_displayed': ('databases/main.db:DisplayedNotification:%s' % d['_id']) if d else None,
                })
    for nid, d in displayed.items():  # displayed-only rows (payload already purged from client_notifications)
        if nid in seen:
            continue
        out.append({'notification_id': nid, 'type': d['type'], 'displayed_ts': iso_ms(d['timestamp']),
                    'displayed_category_raw': d['category'],
                    '_source': 'databases/main.db:DisplayedNotification:%s' % d['_id']})
    return out


# ----------------------------------------------------------------------------------------------
# 2. RTUS cache (databases/rtus.db RtusEvent)
# ----------------------------------------------------------------------------------------------
# RtusProduct = defpackage.kwr0 (obfuscated enum; ctor (uniqueCode, teamOrdinal)); productUniqueCode = kwr0.b.
# Names below: VERIFIED where a default product config in defpackage.bj90 names it and its field allow-list
# matches the stored payloads; feed mapping from defpackage.owr0.a(ssq feedType).
RTUS_PRODUCTS = {
    0: 'kwr0.c (fallback/unknown feed)', 1: 'kwr0.t CONTENT feed-ranking (default variant)',
    2: 'kwr0.I CONTENT DISCOVER feed', 3: 'kwr0.X CONTENT', 4: 'kwr0.Y CONTENT feed variant 258',
    5: 'kwr0.Z CONTENT feed variant 261', 6: 'LENS_RANKING (kwr0.l0)', 7: 'FRIEND_STORY (kwr0.m0)',
    8: 'kwr0.n0 CONTENT feed variant 263', 9: 'kwr0.o0 CONTENT MIXED_CAROUSEL feed', 10: 'SEND_TO (kwr0.p0)'}


def blizzard_decode_payload(pid, payload, rtus=False):
    """Decode a Blizzard event payload (RTUS protoPayload or queue event body) into {field_name: value}."""
    msg = pb_decode(payload) if isinstance(payload, (bytes, bytearray)) else payload
    names = BLIZZARD_FIELDS.get(pid, {})
    erefs = EVENT_ENUM_REFS.get(pid, {})
    out = {}
    for e in msg or []:
        fno = e[0]
        if rtus and fno == 1:
            # field 1 of an RTUS payload is a packed presence/bitmask blob (DATA-ONLY, not decoded)
            continue
        key = names.get(fno, 'f%d' % fno)
        if e[1] == 'v':
            v = e[2]
            if key in erefs:
                lab = ENUM_TABLES.get(erefs[key], {}).get(v)
                v = '%s(%d)' % (lab, v) if lab else v
        elif e[1] == '64':
            d = f64(e[2])
            v = round(d, 4) if abs(d) < 1e15 and d == d else e[2]
        elif e[1] == '32':
            v = round(f32(e[2]), 4)
        else:
            s = pb_str(e)
            if s is not None and e[1] == 'b' or (s is not None and not any(ord(ch) < 32 for ch in s)):
                v = s
            else:
                b = pb_bytes(e)
                v = b.hex() if b is not None else None
        if key in out:
            if not isinstance(out[key], list):
                out[key] = [out[key]]
            out[key].append(v)
        else:
            out[key] = v
    return out


def extract_rtus_events(root):
    """One dict per unique eventId (rows are duplicated once per RTUS product that cached the event)."""
    ev = collections.OrderedDict()
    with TempDB(root, 'databases/rtus.db') as c:
        if c is None or not table_exists(c, 'RtusEvent'):
            return []
        for _id, eid, prod, team, ts, pid, blob in c.execute(
                'select _id,eventId,productUniqueCode,teamName,clientTsMillis,payloadId,protoPayload from RtusEvent order by clientTsMillis,_id'):
            e = ev.get(eid)
            if e is None:
                e = ev[eid] = {'ts': ts, 'pid': pid, 'products': [], 'teams': set(), 'rowids': [], 'payload': blob}
            e['products'].append(prod)
            e['teams'].add(team)
            e['rowids'].append(_id)
            if len(blob) > len(e['payload']):
                e['payload'] = blob  # products keep different field allow-lists; keep the richest copy
    out = []
    for eid, e in ev.items():
        parts = eid.split('~')
        fields = blizzard_decode_payload(e['pid'], e['payload'], rtus=True)
        out.append({
            'ts': iso_ms(e['ts']), 'ts_ms': e['ts'],
            'event': BLIZZARD_EVENT_NAMES.get(e['pid'], 'payload_%s' % e['pid']), 'payload_id': e['pid'],
            'blizzard_session_id': parts[0] if len(parts) == 3 else None,
            'log_queue': parts[1] if len(parts) == 3 else None,
            'queue_seq': int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else None,
            'products': ';'.join('%d:%s' % (p, RTUS_PRODUCTS.get(p, '?')) for p in sorted(set(e['products']))),
            'teams': ';'.join(sorted(e['teams'])),
            'fields': fields,
            '_source': 'databases/rtus.db:RtusEvent:%s' % ','.join(str(x) for x in e['rowids']),
        })
    return out


# ----------------------------------------------------------------------------------------------
# 3. Blizzard v2 queue files (files/blizzardv2/queues/<q>/live/*.fs.buffer)
# ----------------------------------------------------------------------------------------------
# Buffer = protobuf; repeated field 2: 2.1 = batch header, 2.2 = event envelope
#   envelope: 2 = ms offset from header ts (DATA-ONLY), 4 = payload id, 6 = sequence, 11 = event body.
# Header fields matched by value to other artifacts (VERIFIED by equality): 1 blizzard session id (same id
# space as rtus eventId prefix), 2 batch ts (ms), 11 dailyClientId (analytics prefs), 43 user id, 44 queue name,
# 59 geo S2 token, 60 MCC; DATA-ONLY: 35 device model, 36 language, 42 app start type, 45 app version, 46 OS major.
BLIZZ_HDR = {1: 'blizzard_session_id', 2: 'batch_ts_ms', 11: 'daily_client_id', 35: 'device_model', 36: 'language',
             40: 'build_tag', 42: 'app_start_type', 43: 'user_id', 44: 'queue', 45: 'app_version', 46: 'os_major',
             47: 'f47', 56: 'f56', 59: 'geo_s2_token', 60: 'mcc'}


def extract_blizzard_queue(root):
    out = []
    base = _p(root, 'files/blizzardv2/queues')
    if not os.path.isdir(base):
        return out
    for dp, dn, fn in os.walk(base):
        for f in sorted(fn):
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, root).replace(os.sep, '/')
            b = _read_file(p)
            msg = pb_decode(b) or []
            hdr = {}
            off = 0
            for top in msg:
                if top[1] != 'm' or top[0] != 2:
                    continue
                for sub in top[2]:
                    if sub[0] == 1 and sub[1] == 'm':
                        for x in sub[2]:
                            if x[0] in BLIZZ_HDR:
                                hdr[BLIZZ_HDR[x[0]]] = pb_str(x) if x[1] in ('m', 'b') else x[2]
                    elif sub[0] == 2 and sub[1] == 'm':
                        env = {x[0]: x for x in sub[2]}
                        pid = env[4][2] if 4 in env else None
                        body = env[11] if 11 in env else None
                        fields = blizzard_decode_payload(pid, body[2] if body and body[1] == 'm' else [], rtus=False)
                        bts = hdr.get('batch_ts_ms')
                        dlt = env[2][2] if 2 in env and env[2][1] == 'v' else None
                        out.append({
                            'event': BLIZZARD_EVENT_NAMES.get(pid, 'payload_%s' % pid), 'payload_id': pid,
                            'seq': env[6][2] if 6 in env else None,
                            'batch_ts': iso_ms(bts) if bts else None,
                            'event_ts_est': iso_ms(bts + dlt) if bts and dlt is not None and dlt < 86400000 else None,
                            'header': dict(hdr), 'fields': fields,
                            '_source': '%s:%s' % (rel, off)})
                off += 1
    return out


# ----------------------------------------------------------------------------------------------
# 4. Startup journal (files/client-bootstrap/startupjournal) - defpackage.hs80 (StartupJournalManager)
# ----------------------------------------------------------------------------------------------
# e340.a = repeated g340 (field 6). g340: 1 type, 2 ts (epoch s), 3 pid, 4 process start elapsedRealtime (s), 21 version.
# Types (VERIFIED in hs80.g / MushroomApplication.initStartupRecovery / s5s.h / ahl0.r):
STARTUP_TYPES = {3: 'APP_PROCESS_STARTUP_BEGIN (initStartupRecovery)',
                 4: 'APP_STARTUP_COMPLETED (absence => crash-loop heuristic)',
                 5: 'STARTUP_RECOVERY_INITIATED',
                 6: 'EXIT_CRASH (ApplicationExitInfo CRASH/CRASH_NATIVE)',
                 7: 'EXIT_USER_REQUESTED (force-stop / user stopped)',
                 8: 'EXIT_KILLED_BY_SYSTEM (low-memory/freezer/other/package update)',
                 9: 'EXIT_ANR'}


def extract_startup_journal(root):
    rel = 'files/client-bootstrap/startupjournal'
    p = _p(root, rel)
    out = []
    if not os.path.isfile(p):
        return out
    msg = pb_decode(_read_file(p)) or []
    for idx, e in enumerate(x for x in msg if x[0] == 6 and x[1] == 'm'):
        f = {x[0]: x[2] for x in e[2] if x[1] == 'v'}
        t = f.get(1)
        ts = f.get(2)
        el = f.get(4)
        out.append({'ts': iso_s(ts), 'ts_s': ts, 'type': t, 'type_name': STARTUP_TYPES.get(t, str(t)),
                    'pid': f.get(3), 'process_start_elapsed_s': el,
                    'derived_boot_time': iso_s(ts - el) if ts and el else None,
                    '_source': '%s:entry%d' % (rel, idx)})
    sd = _p(root, 'files/client-bootstrap/startupdata')
    if os.path.isfile(sd):
        m = pb_decode(_read_file(sd)) or []
        f = {x[0]: x[2] for x in m if x[1] == 'v'}
        if 4 in f:
            out.append({'ts': iso_ms(f[4]), 'ts_s': f[4] // 1000, 'type': 'startupdata', 'type_name': 'STARTUPDATA_TS (field 4; meaning DATA-ONLY)',
                        'pid': None, 'process_start_elapsed_s': None, 'derived_boot_time': None,
                        'raw': {k: v for k, v in f.items()}, '_source': 'files/client-bootstrap/startupdata:0'})
    return out


# ----------------------------------------------------------------------------------------------
# 5. Conversation "turn" events (Valdi recents_ranking TurnEventHandler) + feature SendToConversationTimestamps
# ----------------------------------------------------------------------------------------------
def extract_turn_events(root):
    out = []
    for uid in find_user_ids(root):
        for base in ('files/valdi_cache', 'files/composer_cache'):
            rel = '%s/sqlite/%s/turn_db' % (base, uid)
            with TempDB(root, rel) as c:
                if c is None or not table_exists(c, 'TurnEvent'):
                    continue
                prev = 't.secondToLastUpdatedAt' if 'secondToLastUpdatedAt' in [x[1] for x in c.execute('pragma table_info(Turn)')] else 'null'
                for r in rows_as_dicts(c, 'select e._id as eid, e.type, e.updatedAt, t._id as tid, t.conversationId, t.lastUpdatedAt, %s as prev from TurnEvent e join Turn t on t._id=e.turnId' % prev):
                    out.append({'ts': iso_ms(r['updatedAt']), 'ts_ms': r['updatedAt'], 'conversation_id': r['conversationId'],
                                'turn_type': r['type'], 'turn_last_updated': iso_ms(r['lastUpdatedAt']), 'previous_turn_began': iso_ms(r['prev']) if r.get('prev') else None,
                                '_source': '%s:TurnEvent:%s' % (rel, r['eid'])})
    return out


SENDTO_COLS = ['lastSnapSentTimestamp', 'lastChatSentTimestamp', 'lastSnapViewTimestamp', 'lastChatViewTimestamp',
               'lastSnapReceivedTimestamp', 'lastChatReceivedTimestamp', 'lastSnapViewedByReceiverTimestamp',
               'lastChatViewedByReceiverTimestamp', 'lastContentStoryShareByUserTimestamp', 'lastSpotlightShareByUserTimestamp']


def extract_sendto_timestamps(root):
    out = []
    with TempDB(root, 'databases/feature') as c:
        if c is None or not table_exists(c, 'SendToConversationTimestamps'):
            return out
        for r in rows_as_dicts(c, 'select rowid as _rowid,* from SendToConversationTimestamps'):
            for col in SENDTO_COLS:
                v = r.get(col)
                if v and v > 0:
                    out.append({'ts': iso_ms(v), 'ts_ms': v, 'conversation_id': r['conversationId'], 'kind': col,
                                '_source': 'databases/feature:SendToConversationTimestamps:%s' % r['_rowid']})
    return out


# ----------------------------------------------------------------------------------------------
# 6. Settings (shared_prefs/*.xml, core.db Preferences, main.db NotificationData, core.db SnapchatUserProperties)
# ----------------------------------------------------------------------------------------------
SECRET_RE = re.compile(r'(token|secret|password|passwd|auth|private|cookie|refresh|_key$|^key_|keychain|iwek|in_beta|out_beta|'
                       r'encrypted|blockstore|backup_records|records$|pixel|snaptoken|^\|T\||CAID_CACHE|E2EE|ENCRYPTION_MODEL|'
                       r'ActiveUserSession|OneTapLoginUsers|PLUS_SYNC_CONFIG|SPONSORED_UNLOCKABLES|ENCRYPTED_USER_DATA)', re.I)
SECRET_FILES = {'ComposerKeychain.xml', 'ValdiKeychain.xml', 'user_scoped_identity_keys.xml', 'user_device_identity_keys.xml',
                'fidelius_blockstore_user_records.xml', 'fidelius_encrypted_backup_records.xml', 'com.google.android.gms.appid.xml'}

CATEGORY_RULES = [
    ('permission', re.compile(r'permission', re.I)),
    ('location/map', re.compile(r'location|ghost|map|geo|s2|mcc|footstep|mapbox', re.I)),
    ('notification', re.compile(r'notif|push|fcm|firebase\.messaging|badge', re.I)),
    ('identity/account', re.compile(r'login|user_?id|username|identity|session|phone|install|uuid|client_?id|device_?id|one_?tap|caid', re.I)),
    ('ads/tracking', re.compile(r'snapads|advertis|_ad_|ad_id|said|pixel|measurement|appid|billboard|sponsored', re.I)),
    ('analytics/telemetry', re.compile(r'blizzard|analytics|crash|exit|heartbeat|metrics|sampling|trace|rtus|graphene', re.I)),
    ('security/crypto', re.compile(r'key|fidelius|e2ee|encrypt|keychain|token|blockstore', re.I)),
    ('lens/camera/creative', re.compile(r'lens|camera|bloops|cameo|scenario|sticker|preview|caption|filter|creative|bitmoji', re.I)),
    ('music/integrations', re.compile(r'music|spotify|shazam|picker|login_kit|snapkit', re.I)),
    ('widget', re.compile(r'widget', re.I)),
    ('memories', re.compile(r'memor|flashback|backup|dreams|snapfeed', re.I)),
    ('stories/content', re.compile(r'stor(y|ies)|spotlight|discover|df_|feed|friending|friend', re.I)),
    ('webview', re.compile(r'webview|chromium|aworigin', re.I)),
    ('experiment/config', re.compile(r'experiment|tweak|cof|config|data_sync|phenotype|ENABLE|_ENABLED', re.I)),
]


def categorize(name, key):
    s = '%s %s' % (name, key)
    for cat, rx in CATEGORY_RULES:
        if rx.search(s):
            return cat
    return 'other'


def _pref_value(el):
    tag = el.tag
    if tag == 'set':
        return [x.text or '' for x in el]
    if tag == 'string':
        return el.text or ''
    v = el.get('value')
    if tag in ('int', 'long'):
        try:
            return int(v)
        except Exception:
            return v
    if tag == 'float':
        try:
            return float(v)
        except Exception:
            return v
    if tag == 'boolean':
        return v == 'true'
    return v


def iter_shared_prefs(root):
    d = _p(root, 'shared_prefs')
    if not os.path.isdir(d):
        return
    for f in sorted(os.listdir(d)):
        if not f.endswith('.xml'):
            continue
        try:
            r = ET.parse(os.path.join(d, f)).getroot()
        except Exception:
            continue
        for el in r:
            yield f, el.get('name'), el.tag, _pref_value(el)


def _settings_row(src_file, key, typ, val, source, cat=None):
    secret = src_file in SECRET_FILES or bool(SECRET_RE.search(key or ''))
    if re.search(r's2Token|user_?id$|_TIMESTAMP|_TIME_MS|_MS$|MILLIS|_TS$', key or '', re.I):
        secret = src_file in SECRET_FILES  # ids/geo-cells/timestamps are not secrets
    if not isinstance(val, (str, list)) or val in ('', []) or len(str(val)) < 8:
        secret = False  # only mask non-trivial string payloads (tokens/keys); never numbers/booleans
    v = val
    if secret:
        v = mask(json.dumps(v) if isinstance(v, list) else v)
    ts_iso, unit = (guess_epoch(val) if isinstance(val, int) and not isinstance(val, bool) else (None, None))
    if isinstance(v, list):
        v = json.dumps(v, ensure_ascii=False)
    if isinstance(v, str) and len(v) > 200000:   # keep values whole; only cap pathological sizes
        v = v[:200000] + '...<truncated len=%d>' % len(v)
    return {'file_or_table': src_file, 'key': key, 'type': typ, 'value': v, 'value_as_time': ts_iso,
            'time_unit_guess': unit, 'masked': secret, 'category': cat or categorize(src_file, key or ''),
            '_source': source}


CORE_PREF_COLS = {0: None}


def extract_settings(root):
    out = []
    for f, key, tag, val in iter_shared_prefs(root):
        cat = None
        if f.startswith('permission_') or f == 'UserLocationPermission.xml':
            cat = 'permission'
        elif f == 'recents.xml.xml' or f in ('config.xml.xml', 'debug.xml.xml', 'target_cache.xml.xml'):
            cat = 'lens/camera/creative'  # Bloops/Cameos (files/bloops) scenario list & config - NOT search history
        elif f.startswith('APP_START_EXPERIMENT') or f in ('MOBILE_SERVICES_NOTIFICATIONS.xml',):
            cat = 'experiment/config' if f.startswith('APP_START') else 'notification'
        elif f == 'notif_device_level_settings.xml':
            cat = 'notification'
        elif f == 'HeaderPresenter.xml':
            cat = 'memories'
        out.append(_settings_row(f, key, tag, val, 'shared_prefs/%s:%s' % (f, key), cat))
    with TempDB(root, 'databases/core.db') as c:
        if c is not None and table_exists(c, 'Preferences'):
            for r in rows_as_dicts(c, 'select _id,key,type,booleanValue,intValue,longValue,floatValue,doubleValue,stringValue,needSync,version from Preferences'):
                val = next((r[k] for k in ('longValue', 'intValue', 'booleanValue', 'floatValue', 'doubleValue', 'stringValue') if r[k] is not None), None)
                if r['booleanValue'] is not None and val == r['booleanValue'] and r['longValue'] is None and r['intValue'] is None:
                    val = bool(val)
                grp = (r['key'] or '').split('~')[0]
                row = _settings_row('core.db:Preferences', r['key'], 'pref_type_%s' % r['type'], val,
                                    'databases/core.db:Preferences:%s' % r['_id'])
                row['group'] = grp
                if grp == 'DATA_SYNC' and isinstance(val, int) and val < 1.3e9:
                    row['note'] = 'value looks like SystemClock.elapsedRealtime ms (since boot), not epoch'
                out.append(row)
        if c is not None and table_exists(c, 'SnapchatUserProperties'):
            # numeric property ids (obfuscated enum); identity text values masked here (identity owned by another module)
            for r in rows_as_dicts(c, 'select rowid as _rowid,_id,item_type,intVal,realVal,booleanVal,textVal,length(blobVal) as bl,row_version,pw_status,last_updated_time from SnapchatUserProperties'):
                val = r['intVal'] if r['intVal'] is not None else r['realVal'] if r['realVal'] is not None else r['booleanVal'] if r['booleanVal'] is not None else (mask(r['textVal']) if r['textVal'] else ('<blob %s bytes>' % r['bl'] if r['bl'] else None))
                out.append({'file_or_table': 'core.db:SnapchatUserProperties', 'key': 'property_%s' % r['_id'],
                            'type': 'item_type_%s' % r['item_type'], 'value': val, 'value_as_time': iso_ms(r['last_updated_time']),
                            'time_unit_guess': 'ms(last_updated_time)', 'masked': bool(r['textVal']), 'category': 'account-properties(raw ids)',
                            'pw_status': r['pw_status'], '_source': 'databases/core.db:SnapchatUserProperties:%s' % r['_rowid']})
    with TempDB(root, 'databases/main.db') as m:
        if m is not None and table_exists(m, 'NotificationData'):
            for r in rows_as_dicts(m, 'select * from NotificationData'):
                for k in ('enableNotifications', 'enableSound', 'enableRinging', 'notificationPrivacy', 'enableBitmoji'):
                    out.append({'file_or_table': 'main.db:NotificationData', 'key': k, 'type': 'int', 'value': r[k],
                                'value_as_time': None, 'time_unit_guess': None, 'masked': False, 'category': 'notification',
                                'note': 'NULL = not set (schema comment)', '_source': 'databases/main.db:NotificationData:%s' % r['_id']})
    return out


# ----------------------------------------------------------------------------------------------
# 7. Permissions
# ----------------------------------------------------------------------------------------------
def extract_permissions(root):
    out = []
    asked = {}
    for f, key, tag, val in iter_shared_prefs(root):
        src = 'shared_prefs/%s:%s' % (f, key)
        if f == 'permission_asked_permission_timestamp_status.xml':
            asked[key] = val
            out.append({'permission': key, 'event': 'last_asked', 'ts': iso_ms(val), 'value': val, '_source': src})
        elif f == 'permission_denied_permanently_status.xml':
            out.append({'permission': key, 'event': 'denied_permanently', 'ts': None, 'value': val, '_source': src})
        elif f == 'permission_ask_status.xml':
            out.append({'permission': key, 'event': 'asked_in_context(flag)', 'ts': None, 'value': val, '_source': src})
        elif f == 'UserLocationPermission.xml':
            out.append({'permission': 'location', 'event': 'state_recorded_at_app_version' + (' (DENIED)' if key.startswith('DENIED') else ''),
                        'ts': None, 'value': '%s=%s' % (key, val), '_source': src})
        elif f == 'identity_persistent_store.xml' and 'PERMISSION' in (key or ''):
            out.append({'permission': 'contacts', 'event': key, 'ts': None, 'value': val, '_source': src})
    keys = ('LOCATION~LOCATION_PERMISSION_STATE_CONFIG', 'LOCATION~GHOST_MODE_STATE_CONFIG', 'CAMERA~MICROPHONE_PERMISSION_RESULT_STATE',
            'NOTIFICATIONS~ANDROID_13_NOTIFICATION_PERMISSION_DIALOG_LAST_TRIGGER_EVENT', 'MEMORIES~REQUEST_LOCATION_PERMISSION_LAST_ATTEMPT_TIME_STAMP',
            'IDENTITY~LAST_PERMISSION_REPORT_TIMESTAMP', 'LOCATION~LAST_PERSISTED_PREFERENCES_SOURCE', 'INTERNAL_LOCATION~NYC_SETTINGS_HAS_SET_GHOST_MODE',
            'SNAPADS~SHOULD_SEND_GEO_LOCATION', 'SNAPADS~LIMIT_AD_TRACKING_ENABLED')
    with TempDB(root, 'databases/core.db') as c:
        if c is not None and table_exists(c, 'Preferences'):
            for k in keys:
                r = c.execute('select _id,longValue,intValue,booleanValue,stringValue from Preferences where key=?', (k,)).fetchone()
                if not r:
                    continue
                val = next((x for x in r[1:] if x is not None), None)
                ts = None
                if isinstance(val, str) and val.startswith('{'):
                    try:
                        ts = iso_ms(json.loads(val).get('b'))  # {"a": state, "b": updated ms}
                    except Exception:
                        pass
                elif isinstance(val, int):
                    ts = guess_epoch(val)[0]
                out.append({'permission': k.split('~')[0].lower(), 'event': k, 'ts': ts, 'value': val,
                            '_source': 'databases/core.db:Preferences:%s' % r[0]})
    return out


# ----------------------------------------------------------------------------------------------
# 8. Search: memories on-device search index (clientsearch.db) + send-to suggestions
# ----------------------------------------------------------------------------------------------
def extract_search_index(root):
    """One row per indexed Memories item (records.partition 0). There is NO user search-query history here."""
    out = []
    for uid in find_user_ids(root):
        rel = 'databases/%s/clientsearch.db' % uid
        with TempDB(root, rel) as c:
            if c is None or not table_exists(c, 'records'):
                continue
            feats = collections.defaultdict(lambda: collections.defaultdict(list))
            for fid, et, val, conf in c.execute('select id,entity_type,value,confidence from features'):
                if val == '':
                    continue
                feats[fid][et].append(val if conf is None else '%s(%.2f)' % (val, conf))
            for rowid, ext, part, so in c.execute('select rowid,external_id,partition,sort_order from records'):
                f = feats.get(rowid, {})
                out.append({'external_id': ext, 'partition': part, 'capture_ts': iso_ms(so),
                            'caption': ';'.join(f.get('CAPTION', [])), 'title': ';'.join(f.get('TITLE', [])),
                            'location_tags': ';'.join(f.get('LOCATION', [])), 'time_tags': ';'.join(f.get('TIME_TAG', [])),
                            'metadata_tags': ';'.join(f.get('METADATA', [])),
                            'visual_tags': ';'.join(sorted(f.get('VISUAL', []))[:25]),
                            'visual_cluster': ';'.join(f.get('VISUAL_TAG_CLUSTER', [])),
                            '_source': '%s:records:%s' % (rel, rowid)})
            if table_exists(c, 'operations'):
                for r in rows_as_dicts(c, 'select * from operations'):
                    out.append({'external_id': r['external_id'], 'partition': r['partition'], 'pending_operation_status': r['status'],
                                'capture_ts': iso_s(r['created_at']), '_source': '%s:operations:%s' % (rel, r['id'])})
        for base in ('files/valdi_cache', 'files/composer_cache'):
            rel = '%s/sqlite/%s/send_to_suggestions.db' % (base, uid)
            with TempDB(root, rel) as c:
                if c is None or not table_exists(c, 'SendToSuggestion'):
                    continue
                for r in rows_as_dicts(c, "select s.suggestion_id, s.source, s.score, s.created_timestamp, group_concat(u.user_id) users, count(u.user_id) n from SendToSuggestion s left join SendToSuggestionUser u on u.suggestion_id=s.suggestion_id group by s.suggestion_id"):
                    out.append({'external_id': 'send_to_suggestion:%s' % r['suggestion_id'], 'partition': 'send_to_suggestions',
                                'capture_ts': iso_s(r['created_timestamp']), 'suggestion_source_raw': r['source'], 'score': r['score'],
                                'user_count': r['n'], 'user_ids': r['users'], '_source': '%s:SendToSuggestion:%s' % (rel, r['suggestion_id'])})
    with TempDB(root, 'databases/feature') as c:
        if c is not None:
            for t, idc, pc, blob in (('ViewedPublicProfiles', 'userId', 'profileId', 'profileAndUserData'),
                                     ('SeenBusinessProfiles', 'businessProfileId', None, 'businessProfileAndUserData')):
                if not table_exists(c, t):
                    continue
                for r in rows_as_dicts(c, 'select * from %s' % t):
                    strs = pb_all_strings(pb_decode(r[blob]) or []) if r.get(blob) else []
                    out.append({'external_id': r[idc], 'partition': t, 'profile_id': r.get(pc) if pc else None,
                                'capture_ts': iso_ms(r['lastUpdatedTimestamp']),
                                'profile_strings': ';'.join(s for s in strs if len(s) < 80)[:400],
                                '_source': 'databases/feature:%s:%s' % (t, r['_id'])})
    return out


# ----------------------------------------------------------------------------------------------
# 9. Lens usage / creative
# ----------------------------------------------------------------------------------------------
def extract_lens_usage(root):
    out = []
    names = {}
    with TempDB(root, 'databases/feature') as c:
        if c is None:
            return out
        if table_exists(c, 'LensExplorerFeedItemLens'):
            names = {r[0]: r[1] for r in c.execute('select id,name from LensExplorerFeedItemLens')}
        if table_exists(c, 'LensStatisticsStorage'):
            for r in rows_as_dicts(c, 'select * from LensStatisticsStorage'):
                out.append({'lens_id': r['lensId'], 'lens_name': names.get(r['lensId']), 'kind': 'impression_count', 'value': r['impressionCount'],
                            'ts': None, '_source': 'databases/feature:LensStatisticsStorage:%s' % r['_id']})
        if table_exists(c, 'LensFavoriteStatusStorage'):
            for r in rows_as_dicts(c, 'select * from LensFavoriteStatusStorage where favorite=1'):
                out.append({'lens_id': r['lensId'], 'lens_name': names.get(r['lensId']), 'kind': 'favorite', 'value': 1,
                            'ts': None, '_source': 'databases/feature:LensFavoriteStatusStorage:%s' % r['_id']})
        if table_exists(c, 'LensUsageSettingsStorage'):
            for r in rows_as_dicts(c, 'select rowid as _rowid,* from LensUsageSettingsStorage'):
                out.append({'lens_id': r['lensId'], 'lens_name': names.get(r['lensId']), 'kind': 'previously_used', 'value': r['isPreviouslyUsed'],
                            'ts': None, '_source': 'databases/feature:LensUsageSettingsStorage:%s' % r['_rowid']})
        if table_exists(c, 'LastSeenLensesStorage'):
            for r in rows_as_dicts(c, 'select * from LastSeenLensesStorage'):
                ids = [x for x in (r['ids'] or '').split(',') if x]
                for pos, lid in enumerate(ids):
                    out.append({'lens_id': lid, 'lens_name': names.get(lid), 'kind': 'last_seen_in_carousel:%s' % r['tag'], 'value': pos,
                                'ts': None, '_source': 'databases/feature:LastSeenLensesStorage:%s' % r['_id']})
        if table_exists(c, 'UnlocksStorage'):
            for r in rows_as_dicts(c, 'select rowid as _rowid,id,unlockType,unlockNamespace,updatedAtTimestamp,expiresAtTimestamp,data from UnlocksStorage'):
                strs = [s for s in pb_all_strings(pb_decode(r['data']) or []) if len(s) < 100][:6] if r['data'] else []
                out.append({'lens_id': r['id'], 'lens_name': None, 'kind': 'unlock(type=%s,ns=%s)' % (r['unlockType'], r['unlockNamespace']),
                            'value': ';'.join(strs), 'ts': iso_ms(r['updatedAtTimestamp']), 'expires': iso_ms(r['expiresAtTimestamp']),
                            '_source': 'databases/feature:UnlocksStorage:%s' % r['_rowid']})
    with TempDB(root, 'databases/main.db') as m:
        if m is not None and table_exists(m, 'LensPersistentStorage'):
            for r in rows_as_dicts(m, 'select _id,lensId,length(data) as n,updatedAtTimestamp from LensPersistentStorage'):
                out.append({'lens_id': r['lensId'], 'lens_name': names.get(r['lensId'].split('/')[-1]),
                            'kind': 'weblens_persistent_storage' if r['lensId'].startswith('weblens_storage/') else 'lens_persistent_storage',
                            'value': '%s bytes' % r['n'], 'ts': iso_ms(r['updatedAtTimestamp']),
                            '_source': 'databases/main.db:LensPersistentStorage:%s' % r['_id']})
        if m is not None and table_exists(m, 'SmartLensCta'):
            for r in rows_as_dicts(m, 'select rowid as _rowid,* from SmartLensCta'):
                out.append({'lens_id': None, 'lens_name': None, 'kind': 'smart_lens_cta(triggerType=%s)' % r['triggerType'],
                            'value': 'conversation=%s impressions=%s obsolete=%s' % (r['conversationId'], r['impressionCount'], r['isObsolete']),
                            'ts': iso_ms(r['creationTimestamp']), 'expires': iso_ms(r['expirationTimestamp']),
                            '_source': 'databases/main.db:SmartLensCta:%s' % r['_rowid']})
    # bloops/cameos recents (shared_prefs/recents.xml.xml)
    for f, key, tag, val in iter_shared_prefs(root):
        if f == 'recents.xml.xml' and key == 'recents':
            for pos, sid in enumerate(x for x in (val or '').split(';') if x):
                out.append({'lens_id': sid, 'lens_name': None, 'kind': 'cameos_recent_scenario', 'value': pos, 'ts': None,
                            '_source': 'shared_prefs/recents.xml.xml:recents[%d]' % pos})
    return out


def extract_screenshop_scan(root):
    """feature.CommerceScreenshopDataStorage: camera-roll assets scanned on-device for shoppable products
    (com/snap/commerce/lib/screenshop/memories/perception/RecurringScanDurableJob, durable job 'screenshop_recurring_scan')."""
    out = []
    with TempDB(root, 'databases/feature') as c:
        if c is None or not table_exists(c, 'CommerceScreenshopDataStorage'):
            return out
        for r in rows_as_dicts(c, 'select rowid as _rowid,assetId,isShoppable,lastProcessed,tapped,localSimilarityScore,categorized,shoppabilityModelVersion,length(categories) lc from CommerceScreenshopDataStorage'):
            out.append({'asset_id': r['assetId'], 'is_shoppable': r['isShoppable'], 'last_processed': iso_ms(r['lastProcessed']),
                        'tapped': r['tapped'], 'similarity': r['localSimilarityScore'], 'categorized': r['categorized'],
                        'model_version': r['shoppabilityModelVersion'],
                        '_source': 'databases/feature:CommerceScreenshopDataStorage:%s' % r['_rowid']})
    return out


# ----------------------------------------------------------------------------------------------
# 10. WebView (app_webview): cookies (values masked), profiles (weblens), local storage origins, last-exit-info
# ----------------------------------------------------------------------------------------------
def extract_webview_cookies(root):
    out = []
    wv = _p(root, 'app_webview')
    if not os.path.isdir(wv):
        return out
    for prof in sorted(os.listdir(wv)):
        rel = 'app_webview/%s/Cookies' % prof
        with TempDB(root, rel) as c:
            if c is None or not table_exists(c, 'cookies'):
                continue
            for r in rows_as_dicts(c, 'select rowid as _rowid,* from cookies'):
                out.append({'profile': prof, 'host': r['host_key'], 'name': r['name'], 'path': r['path'],
                            'value': mask(r['value']) if r['value'] else (mask(r['encrypted_value']) if r['encrypted_value'] else ''),
                            'created': iso_webkit(r['creation_utc']), 'last_access': iso_webkit(r['last_access_utc']),
                            'last_update': iso_webkit(r.get('last_update_utc')), 'expires': iso_webkit(r['expires_utc']),
                            'persistent': r['is_persistent'], 'secure': r['is_secure'], 'httponly': r['is_httponly'],
                            'top_frame_site': r.get('top_frame_site_key'),
                            '_source': '%s:cookies:%s' % (rel, r['_rowid'])})
    return out


def extract_webview_profiles(root):
    out = []
    wv = _p(root, 'app_webview')
    ps = os.path.join(wv, 'pref_store')
    if os.path.isfile(ps):
        try:
            d = json.load(open(ps, encoding='utf-8'))
            for i, p in enumerate(d.get('profile', {}).get('list', [])):
                out.append({'profile': p.get('path'), 'kind': 'profile_registry', 'value': p.get('name'),
                            'note': 'weblens-<id> = isolated WebView profile per Web Lens (com.snap.lenses.weblenses)',
                            '_source': 'app_webview/pref_store:profile.list[%d]' % i})
            inst = d.get('uninstall_metrics', {}).get('installation_date2')
            if inst:
                out.append({'profile': None, 'kind': 'webview_installation_date', 'value': iso_s(inst), '_source': 'app_webview/pref_store:uninstall_metrics.installation_date2'})
        except Exception:
            pass
    le = os.path.join(wv, 'last-exit-info')
    if os.path.isfile(le):
        try:
            d = json.load(open(le, encoding='utf-8'))
            for i, x in enumerate(d.get('dataArray', [])):
                out.append({'profile': None, 'kind': 'webview_last_exit', 'value': 'pid=%s appState=%s' % (x.get('pid'), x.get('appState')),
                            'ts': iso_ms(x.get('timeMillis')), '_source': 'app_webview/last-exit-info:dataArray[%d]' % i})
        except Exception:
            pass
    rx = re.compile(rb'(https?://[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?::\d+)?)')
    if os.path.isdir(wv):
        for prof in sorted(os.listdir(wv)):
            for sub in ('Local Storage/leveldb', 'Session Storage', 'IndexedDB'):
                d = os.path.join(wv, prof, *sub.split('/'))
                if not os.path.isdir(d):
                    continue
                origins = collections.Counter()
                keys = set()
                for dp, dn, fn in os.walk(d):
                    for f in fn:
                        if f.endswith(('.log', '.ldb')):
                            b = _read_file(os.path.join(dp, f))
                            for m in rx.finditer(b):
                                origins[m.group(1).decode('ascii', 'replace')] += 1
                            for m in re.finditer(rb'_(https?://[A-Za-z0-9._-]+)\x00\x01([\x20-\x7e]{2,60})', b):
                                keys.add(m.group(2).decode())
                for o, n in origins.items():
                    out.append({'profile': prof, 'kind': 'storage_origin:%s' % sub, 'value': o, 'hits': n,
                                'keys_in_folder': ';'.join(sorted(keys))[:300], '_source': 'app_webview/%s/%s' % (prof, sub)})
    return out


# ----------------------------------------------------------------------------------------------
# 11. Scheduled jobs (durable_job DurableJob, no_backup/androidx.work.workdb WorkSpec)
# ----------------------------------------------------------------------------------------------
WORK_STATES = ['ENQUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'BLOCKED', 'CANCELLED']  # androidx.work.WorkInfo.State ordinal


def extract_scheduled_jobs(root):
    out = []
    with TempDB(root, 'databases/durable_job') as c:
        if c is not None and table_exists(c, 'DurableJob'):
            for r in rows_as_dicts(c, 'select * from DurableJob'):
                try:
                    cfg = json.loads((r['config'] or b'{}').decode('utf-8', 'replace') if isinstance(r['config'], bytes) else (r['config'] or '{}'))
                except Exception:
                    cfg = {}
                meta = r['metadata'].decode('utf-8', 'replace') if isinstance(r['metadata'], bytes) else r['metadata']
                rep = cfg.get('repeatInterval') or (cfg.get('initialDelayConfig') if cfg.get('isRecurring') else None)
                out.append({'framework': 'DurableJob', 'job_type': r['type'], 'tag': r['uniqueTag'], 'group': r['groupTag'],
                            'next_run': iso_ms(r['scheduledTimestamp']), 'state_raw': r['state'], 'scope_raw': r['scope'],
                            'attempt': r['attempt'], 'recurring': cfg.get('isRecurring'),
                            'interval': ('%s %s' % (rep.get('initialDelay'), rep.get('timeUnit'))) if isinstance(rep, dict) else None,
                            'constraints': cfg.get('constraints'), 'metadata': meta,
                            '_source': 'databases/durable_job:DurableJob:%s' % r['_id']})
    with TempDB(root, 'no_backup/androidx.work.workdb') as c:
        if c is not None and table_exists(c, 'WorkSpec'):
            tags = collections.defaultdict(list)
            if table_exists(c, 'WorkTag'):
                for t, wid in c.execute('select tag, work_spec_id from WorkTag'):
                    tags[wid].append(t)
            for r in rows_as_dicts(c, 'select rowid as _rowid,* from WorkSpec'):
                name = next((t for t in tags[r['id']] if not t.startswith(('com.', 'unique_worker_name='))), None)
                out.append({'framework': 'WorkManager', 'job_type': r['worker_class_name'], 'tag': name, 'group': None,
                            'next_run': None, 'last_enqueue': iso_ms(r['last_enqueue_time']), 'schedule_requested_at': iso_ms(r['schedule_requested_at']),
                            'state_raw': r['state'], 'state': WORK_STATES[r['state']] if 0 <= r['state'] < 6 else r['state'],
                            'attempt': r['run_attempt_count'], 'recurring': r['interval_duration'] > 0,
                            'interval': '%s ms' % r['interval_duration'] if r['interval_duration'] else None,
                            '_source': 'no_backup/androidx.work.workdb:WorkSpec:%s' % r['_rowid']})
            if table_exists(c, 'Preference'):
                for k, v in c.execute('select key,long_value from Preference'):
                    out.append({'framework': 'WorkManager', 'job_type': 'Preference', 'tag': k, 'value': v,
                                'next_run': iso_ms(v) if k.endswith('_ms') else None,
                                '_source': 'no_backup/androidx.work.workdb:Preference:%s' % k})
    return out


# ----------------------------------------------------------------------------------------------
# 12. Uploads (databases/upload UploadState)
# ----------------------------------------------------------------------------------------------
def extract_uploads(root):
    out = []
    with TempDB(root, 'databases/upload') as c:
        if c is None or not table_exists(c, 'UploadState'):
            return out
        for r in rows_as_dicts(c, 'select rowid as _rowid,* from UploadState'):
            try:
                h = json.loads(r['headers'] or '{}')
            except Exception:
                h = {}
            rid = r['request_id'] or ''
            m = re.match(r'^(.*)-(\d+)-([A-Z_]+)$', rid)
            out.append({'created': iso_s(r['create_timestamp']), 'request_id': rid,
                        'media_session_id': m.group(1) if m else None, 'segment': int(m.group(2)) if m else None,
                        'part': m.group(3) if m else None, 'asset_type_raw': r['asset_type'],
                        'media_context_type_raw': r['media_context_type'], 'media_type_raw': r['media_type'],
                        'http_status': r['status_code'], 'server_date': h.get('date'), 'etag': h.get('etag'),
                        'upload_host': re.sub(r'^https?://([^/]+)/.*$', r'\1', r['upload_url'] or ''),
                        'storage_pool': r['upload_location_cache_key'],
                        '_source': 'databases/upload:UploadState:%s' % r['_rowid']})
    return out


# ----------------------------------------------------------------------------------------------
# 13. Misc identifier / telemetry files
# ----------------------------------------------------------------------------------------------
def extract_misc_files(root):
    out = []
    fdir = _p(root, 'files')
    if not os.path.isdir(fdir):
        return out
    for f in sorted(os.listdir(fdir)):
        p = os.path.join(fdir, f)
        if f.startswith('PersistedInstallation') and f.endswith('.json'):
            try:
                d = json.load(open(p, encoding='utf-8'))
                out.append({'artifact': 'firebase_installation', 'value': 'FID=%s status=%s' % (d.get('Fid'), d.get('Status')),
                            'ts': iso_s(d.get('TokenCreationEpochInSecs')), 'note': 'auth/refresh tokens masked: ' + str(mask(d.get('AuthToken'))),
                            '_source': 'files/%s' % f})
            except Exception:
                pass
        elif f.endswith('_gator_1_v2.proto') or '_gator_' in f:
            m = pb_decode(_read_file(p)) or []
            n_items = sum(1 for x in pb_get(m, '1.4'))
            models = sorted({s for s in pb_all_strings(m) if '/' in s and 'model' in s})[:2]
            out.append({'artifact': 'lens_carousel_cache(gator)', 'value': '%s: %d cached lens items' % (pb_first_str(m, '1.1'), n_items),
                        'ts': None, 'note': ';'.join(models), '_source': 'files/%s' % f})
        elif f == 'MixerLocationStore.proto':
            m = pb_decode(_read_file(p)) or []
            d = {x[0]: x for x in m}
            lat = f64(d[1][2]) if 1 in d and d[1][1] == '64' else None
            lng = f64(d[2][2]) if 2 in d and d[2][1] == '64' else None
            acc = f64(d[3][2]) if 3 in d and d[3][1] == '64' else (f32(d[3][2]) if 3 in d and d[3][1] == '32' else None)
            out.append({'artifact': 'lens_mixer_last_location', 'value': 'lat=%s lng=%s f3(accuracy?)=%s' % (lat, lng, acc),
                        'ts': iso_ms(d[4][2]) if 4 in d else None, 'lat': lat, 'lng': lng, '_source': 'files/MixerLocationStore.proto'})
    for rel, art in (('files/Snapchat/device_token_3', 'device_token_3'),):
        p = _p(root, rel)
        if os.path.isfile(p):
            try:
                d = json.load(open(p, encoding='utf-8'))
                out.append({'artifact': art, 'value': {k: mask(v) for k, v in d.items()}, 'ts': None, '_source': rel})
            except Exception:
                out.append({'artifact': art, 'value': mask(_read_file(p)), 'ts': None, '_source': rel})
    ad = _p(root, 'files/argos')
    if os.path.isdir(ad):
        for dp, dn, fn in os.walk(ad):
            for f in fn:
                rel = os.path.relpath(os.path.join(dp, f), root).replace(os.sep, '/')
                b = _read_file(os.path.join(dp, f))
                m = pb_decode(b) or []
                ts = [x[2] for x in pb_get(m, '1.2') + pb_get(m, '1.4') if x[1] == 'v' and 1.3e9 < x[2] < 2.2e9]
                out.append({'artifact': 'argos_token (request-signing token, masked)', 'value': mask(b), 'ts': iso_s(ts[0]) if ts else None,
                            '_source': rel})
    cd = _p(root, 'files/c2r_logs')
    if os.path.isdir(cd):
        for dp, dn, fn in os.walk(cd):
            for f in sorted(fn):
                p = os.path.join(dp, f)
                rel = os.path.relpath(p, root).replace(os.sep, '/')
                txt = _read_file(p).decode('utf-8', 'replace')
                stamps = re.findall(r'^(\d\d-\d\d \d\d:\d\d:\d\d\.\d+)', txt, re.M)
                out.append({'artifact': 'c2r_report_capture', 'value': '%s: %d bytes%s' % (f, len(txt), (' logcat %s..%s (local time, no year)' % (min(stamps), max(stamps))) if stamps else ''),
                            'ts': None, '_source': rel})
    for rel, art in (('files/looksery_sdk/android_crash_journal', 'lens_sdk_crash_journal'), ('files/.ferrite/ferrite-tracer', 'ferrite_tracer_binary'),
                     ('files/traceSdkInit', 'trace_sdk_init'), ('files/cof-recovery-heuristic', 'cof_recovery_heuristic'),
                     ('files/cof-configs', 'cof_config_cache'), ('files/cof-configs-LOCKSCREEN', 'cof_config_cache_lockscreen'),
                     ('files/phenotype/shared/com.google.android.gms.measurement#com.snapchat.android.pb', 'phenotype_flags')):
        p = _p(root, rel)
        if not os.path.isfile(p):
            continue
        b = _read_file(p)
        val = '%d bytes, magic=%s' % (len(b), b[:4].hex())
        ts = None
        if art == 'cof_recovery_heuristic':
            s = b.decode('ascii', 'replace')
            val = s.split(':')[0] + ':... (fields 2-5 not decoded)'
            ts = iso_ms(s.split(':')[0]) if s.split(':')[0].isdigit() else None
        elif art == 'trace_sdk_init':
            val = '%d bytes (binary flag/ts, DATA-ONLY)' % len(b)
        elif art == 'lens_sdk_crash_journal':
            val = ';'.join(sorted(set(m.group().decode() for m in re.finditer(rb'[A-Za-z][A-Za-z0-9_.]{5,}', b))))[:300]
        out.append({'artifact': art, 'value': val, 'ts': ts, '_source': rel})
    # analytics geo-signal & identifiers from shared_prefs (masked where secret)
    for f, key, tag, val in iter_shared_prefs(root):
        if f.startswith('com.snapchat.android.analytics.framework') or f.startswith('FirebaseHeartBeat') or f == 'com.google.android.gms.measurement.prefs.xml':
            ts = guess_epoch(val)[0] if isinstance(val, int) and not isinstance(val, bool) else None
            out.append({'artifact': f.split('.xml')[0][:60], 'key': key[:200], 'value': mask(val) if 'token' in key.lower() else val,
                        'ts': ts, '_source': 'shared_prefs/%s:%s' % (f, key[:80])})
    return out


# ----------------------------------------------------------------------------------------------
# 14. Unified usage timeline (ts, source, event, details, confidence)
# ----------------------------------------------------------------------------------------------
RTUS_SUMMARY_KEYS = ('correspondent_guid', 'poster_guid', 'item_id', 'item_type', 'action', 'view_time_secs', 'imp_time_secs',
                     'total_view_time_secs', 'entry_event', 'exit_event', 'filter_lens_id', 'media_type', 'snap_time_sec',
                     'view_time_sec', 'ack_time_sec', 'page_type', 'section', 'item_pos', 'num_unique_subitems_viewed')
PREF_TS_KEY = re.compile(r'(TIME|TIMESTAMP|_TS$|_TS_|_MS$|MILLIS|DATE|_SECS$|LAST_)', re.I)


def _details(d, keys=None, maxlen=400):
    items = [(k, d[k]) for k in (keys or d.keys()) if k in d and d[k] not in (None, '', [])]
    s = '; '.join('%s=%s' % (k, v) for k, v in items)
    return s[:maxlen]


_MEMO = {}


def _memo(fn, root):
    """Cache extractor results per (function, root) so the unified timeline does not re-copy large DBs."""
    k = (fn.__name__, os.path.abspath(root))
    if k not in _MEMO:
        _MEMO[k] = fn(root)
    return _MEMO[k]


def extract_app_events(root):
    ev = []

    def add(ts, source, event, details, conf, src):
        if ts:
            ev.append({'ts': ts, 'source': source, 'event': event, 'details': details, 'confidence': conf, '_source': src})

    for r in _memo(extract_startup_journal, root):
        add(r['ts'], 'startupjournal', r['type_name'], 'pid=%s boot~%s' % (r['pid'], r['derived_boot_time']) if r.get('derived_boot_time') else 'pid=%s' % r['pid'],
            'VERIFIED' if isinstance(r['type'], int) and r['type'] >= 6 else 'VERIFIED(type 3/5) / HYPOTHESIS(4=startup complete)', r['_source'])
    for r in _memo(extract_rtus_events, root):
        add(r['ts'], 'rtus', r['event'], _details(r['fields'], RTUS_SUMMARY_KEYS), 'VERIFIED(event name/field names from APK)', r['_source'])
    for r in _memo(extract_blizzard_queue, root):
        add(r['event_ts_est'] or r['batch_ts'], 'blizzard_queue', r['event'], _details(r['fields']), 'VERIFIED(event name) / DATA-ONLY(ts offset)', r['_source'])
    for r in _memo(extract_notifications, root):
        body = '%s: %s' % (r.get('title'), r.get('body')) if r.get('title') or r.get('body') else ''
        d = 'type=%s conv=%s msg=%s in_arroyo=%s %s' % (r.get('type'), r.get('conversation_id'), r.get('arroyo_message_id'), r.get('message_present_in_arroyo'), body)
        add(r.get('received_ts'), 'notifications', 'NOTIFICATION_RECEIVED', d, 'VERIFIED(schema comments)', r['_source'])
        add(r.get('displayed_ts'), 'notifications', 'NOTIFICATION_DISPLAYED', d, 'VERIFIED(schema comments)', r.get('_source_displayed') or r['_source'])
    for r in _memo(extract_turn_events, root):
        add(r['ts'], 'turn_db', 'CONVERSATION_' + r['turn_type'], 'conversation=%s' % r['conversation_id'], 'DATA-ONLY(one event of that type per turn; not necessarily the latest message)', r['_source'])
    for r in _memo(extract_sendto_timestamps, root):
        add(r['ts'], 'feature.SendToConversationTimestamps', r['kind'], 'conversation=%s' % r['conversation_id'], 'DATA-ONLY(latest per conversation)', r['_source'])
    for r in _memo(extract_uploads, root):
        add(r['created'], 'upload.UploadState', 'MEDIA_UPLOAD_' + (r['part'] or '?'), 'request=%s status=%s host=%s' % (r['request_id'], r['http_status'], r['upload_host']), 'VERIFIED(schema)', r['_source'])
    for r in _memo(extract_permissions, root):
        if r.get('ts'):
            add(r['ts'], 'permissions', 'PERMISSION_' + r['event'], '%s value=%s' % (r['permission'], r['value']), 'DATA-ONLY', r['_source'])
    for r in _memo(extract_scheduled_jobs, root):
        if r['framework'] == 'WorkManager' and r['job_type'] == 'Preference' and r.get('next_run'):
            add(r['next_run'], 'androidx.work', 'WORKMANAGER_' + r['tag'], '', 'VERIFIED(androidx: detected app force-stop)', r['_source'])
    for r in _memo(extract_webview_profiles, root):
        if r.get('ts'):
            add(r['ts'], 'app_webview', r['kind'].upper(), r['value'], 'DATA-ONLY', r['_source'])
    # cookies: first creation / last access per host
    hosts = {}
    for r in _memo(extract_webview_cookies, root):
        h = hosts.setdefault((r['profile'], r['host']), {'c': r['created'], 'a': r['last_access'], 'n': 0, 's': r['_source']})
        h['n'] += 1
        if r['created'] and (not h['c'] or r['created'] < h['c']):
            h['c'] = r['created']
        if r['last_access'] and (not h['a'] or r['last_access'] > h['a']):
            h['a'] = r['last_access']
    for (prof, host), h in hosts.items():
        add(h['c'], 'app_webview.Cookies', 'WEBVIEW_COOKIE_FIRST_CREATED', '%s %s (%d cookies)' % (prof, host, h['n']), 'VERIFIED(Chromium schema)', h['s'])
        add(h['a'], 'app_webview.Cookies', 'WEBVIEW_COOKIE_LAST_ACCESS', '%s %s' % (prof, host), 'VERIFIED(Chromium schema)', h['s'])
    # last-state timestamps in core.db Preferences / shared_prefs
    for s in _memo(extract_settings, root):
        if s.get('value_as_time') and s['file_or_table'] != 'core.db:SnapchatUserProperties' and PREF_TS_KEY.search(s['key'] or '') \
                and not s['key'].endswith(('_TTL', 'EXPIRATION_TIME_MILLIS_V2')):
            add(s['value_as_time'], 'prefs:' + s['file_or_table'], 'LAST_STATE:' + s['key'], '', 'DATA-ONLY(key name semantics)', s['_source'])
    for f, key, tag, val in iter_shared_prefs(root):
        if f == 'HeaderPresenter.xml' and key.startswith('flashbackLastShownTimeMsKey:'):
            add(iso_ms(val), 'prefs:HeaderPresenter.xml', 'FRIENDSHIP_FLASHBACK_HEADER_SHOWN', 'conversation=%s' % key.split(':', 1)[1], 'DATA-ONLY', 'shared_prefs/%s:%s' % (f, key))
        if f == 'identity_persistent_store.xml' and key in ('INSTALL_ON_DEVICE_TIMESTAMP', 'FIRST_LOGGED_IN_ON_DEVICE_TIMESTAMP'):
            add(iso_ms(val), 'prefs:identity_persistent_store.xml', key, '', 'DATA-ONLY', 'shared_prefs/%s:%s' % (f, key))
    with TempDB(root, 'databases/main.db') as m:
        if m is not None and table_exists(m, 'LocalConversationInteraction'):
            for r in rows_as_dicts(m, 'select * from LocalConversationInteraction'):
                add(iso_ms(r['interactionTimestamp']), 'main.db.LocalConversationInteraction', 'LOCAL_CONVERSATION_INTERACTION(type=%s)' % r['interactionType'],
                    'conversation=%s' % r['conversationId'], 'DATA-ONLY', 'databases/main.db:LocalConversationInteraction:%s' % r['_id'])
    for r in _memo(extract_misc_files, root):
        if r.get('ts') and r['artifact'] in ('firebase_installation', 'lens_mixer_last_location', 'argos_token (request-signing token, masked)', 'cof_recovery_heuristic'):
            add(r['ts'], 'files', r['artifact'].upper(), str(r['value'])[:200], 'DATA-ONLY', r['_source'])
    # flag values that are scheduled/expiry times (after the newest observed activity) rather than past activity
    newest = max((e['ts'] for e in ev if e['source'] in ('rtus', 'blizzard_queue', 'notifications', 'startupjournal')), default=None)
    for e in ev:
        if newest and e['ts'] > newest and e['source'].startswith(('prefs', 'files', 'androidx')):
            e['confidence'] += ' | FUTURE (after newest activity %s): scheduled/expiry value, not an activity' % newest[:19]
    ev.sort(key=lambda x: x['ts'])
    return ev


EXTRACTORS = collections.OrderedDict([
    ('notifications', extract_notifications),
    ('rtus_events', extract_rtus_events),
    ('blizzard_queue', extract_blizzard_queue),
    ('startup_journal', extract_startup_journal),
    ('turn_events', extract_turn_events),
    ('sendto_timestamps', extract_sendto_timestamps),
    ('app_events', extract_app_events),
    ('settings', extract_settings),
    ('permissions', extract_permissions),
    ('search_index', extract_search_index),
    ('lens_usage', extract_lens_usage),
    ('screenshop_scan', extract_screenshop_scan),
    ('webview_cookies', extract_webview_cookies),
    ('webview_profiles', extract_webview_profiles),
    ('scheduled_jobs', extract_scheduled_jobs),
    ('uploads', extract_uploads),
    ('misc_files', extract_misc_files),
])


def run_all(root):
    res = {}
    for name, fn in EXTRACTORS.items():
        try:
            res[name] = _memo(fn, root)
        except Exception as e:  # keep going; report the failure
            res[name] = [{'_error': repr(e), '_source': name}]
    return res




# ==============================================================================================
# Embedded Blizzard schema data (generated; see module docstring)
# ==============================================================================================
# --- generated from decompiled APK (event classes extending t491; e() = payload id) ---
BLIZZARD_EVENT_NAMES = {6: 'ACCOUNT_RECOVERY_FLOW', 33: 'AD_INSERT_SUCCESS', 36: 'AD_MEDIA_DOWNLOAD', 41: 'AD_SERVE_REQUEST_INFO', 45: 'AD_STORY_OPPORTUNITY', 46: 'AD_STORY_SKIP', 49: 'AD_TILE_VIEW', 52: 'AD_WEB_VIEW_ANDROID_LOAD', 56: 'ADD_FRIEND_PAGE_END_EVENT', 90: 'APP_APPLICATION_CLOSE', 92: 'APP_APPLICATION_DEEP_LINK', 93: 'APP_APPLICATION_INSTALL', 95: 'APP_APPLICATION_LOGIN', 96: 'APP_APPLICATION_LOGIN_ATTEMPT', 97: 'APP_APPLICATION_LOGIN_FAILURE', 101: 'APP_APPLICATION_LOGIN_FORGOT_PASSWORD_DIALOGUE', 102: 'APP_APPLICATION_LOGIN_FORGOT_PASSWORD_STRATEGY', 103: 'APP_APPLICATION_LOGIN_ODLV_FAILURE', 104: 'APP_APPLICATION_LOGIN_ODLV_PAGE_VIEW', 105: 'APP_APPLICATION_LOGIN_ODLV_REQUEST_OTP', 106: 'APP_APPLICATION_LOGIN_ODLV_SUCCESS', 107: 'APP_APPLICATION_LOGIN_ODLV_UNABLE_TO_VERIFY', 109: 'APP_APPLICATION_LOGIN_RESET_PASSWORD_PAGEVIEW', 110: 'APP_APPLICATION_LOGIN_RESET_PASSWORD_SUCCESS', 111: 'APP_APPLICATION_LOGIN_TWO_FACTOR_FAILURE', 112: 'APP_APPLICATION_LOGIN_TWO_FACTOR_PAGEVIEW', 115: 'APP_APPLICATION_OPEN', 117: 'APP_BAD_FRAME', 119: 'APP_BATTERY_PAGE_VIEW_METRICS', 123: 'APP_CPU_ATTRIBUTION', 136: 'APP_LOCATION_UPDATE_REQUEST_METRICS', 138: 'APP_LOGIN_KIT_LOGIN_FAILURE', 158: 'APP_STATE_FOREGROUND', 166: 'APPLICATION_CRASH', 183: 'BANDWIDTH_ACCURACY', 185: 'BATCH_CAPTURE_CREATION_EVENT', 281: 'BITMOJI_AVATAR_CHANGE', 286: 'BITMOJI_FASHION_OUTFIT_ACTION', 288: 'BITMOJI_FASHION_OUTFIT_CHANGE', 309: 'BITMOJI_QUICK_REPLY_STICKER_PREVIEW', 333: 'BLOOPS_SET_USER_PHOTO', 360: 'CAMERA_CAPACITY', 361: 'CAMERA_CAPTURE_METADATA_EVENT', 362: 'CAMERA_CONTENT_RECOVERY_ATTEMPT', 388: 'CAMERA_IMAGE_PLAYER_EVENT', 390: 'CAMERA_IMAGE_TRANSCODING', 406: 'CAMERA_LIVE_PREVIEW', 407: 'CAMERA_MEDIA_EXTRACTOR_EVENT', 414: 'CAMERA_OPEN_ATTEMPT', 415: 'CAMERA_OPEN_FAILURE', 417: 'CAMERA_OPEN_INTERRUPT', 420: 'CAMERA_OPEN_SUCCESS', 421: 'CAMERA_PAGE_ACTION', 424: 'CAMERA_PRESEND_SCREENSHOT', 425: 'CAMERA_SCAN_ACTION', 427: 'CAMERA_SNAP_CREATE_DELAY', 428: 'CAMERA_SNAP_CREATE_STEP', 434: 'CAMERA_TRANSCODING', 437: 'CAMERA_VIDEO_FRAME_RETRIEVE', 438: 'CAMERA_VIDEO_IMPORT', 439: 'CAMERA_VIDEO_RECORD_FPS', 455: 'CAPTION_CAROUSEL_SESSION_END', 468: 'CHAT_BUTTON_REPLY_TAP', 470: 'CHAT_CHAT_CREATE', 471: 'CHAT_CHAT_ERASE', 472: 'CHAT_CHAT_MEDIA_SAVE', 473: 'CHAT_CHAT_SAVE', 474: 'CHAT_CHAT_SCREENSHOT', 475: 'CHAT_CHAT_SEND', 477: 'CHAT_CHAT_UNSAVE', 478: 'CHAT_CHAT_VIEW', 479: 'CHAT_CONVERSATION_PIN', 481: 'CHAT_DRAWER_ACTION', 482: 'CHAT_DRAWER_TAB_LATENCY', 483: 'CHAT_DRAWER_TAB_SESSION', 485: 'CHAT_ERASE_MODE_UPDATE', 488: 'CHAT_MEDIA_CARD_ACTION', 493: 'CHAT_MISCHIEF_ADD', 494: 'CHAT_MISCHIEF_CREATE', 495: 'CHAT_MISCHIEF_LEAVE', 499: 'CHAT_NOTE_CREATE', 501: 'CHAT_PAGE_CHAT_CREATE_VIEW', 502: 'CHAT_PAGE_VIEW', 503: 'CHAT_SCREENSHOT_VIEW', 504: 'CHAT_SNAP_VIEW', 510: 'CLIENT_GENERATED_PUSH_NOTIFICATION_DISMISSED', 511: 'CLIENT_GENERATED_PUSH_NOTIFICATION_DISPLAYED', 513: 'CLIENT_GENERATED_PUSH_NOTIFICATION_REVOKED', 514: 'CLIENT_GENERATED_PUSH_NOTIFICATION_SCHEDULED', 515: 'CODEC_LEASING_ENGINE_EVENT', 520: 'COGNAC_ACTION_EVENT_BASE', 551: 'COGNAC_EVENT_BASE', 553: 'COGNAC_IMPRESSION', 569: 'COGNAC_OPEN', 585: 'COMMERCE_ACTION_EVENT_BASE', 588: 'COMMERCE_API_EVENT_BASE', 596: 'COMMERCE_BUTTON_ACTION_EVENT', 598: 'COMMERCE_CARD_ACTION_EVENT', 599: 'COMMERCE_CARD_CLOSE_EVENT', 603: 'COMMERCE_CARD_OPEN_EVENT', 605: 'COMMERCE_CONTACT_DETAILS_API_EVENT', 606: 'COMMERCE_CREDIT_CARD_API_EVENT', 614: 'COMMERCE_LINK_ACTION_EVENT', 620: 'COMMERCE_PAGE_ACTION_EVENT', 621: 'COMMERCE_PAGE_CLOSE_EVENT', 622: 'COMMERCE_PAGE_OPEN_EVENT', 624: 'COMMERCE_PICKER_CLOSE_EVENT', 625: 'COMMERCE_PICKER_ITEM_ACTION_EVENT', 626: 'COMMERCE_PICKER_OPEN_EVENT', 629: 'COMMERCE_PRODUCT_CHECKOUT_EVENT', 633: 'COMMERCE_REST_ACTION_EVENT', 635: 'COMMERCE_SHIPPING_ADDRESS_API_EVENT', 637: 'COMMERCE_STORE_CATEGORY_CLOSE_EVENT', 638: 'COMMERCE_STORE_CATEGORY_EVENT_BASE', 639: 'COMMERCE_STORE_CATEGORY_HEADER_TAP_EVENT', 640: 'COMMERCE_STORE_CATEGORY_OPEN_EVENT', 642: 'COMMERCE_STORE_PRODUCT_TILE_TAP_EVENT', 647: 'COMMERCE_VALIDATION_FAILURE_EVENT', 654: 'CONTACT_PAGE_END_EVENT', 657: 'CONTENT_RESOLVE', 661: 'CONTEXT_MENU_ACTION', 662: 'CONTEXT_MENU_BASE', 663: 'CONTEXT_MENU_DISMISS', 666: 'CONTEXT_MENU_PRESENT', 673: 'CRASH_PREPARE_ERROR', 674: 'CRASH_REPORT_ERROR', 682: 'CREATIVE_TOOLS_EDIT_END', 683: 'CREATIVE_TOOLS_EDIT_START', 685: 'CREATIVE_TOOLS_PICKER_CLOSE', 687: 'CREATIVE_TOOLS_PICKER_ITEM_PICK', 689: 'CREATIVE_TOOLS_PICKER_OPEN', 696: 'DATA_SAVER_DISABLE_EVENT', 698: 'DATA_SAVER_ENABLE_EVENT', 710: 'DEVICE_BENCHMARK', 713: 'DEVICE_STORAGE_DISK_USAGE', 716: 'DIRECT_EDIT_LOSS_EVENT', 717: 'DIRECT_SNAP_ACTION', 721: 'DIRECT_SNAP_CREATE', 723: 'DIRECT_SNAP_DISCARD', 725: 'DIRECT_SNAP_EDIT', 729: 'DIRECT_SNAP_PREVIEW', 733: 'DIRECT_SNAP_REPLAY_VIEW', 734: 'DIRECT_SNAP_SAVE', 735: 'DIRECT_SNAP_SAVE_LOSS', 736: 'DIRECT_SNAP_SCREENSHOT', 737: 'DIRECT_SNAP_SEND', 739: 'DIRECT_SNAP_VIEW', 744: 'DIRECT_STORY_SEND', 772: 'DISCOVER_FEED_ITEM_IMPRESSION', 775: 'DISCOVER_FEED_NETWORK_LATENCY', 781: 'DISCOVER_FEED_VIEW_READY_LATENCY', 784: 'DISCOVER_PUBLISHER_SUBSCRIBE', 785: 'DISCOVER_PUBLISHER_UNSUBSCRIBE', 794: 'DISCOVER_SNAP_LONGFORM_VIEW', 796: 'DISCOVER_SNAP_SCREENSHOT', 800: 'DISCOVER_SNAP_SHARE_SEND', 802: 'DISCOVER_SNAP_TOGGLE_SUBTITLES', 811: 'DISK_STORAGE_OVERALL_USAGE', 812: 'DISK_USAGE_METRICS', 819: 'DUMMY_EVENT_WITH_A_LIST_IN_IT', 823: 'DYNAMIC_MODULE_INSTALL_REQUEST', 840: 'EXPERIMENT_DEVICE_TREATMENT', 841: 'EXPERIMENT_USER_TREATMENT', 856: 'FEED_PAGE_OPEN', 857: 'FEED_PAGE_REFRESH', 858: 'FEED_PAGE_SCROLL', 860: 'FEED_PAGE_VIEW', 869: 'FIDELIUS_ACK_RETRY', 872: 'FIDELIUS_APP_OPEN', 873: 'FIDELIUS_BATCHED_OPS', 875: 'FIDELIUS_CLIENT_RETRY_INIT', 877: 'FIDELIUS_DB_OPERATION', 880: 'FIDELIUS_ENCRYPTED_FDU_LOAD_LATENCY', 882: 'FIDELIUS_FRIEND_ADDED', 883: 'FIDELIUS_GENERAL_ERROR', 885: 'FIDELIUS_GRAPH_READ', 886: 'FIDELIUS_IDENTITY_INIT', 888: 'FIDELIUS_IDENTITY_KEYS_OPERATION', 890: 'FIDELIUS_IDENTITY_RESTORED', 892: 'FIDELIUS_KEY_PROPAGATION', 894: 'FIDELIUS_NOT_READY', 896: 'FIDELIUS_OPS_LATENCY', 898: 'FIDELIUS_POST_SERVER_INIT', 901: 'FIDELIUS_SEK_CRYPTO_OPS', 903: 'FIDELIUS_SEK_DISK_OPS', 905: 'FIDELIUS_SERVER_BETA_MATCH', 906: 'FIDELIUS_SNAP_INVERSE_PHI', 907: 'FIDELIUS_SNAP_PHI', 910: 'FIDELIUS_USER_IDENTITY_CREATED', 912: 'FILTER_FILTER_SWIPE', 916: 'FILTER_LENS_DOWNLOAD', 917: 'FILTER_LENS_SPIN', 918: 'FILTER_LENS_SWIPE', 936: 'FRIEND_ACTION_END_EVENT', 947: 'FRIEND_FEED_READY', 949: 'FRIEND_INVITE_BUTTON_TAP', 952: 'FRIEND_WIDGET_ACTION', 962: 'GALLERY_ASSET_UPLOAD', 963: 'GALLERY_BACKUP_ERROR', 965: 'GALLERY_BROWSE_SCREENSHOT', 966: 'GALLERY_BROWSE_SNAP_VIEW', 967: 'GALLERY_BROWSE_STORY_VIEW', 968: 'GALLERY_BROWSE_VIEW_LATENCY', 971: 'GALLERY_CELL_VIEW', 972: 'GALLERY_COLLECTION_ACTION', 974: 'GALLERY_COLLECTION_BADGE', 977: 'GALLERY_COLLECTION_SAVE', 978: 'GALLERY_COLLECTION_SYNC', 982: 'GALLERY_DATA_DELETE_ATTEMPT', 984: 'GALLERY_DB_INIT', 985: 'GALLERY_EXCEPTION', 986: 'GALLERY_EXPORT_COMPLETE', 1003: 'GALLERY_PRIVATE_GALLERY_CHANGE_PASSCODE', 1004: 'GALLERY_PRIVATE_GALLERY_FINISH_SETUP', 1011: 'GALLERY_SAVE_SNAP_LOCATION_SETTINGS_ACTION', 1013: 'GALLERY_SAVE_START', 1021: 'GALLERY_SESSION_END', 1024: 'GALLERY_SKS_RETRIEVE_KEY', 1025: 'GALLERY_SNAP_ABANDON', 1032: 'GALLERY_SNAP_SAVE', 1033: 'GALLERY_SNAP_SEND', 1036: 'GALLERY_SNAP_SHARE', 1037: 'GALLERY_SNAP_UPLOAD', 1038: 'GALLERY_STORY_CREATE', 1039: 'GALLERY_STORY_OPERATION', 1044: 'GALLERY_THUMBNAIL_DISPLAY_LATENCY', 1077: 'GEOFILTER_ATTACHMENT_VIEW', 1082: 'GEOFILTER_DIRECT_SNAP_PREVIEW', 1083: 'GEOFILTER_DIRECT_SNAP_SAVE', 1084: 'GEOFILTER_DIRECT_SNAP_SEND', 1085: 'GEOFILTER_DIRECT_SNAP_VIEW', 1086: 'GEOFILTER_GALLERY_BROWSE_SNAP_VIEW', 1087: 'GEOFILTER_GALLERY_SNAP_SEND', 1088: 'GEOFILTER_GEOFILTER_ACTION', 1090: 'GEOFILTER_GEOFILTER_SWIPE', 1093: 'GEOFILTER_GEOLENS_SESSION', 1097: 'GEOFILTER_LENS_OPTION_SWIPE', 1098: 'GEOFILTER_LENS_UNLOCK', 1113: 'GEOFILTER_STORY_SNAP_POST', 1115: 'GEOFILTER_STORY_SNAP_VIEW', 1121: 'GEOLOCATION_LOCATION_DATA_READY', 1129: 'GROUP_STORY_CREATE', 1134: 'GROUP_STORY_DELETE', 1140: 'GROWTH_PUBLICPROFILE_PAGE_VIEW', 1141: 'GROWTH_STORY_STORY_VIEW', 1183: 'IN_SETTING_SUPPORT_ITEM_CLICK', 1187: 'INVITE_ACCEPT', 1188: 'INVITE_CREATE', 1202: 'LEGAL_PROMPT_EVENT', 1206: 'LENS_BUTTON_BADGE_SHOWN', 1209: 'LENS_BUTTON_SHOWN', 1210: 'LENS_BUTTON_TAPPED', 1217: 'LENS_CUSTOM_EVENT', 1220: 'LENS_EXPLORER_PAGE_READY_EVENT', 1221: 'LENS_EXPLORER_SESSION_EVENT', 1224: 'LENS_FAVORITE_BUTTON_ACTION', 1227: 'LENS_HANDLED_EXCEPTION', 1229: 'LENS_INFO_CARD_ACTION', 1231: 'LENS_INFO_CARD_OPEN', 1234: 'LENS_OPTION_SWIPE', 1235: 'LENS_POSSIBLE_CRASH', 1236: 'LENS_RENDERING_PERF_SNAPSHOT', 1291: 'LIST_UPDATE', 1292: 'LOAD_MESSAGE', 1300: 'LOGIN_FLOW_PAGE_VIEW', 1301: 'LOGIN_FLOW_START', 1307: 'LOGIN_SIGNUP_FLOW_START', 1309: 'LOGIN_STATE_TRANSITION', 1310: 'LOGOUT_DIALOG_ACTION', 1313: 'LOGOUT_UPSELL_PAGE_ACTION', 1321: 'MAP_BROWSE_ACTION', 1323: 'MAP_BUTTON_TAP', 1325: 'MAP_COMPASS_ACTION', 1326: 'MAP_EMBEDDED_MAP_VIEW', 1343: 'MAP_LOCATION_PERMISSION_DIALOG_SHOWN', 1346: 'MAP_MAP_CLOSE', 1347: 'MAP_MAP_FRIEND_LOAD', 1348: 'MAP_MAP_OPEN', 1349: 'MAP_MAP_READY', 1350: 'MAP_MAP_RENDER_PERFORMANCE', 1351: 'MAP_ONBOARDING_OPEN', 1354: 'MAP_PAGE_VIEW', 1363: 'MAP_SCREENSHOT_CAPTURE', 1365: 'MAP_SHARE_LOCATION_PROMPT_ACTION', 1366: 'MAP_SHARE_LOCATION_PROMPT_OPEN', 1369: 'MAP_SHARE_LOCATION_TAPPED', 1374: 'MAP_STATUS_CLOSE', 1376: 'MAP_STATUS_OPEN', 1377: 'MAP_STATUS_OPTION_SET', 1378: 'MAP_STATUS_OPTION_TAP', 1383: 'MAP_TAP_TO_PLAY_LATENCY', 1395: 'MAP_TTP_ACTION', 1397: 'MAP_USER_LOCATION_SHARING_SETTING', 1398: 'MAP_USER_VIEW', 1399: 'MAP_VIEWPORT_LOADED', 1400: 'MDP_MEDIA_ORCHESTRATION', 1413: 'MEDIA_QUALITY_SURVEY_EVENT', 1418: 'MEMORIES_SEARCH_QUERY', 1472: 'NETWORK_REQUEST', 1476: 'NETWORK_STREAMING', 1485: 'NOTIFICATION_DISPLAYED', 1492: 'NOTIFICATION_SERVICE_EXTENSION_EXECUTION', 1494: 'NOTIFICATION_SETTINGS_PAGE_VIEW', 1496: 'NOTIFICATIONS_SETTING_PANEL_EXIT', 1500: 'OFF_PLATFORM_SHARE', 1525: 'ONE_TAP_LOGIN_ATTEMPT', 1526: 'ONE_TAP_LOGIN_OPT_IN_DIALOG', 1532: 'OPERA_SNAP_PLAYBACK', 1533: 'OPERA_SNAP_PLAYBACK_SESSION', 1566: 'PAGE_PAGE_VIEW', 1572: 'PAGE_SENDTO_SESSION_END', 1584: 'PERC_M_L_MODEL_INFERENCE_LATENCY', 1586: 'PERC_M_L_MODEL_WARMUP_LATENCY', 1590: 'PERMISSION_PRE_PROMPT_RESPONSE', 1592: 'PERMISSION_PROMPT_RESPONSE', 1599: 'PLACES_PLACE_PROFILE_ACTION', 1600: 'PLACES_PLACE_PROFILE_CLOSE', 1601: 'PLACES_PLACE_PROFILE_OPEN', 1602: 'PLACES_POPULARITY_ACTION', 1607: 'PLAYBACK_ERROR', 1611: 'PLAYBACK_INTENT_TO_NEXT', 1657: 'PRESENCE_SESSION_END', 1661: 'PREVIEW_LOAD_LATENCY', 1662: 'PREVIEW_PAGE_VIEW', 1664: 'PREVIEW_STICKER_TAB_LATENCY', 1667: 'PREVIEW_VISIBLE_SAVE_LATENCY', 1735: 'PROFILING_METRICS_EVENT', 1737: 'PUBLICPROFILE_ITEM_ACTION', 1738: 'PUBLICPROFILE_ITEM_IMPRESSION', 1739: 'PUBLICPROFILE_MANAGE_ITEM_ACTION', 1740: 'PUBLICPROFILE_MANAGE_PAGE_OPEN', 1741: 'PUBLICPROFILE_MANAGE_PAGE_VIEW', 1742: 'PUBLICPROFILE_PAGE_OPEN', 1743: 'PUBLICPROFILE_PAGE_VIEW', 1744: 'PUBLISHER_STORY_HIDE', 1771: 'RATING_PRE_PROMPT_DIALOG_ACTION', 1773: 'RATING_PRE_PROMPT_DIALOG_VIEW', 1775: 'RECEIVE_MESSAGE', 1786: 'REGISTRATION_FEATURE_AGE_REJECT', 1788: 'REGISTRATION_FEATURE_FIELD_AUTOFILL', 1789: 'REGISTRATION_FEATURE_FIELD_AUTOFILL_EDIT', 1798: 'REGISTRATION_FLOW_EVENT', 1801: 'REGISTRATION_PAGE_REACH', 1802: 'REGISTRATION_PAGE_VIEW', 1804: 'REGISTRATION_RESPONSE_CHANGE_EMAIL', 1807: 'REGISTRATION_RESPONSE_REGISTER', 1808: 'REGISTRATION_RESPONSE_SET_PHONE', 1811: 'REGISTRATION_RESPONSE_SUGGEST_USERNAME', 1812: 'REGISTRATION_RESPONSE_VERIFY_PHONE', 1815: 'REGISTRATION_USER_ACTION', 1817: 'REGISTRATION_USER_ADD_ALL_FRIENDS', 1821: 'REGISTRATION_USER_COMPLETE', 1822: 'REGISTRATION_USER_CONFIRM_TERMINATE_SIGNUP_DIALOG', 1823: 'REGISTRATION_USER_CONTACT_FIND_SUCCESS', 1825: 'REGISTRATION_USER_CONTACT_PAGEVIEW', 1826: 'REGISTRATION_USER_CONTACT_PERMISSION_DENY', 1827: 'REGISTRATION_USER_CONTACT_PERMISSION_GRANT', 1831: 'REGISTRATION_USER_CONTACT_SKIP', 1832: 'REGISTRATION_USER_CONTACT_SKIP_DIALOG', 1833: 'REGISTRATION_USER_CREATE_ACCOUNT', 1834: 'REGISTRATION_USER_DISPLAY_NAME_PAGEVIEW', 1835: 'REGISTRATION_USER_EMAIL_FAIL', 1836: 'REGISTRATION_USER_EMAIL_SUCCESS', 1837: 'REGISTRATION_USER_FIND_FRIENDS', 1845: 'REGISTRATION_USER_GRANT_CONTACTS_PERMISSION', 1846: 'REGISTRATION_USER_INITIAL_INFO_FAIL', 1847: 'REGISTRATION_USER_INITIAL_INFO_SUCCESS', 1850: 'REGISTRATION_USER_LOGIN_PAGEVIEW', 1852: 'REGISTRATION_USER_ONE_TAP_LOGIN_PAGE_VIEW', 1853: 'REGISTRATION_USER_PHONE_ATTEMPT', 1855: 'REGISTRATION_USER_PHONE_ATTEMPT_WITH_CODE', 1856: 'REGISTRATION_USER_PHONE_FAIL', 1857: 'REGISTRATION_USER_PHONE_PAGEVIEW', 1858: 'REGISTRATION_USER_PHONE_SKIP', 1859: 'REGISTRATION_USER_PHONE_SUCCESS', 1860: 'REGISTRATION_USER_PHONE_VERIFICATION_CODE_PAGEVIEW', 1863: 'REGISTRATION_USER_SET_EMAIL', 1864: 'REGISTRATION_USER_SET_PHONE', 1865: 'REGISTRATION_USER_SET_SEARCHABILITY', 1866: 'REGISTRATION_USER_SIGNUP_BIRTHDAY_PAGEVIEW', 1867: 'REGISTRATION_USER_SIGNUP_EMAIL_PAGEVIEW', 1868: 'REGISTRATION_USER_SIGNUP_PAGEVIEW', 1869: 'REGISTRATION_USER_SIGNUP_PASSWORD_PAGEVIEW', 1872: 'REGISTRATION_USER_SPLASH_SCREEN_PAGEVIEW', 1874: 'REGISTRATION_USER_STATE_TRANSITION', 1875: 'REGISTRATION_USER_SUCCESS', 1878: 'REGISTRATION_USER_USERNAME_PAGE_VIEW', 1880: 'REGISTRATION_USER_VERIFY_PHONE', 1883: 'REMOVE_ONE_TAP_LOGIN_USER_DIALOG', 1935: 'SEARCHMEDIA_LATENCY', 1936: 'SEARCHRANKING_ACTION', 1938: 'SEARCHRANKING_LATENCY', 1939: 'SEARCHRANKING_QUERY', 1940: 'SEARCHRANKING_RESULT_ON_SCREEN', 1941: 'SEARCHRANKING_RESULTS', 1947: 'SEND_MESSAGE', 1953: 'SEND_MESSAGE_STORY_POST', 1956: 'SEND_TO_LATENCY', 1957: 'SEND_TO_PAGE_VIEW', 1963: 'SERVER_GENERATED_PUSH_NOTIFICATION_OPENED', 1968: 'SETTING_BITMOJI_AVATAR_EXIT', 1969: 'SETTING_BITMOJI_AVATAR_SAVE', 1970: 'SETTING_BITMOJI_EDIT', 1972: 'SETTING_BITMOJI_OUTFIT_CANCEL', 1973: 'SETTING_BITMOJI_OUTFIT_CHANGE', 1974: 'SETTING_BITMOJI_SELFIE_ACTION', 1975: 'SETTING_BITMOJI_SELFIE_CANCEL', 1976: 'SETTING_BITMOJI_SELFIE_CHANGE', 1977: 'SETTING_BITMOJI_VIEW', 1988: 'SHADER_LOADING', 1994: 'SHAKE_PROMPT_CLICK', 1995: 'SHAKE_REPORT_CANCEL', 1996: 'SHAKE_REPORT_CREATE', 1999: 'SHAKE_REPORT_START', 2005: 'SHAKE_TO_REPORT_SETTING_ENABLE', 2015: 'SHOPPING_SELECTION_STATE_EVENT', 2019: 'SNAP_ACCESS_TOKEN_FETCH', 2022: 'SNAP_BUTTON_ADD_RECIPIENT_TAP', 2023: 'SNAP_BUTTON_ADD_RECIPIENT_VIEW', 2029: 'SNAP_CAPTURE_TO_PREVIEW_DELAY', 2035: 'SNAP_KIT_USER_AUTHORIZE', 2036: 'SNAP_KIT_USER_CONNECT', 2037: 'SNAP_KIT_USER_REAUTHORIZE', 2038: 'SNAP_KIT_USER_REMOVE', 2042: 'SNAP_RECORDING_DELAY', 2044: 'SNAP_SEND_TO_CELL_VIEW', 2045: 'SNAP_SESSION_NETWORK_FETCH', 2097: 'SPECTACLES_CAMERA_METADATA_LATENCY', 2100: 'SPECTACLES_CAMERA_SUBSCRIPTION_EVENT', 2103: 'SPECTACLES_CONNECTION_FAILURE', 2104: 'SPECTACLES_CONNECTION_START', 2105: 'SPECTACLES_CONNECTION_SUCCESS', 2106: 'SPECTACLES_CONTENT_CAPTURE', 2107: 'SPECTACLES_CONTENT_CAPTURE_ERROR', 2110: 'SPECTACLES_CONTEXT_NOTIFICATION_CHANGE', 2111: 'SPECTACLES_CONTEXT_NOTIFICATION_DISABLE', 2112: 'SPECTACLES_CONTEXT_NOTIFICATION_ENABLE', 2113: 'SPECTACLES_CONTEXT_NOTIFICATION_EVENT_BASE', 2114: 'SPECTACLES_DEBUG_REPORT', 2115: 'SPECTACLES_DEPTH', 2120: 'SPECTACLES_DEVICE_STATUS', 2127: 'SPECTACLES_FIRMWARE_UPDATE_BACKGROUND_SCHEDULE', 2128: 'SPECTACLES_FIRMWARE_UPDATE_CHECK', 2132: 'SPECTACLES_FIRMWARE_UPDATE_FAILURE', 2134: 'SPECTACLES_FIRMWARE_UPDATE_FLASH_START', 2135: 'SPECTACLES_FIRMWARE_UPDATE_PATCH_START', 2136: 'SPECTACLES_FIRMWARE_UPDATE_PATCHED', 2137: 'SPECTACLES_FIRMWARE_UPDATE_PROMPT', 2139: 'SPECTACLES_FIRMWARE_UPDATE_REVERT_REQUIRED', 2140: 'SPECTACLES_FIRMWARE_UPDATE_REVERTED', 2141: 'SPECTACLES_FIRMWARE_UPDATE_SHOW', 2142: 'SPECTACLES_FIRMWARE_UPDATE_START', 2143: 'SPECTACLES_FIRMWARE_UPDATE_SUCCESS', 2144: 'SPECTACLES_FIRMWARE_UPDATE_TRANSFER_START', 2145: 'SPECTACLES_FIRMWARE_UPDATE_TRANSFERRED', 2159: 'SPECTACLES_HERMOSA_WIFI_FAILURE', 2160: 'SPECTACLES_HERMOSA_WIFI_START', 2162: 'SPECTACLES_HERMOSA_WIFI_SUCCESS', 2177: 'SPECTACLES_MAGIC_MOMENT', 2178: 'SPECTACLES_NRF_NOTIFICATION', 2182: 'SPECTACLES_ONBOARDING_EXIT', 2185: 'SPECTACLES_ONBOARDING_PAGE_CHANGE', 2187: 'SPECTACLES_ONBOARDING_START', 2188: 'SPECTACLES_PAIRING_BACKUP_DETECTED', 2190: 'SPECTACLES_PAIRING_BLE_CONNECTED', 2192: 'SPECTACLES_PAIRING_BLE_SYNCED', 2193: 'SPECTACLES_PAIRING_CANCEL', 2194: 'SPECTACLES_PAIRING_FAILURE', 2196: 'SPECTACLES_PAIRING_NAME_CHANGE', 2197: 'SPECTACLES_PAIRING_NAME_DIALOG', 2198: 'SPECTACLES_PAIRING_NEED_HELP_BUTTON_CLICK', 2199: 'SPECTACLES_PAIRING_RETRY', 2201: 'SPECTACLES_PAIRING_START', 2202: 'SPECTACLES_PAIRING_SUCCESS', 2205: 'SPECTACLES_PAIRING_TROUBLESHOOT_DIALOG_HELP_CLICK', 2206: 'SPECTACLES_PAIRING_TROUBLESHOOT_DIALOG_KEEP_PAIRING_CLICK', 2207: 'SPECTACLES_PAIRING_TROUBLESHOOT_DIALOG_SHOW', 2211: 'SPECTACLES_PREVIEW_LOAD_LATENCY', 2212: 'SPECTACLES_PREVIEW_SESSION_FPS', 2214: 'SPECTACLES_SETTINGS_ACTION', 2217: 'SPECTACLES_SETTINGS_DEVICE_ACTION', 2218: 'SPECTACLES_SETTINGS_LOCATION_DISABLE', 2219: 'SPECTACLES_SETTINGS_LOCATION_ENABLE', 2222: 'SPECTACLES_SNAP_BOOMBOX_VIEW', 2223: 'SPECTACLES_SNAP_CUSTOM_EXPORT', 2226: 'SPECTACLES_STARTUP_LATENCY', 2227: 'SPECTACLES_STORY_BOOMBOX_VIEW', 2228: 'SPECTACLES_SYSTEM_STATS', 2229: 'SPECTACLES_TRANSCODE_ERROR', 2230: 'SPECTACLES_TRANSCODE_LATENCY', 2233: 'SPECTACLES_TRANSFER_FILE_TRANSFER', 2236: 'SPECTACLES_TRANSFER_SESSION_COMPLETE', 2237: 'SPECTACLES_TRANSFER_SESSION_INTERRUPT', 2238: 'SPECTACLES_TRANSFER_SESSION_START', 2245: 'SPEECH_SERVICE_PERF_SNAPSHOT', 2247: 'SPONSORED_UNLOCKABLE_REPORT', 2256: 'STICKER_PICKER_PICK', 2258: 'STICKER_PICKER_SEARCH', 2259: 'STICKER_PICKER_SESSION', 2262: 'STICKER_PREVIEW', 2274: 'STORY_AD_LONGFORM_VIEW', 2275: 'STORY_AD_REPORT', 2279: 'STORY_AD_SKIP', 2280: 'STORY_AD_VIEW', 2312: 'STORY_FEED_ITEM_ACTION', 2313: 'STORY_FEED_ITEM_ACTION_CRITICAL', 2314: 'STORY_FEED_ITEM_IMP', 2317: 'STORY_FEED_ITEM_LONG_IMP', 2320: 'STORY_FEED_ITEM_VIEW_SESSION', 2321: 'STORY_FEED_ITEM_VIEW_SESSION_CRITICAL', 2326: 'STORY_INTERSTITIAL_VIEW', 2351: 'STORY_SNAP_DELETE', 2353: 'STORY_SNAP_POST', 2361: 'STORY_SNAP_VIEW', 2372: 'STORY_STORY_MANAGEMENT_VIEW', 2374: 'STORY_STORY_POST', 2378: 'STORY_STORY_VIEW', 2393: 'STREAK_CLIENT_EVENT', 2406: 'TALK_CALL_ATTEMPT', 2407: 'TALK_CALL_LEG', 2409: 'TALK_CALL_REQUEST', 2412: 'THIRD_PARTY_PAYLOAD_CREATE', 2429: 'UNIFIED_CAMERA_ACTION', 2430: 'UNIFIED_PROFILE_ACTION', 2431: 'UNIFIED_PROFILE_ACTION_MENU_PAGE_EXIT', 2432: 'UNIFIED_PROFILE_ACTION_MENU_PAGE_VIEW', 2434: 'UNIFIED_PROFILE_BASE_CHARM_EVENT', 2435: 'UNIFIED_PROFILE_BASE_EVENT', 2436: 'UNIFIED_PROFILE_CHARM_ATTAIN', 2438: 'UNIFIED_PROFILE_CHARM_DETAIL_IMPRESSION', 2439: 'UNIFIED_PROFILE_CHARM_DETAIL_VIEW', 2440: 'UNIFIED_PROFILE_CHARM_HIDE', 2441: 'UNIFIED_PROFILE_CHAT_MEDIA_GALLERY_OPEN_LATENCY', 2442: 'UNIFIED_PROFILE_CHAT_MEDIA_SESSION', 2443: 'UNIFIED_PROFILE_CHAT_MEDIA_VIEW', 2446: 'UNIFIED_PROFILE_PAGE_EXIT', 2447: 'UNIFIED_PROFILE_PAGE_VIEW', 2450: 'UNIFIED_RENDERING_MODEL_EVENT', 2458: 'USER_IDENTITY_BITMOJI_DEEP_LINK', 2459: 'USER_IDENTITY_BITMOJI_REGISTRATION_ATTEMPT', 2460: 'USER_IDENTITY_BITMOJI_REGISTRATION_EXIT', 2461: 'USER_IDENTITY_BITMOJI_REGISTRATION_EXIT_TO_LIVE_MIRROR', 2462: 'USER_IDENTITY_BITMOJI_REGISTRATION_SELECT_GENDER', 2463: 'USER_IDENTITY_BITMOJI_REGISTRATION_STEP', 2464: 'USER_IDENTITY_BITMOJI_REGISTRATION_SUCCESS', 2465: 'USER_IDENTITY_BITMOJI_REGISTRATION_VIEW', 2466: 'USER_IDENTITY_BITMOJI_UNLINK', 2476: 'USER_PHONE_VERIFICATION_PHONE_SUCCESS', 2480: 'USER_PROFILE_UPDATE', 2482: 'USER_SAFETY_NET_ACTION', 2505: 'VIDEO_RECORDING_METRICS', 2526: 'WEB_VIEW_SESSION', 2532: 'APP_RECOMMENDATION_CLICK_APP_EVENT', 2533: 'APP_RECOMMENDATION_ENTER_EVENT', 2554: 'COGNAC_NOT_ENOUGH_TOKENS', 2556: 'COGNAC_PROMOTION_ACTION', 2557: 'COGNAC_PURCHASE_ITEM', 2558: 'COGNAC_PURCHASE_PROCESSING', 2559: 'COGNAC_PURCHASE_TOKEN_ATTEMPT', 2560: 'COGNAC_PURCHASE_TOKEN_COMPLETE', 2561: 'COGNAC_SHOP_CLOSE', 2562: 'COGNAC_SHOP_IMPRESSION', 2564: 'COGNAC_SHOP_OPEN', 2565: 'COGNAC_SUPPORT_TAP', 2577: 'EXIT_STATE_POST_CAPTURE_EVENT', 2581: 'GALLERY_SNAP_FAVORITE', 2583: 'MAP_ACTIVITY_CARD_ACTION', 2585: 'MAP_ACTIVITY_CARD_VIEW', 2598: 'MUSIC_SOUND_RECORD_ACTION', 2600: 'MUSIC_SOUND_RECORD_SAVE_FAIL', 2601: 'MUSIC_SOUND_RECORD_SAVE_SUCCESS', 2621: 'SPECTACLES_HTTP_REQUEST_EVENT', 2623: 'SPECTACLES_HTTP_RESPONSE_EVENT', 2624: 'TALK_CALL_CONNECTIVITY', 2625: 'TALK_CALL_PERFORMANCE', 2630: 'APP_HISTORICAL_EXIT_INFO', 2631: 'AURA_BIRTH_INFO_ACTION', 2633: 'AURA_OPERA_ACTION', 2635: 'AURA_OPERA_SESSION', 2636: 'AURA_OPERA_SNAP_VIEW', 2638: 'AURA_SESSION', 2649: 'PLACES_REPORT_AN_ISSUE', 2651: 'PLACES_SUGGEST_EDIT', 2656: 'SNAP_KIT_PROFILE_DEEPLINK_ERROR', 2664: 'SPECTACLES_FPS', 2665: 'CREATIVE_TOOLS_DELETE', 2666: 'CREATIVE_TOOLS_PICKER_TAB_VIEW', 2667: 'SHARE_EXTENSION_OPEN', 2668: 'SHARE_EXTENSION_SEND', 2673: 'SPECTACLES_HERMOSA_DEPTH_PROCESSING_EVENT', 2680: 'SPECTACLES_PROXY_START', 2681: 'SPECTACLES_PROXY_STOPPED', 2682: 'SPECTACLES_PROXY_USAGE_REPORT', 2684: 'ONBOARDING_EDUCATION_EVENT', 2688: 'IN_APP_REPORTING_CONTEXT_DROPOUT', 2689: 'IN_APP_REPORTING_CONTEXT_VIEW', 2690: 'IN_APP_REPORTING_REASON_SELECT', 2691: 'IN_APP_REPORTING_REASON_SUBMIT', 2692: 'IN_APP_REPORTING_REASONS_DROPOUT', 2693: 'IN_APP_REPORTING_REASONS_VIEW', 2713: 'FEATURE_DEX_LOAD', 2719: 'LENS_REMOTE_ASSET_DOWNLOAD', 2721: 'PLACES_SUGGEST_PLACE', 2723: 'MEDIA_PLAYER_ITEM_EVENT', 2724: 'ARGOS_CLIENT_EVENT', 2728: 'CHAT_SNAP_BATCH_SAVE', 2733: 'COGNAC_TRAY_ADD_MINI', 2734: 'COGNAC_TRAY_CELL_TAP', 2736: 'COGNAC_TRAY_EVENT_BASE', 2738: 'COGNAC_TRAY_REMOVAL_MINI', 2739: 'COGNAC_TRAY_SESSION_CONTENT_LOAD', 2740: 'COGNAC_TRAY_SESSION_END', 2741: 'COGNAC_TRAY_SESSION_START', 2746: 'CAMERA_CAPABILITY_EVENT', 2748: 'SNAP_OS_LENS_LAUNCH_EVENT', 2751: 'SNAP_OS_LENS_PROCESSING_EVENT', 2753: 'SNAP_OS_LENSES_BATCH_PROCESSING_EVENT', 2754: 'SNAP_OS_SERVICE_CONNECTION_EVENT', 2764: 'MAP_PLATFORM_ACTION', 2766: 'MAP_PLATFORM_VIEW', 2798: 'GALLERY_SLOW_LOAD', 2800: 'GALLERY_SNAP_TRANSCODE', 2807: 'MAP_PLACES_TRAY_ACTION', 2809: 'MAP_PLACES_TRAY_CLOSE', 2810: 'MAP_PLACES_TRAY_OPEN', 2819: 'BLOOPS_ONBOARD_CARD', 2843: 'CAMERA_RECORDING_DELAY', 2845: 'MAP_LENS_MARKER_TRAY_ACTION', 2846: 'MAP_LENS_MARKER_TRAY_CLOSE', 2847: 'MAP_LENS_MARKER_TRAY_OPEN', 2848: 'CONTEXT_SESSION_VIEW', 2852: 'COGNAC_PURCHASE_ITEM_ATTEMPT', 2864: 'BITMOJI_AVATAR_TRAIT_ACTION', 2865: 'LENS_EXPLORER_FEED_ITEM_ACTION_CRITICAL', 2867: 'LENS_EXPLORER_FEED_ITEM_IMP', 2869: 'LENS_EXPLORER_FEED_ITEM_LONG_IMP', 2871: 'LENS_EXPLORER_PAGE_OPEN', 2873: 'LENS_EXPLORER_PAGE_VIEW', 2874: 'SNAP_OS_LOCATION_SERVICE_EVENT', 2877: 'SPECTACLES_HERMOSA_PROXY_START_SETUP', 2878: 'SPECTACLES_HERMOSA_PROXY_STARTED_FAILURE', 2880: 'SPECTACLES_HERMOSA_PROXY_STARTED_SUCCESS', 2882: 'SPECTACLES_HERMOSA_PROXY_STOPPED', 2883: 'UNIFIED_MEDIA_PLAYER_EVENT', 2890: 'SIM_CARD_STATUS', 2897: 'SAVED_LOGIN_INFO_ACTION', 2903: 'CONNECTED_LENS_ACTION_SNAPCODE_SCANNED', 2904: 'CONNECTED_LENS_ACTIVE', 2908: 'CONNECTED_LENS_SESSION_ACTION_CLOSE_ATTEMPT', 2909: 'CONNECTED_LENS_SESSION_CLOSE_SUCCESS', 2915: 'CONNECTED_LENS_START', 2938: 'SNAP_OS_CAMERA_SCAN', 2942: 'SNAP_OS_LENS_PERSONALIZATION', 2944: 'SNAP_OS_LENS_PERSONALIZATION_FETCH', 2946: 'AD_PREFETCH_REQUEST_INFO', 2948: 'FRIEND_PAGE_EXIT', 2950: 'FRIEND_PAGE_VIEW', 2957: 'SHARED_STORY_INVITE', 2959: 'CREATIVE_TOOLS_PICKER_ACTION', 2963: 'ONE_TAP_LOGIN_FAILURE', 2965: 'COMMERCE_PRODUCT_IMPRESSION', 2970: 'ARGOS_TOKEN_REFRESH', 2977: 'CAMERA_SHORTCUT_ENABLE', 2979: 'CAMERA_SHORTCUT_TAP', 2984: 'MAP_PLACES_VIEWPORT_LOADED', 2986: 'ONE_TAP_LOGIN_FAILURE_DIALOG', 2990: 'FRIEND_SUGGESTION_FETCH', 2998: 'MAP_PLACES_PLACE_PIN_ACTION', 3006: 'MEDIA_PLAYER_FRAME_EVENT', 3007: 'AD_INSERT_EVALUATION', 3011: 'AD_LIFECYCLE_WATERMARK_V2', 3017: 'COGNAC_TRAY_ALL_MINIS_SESSION_END', 3018: 'COGNAC_TRAY_ALL_MINIS_SESSION_START', 3021: 'SNAP_KIT_CREATE_BITMOJI_EVENT', 3023: 'SNAP_CREATION_LOSS', 3026: 'SCREENSHOTS_TAB_SESSION', 3027: 'PASSWORD_DETECT_LATENCY', 3028: 'PASSWORD_DETECTED', 3029: 'PASSWORD_HASH_DISK_OPS', 3032: 'PASSWORD_HASH_LOAD', 3059: 'CAMERA_OPEN_FIX_EVENT', 3063: 'UNIFIED_PROFILE_FLATLAND_IDENTITY_VIEW', 3064: 'UNIFIED_PROFILE_FLATLAND_POSE_PICKER_SESSION', 3082: 'DATA_PIPELINE_HEALTH', 3084: 'COMMERCE_PRODUCT_TAP', 3099: 'BOLT_UPLOADER_CLIENT', 3103: 'TO_SNAPPABLE_ATTEMPT', 3104: 'TO_SNAPPABLE_BASE', 3105: 'TO_SNAPPABLE_FAILURE', 3107: 'TO_SNAPPABLE_INTERRUPT', 3109: 'TO_SNAPPABLE_SUCCESS', 3110: 'TO_SNAPPABLE_TERMINATE_BASE', 3114: 'COGNAC_GIFT_SELECT', 3115: 'COGNAC_GIFT_SEND_ATTEMPT', 3116: 'COGNAC_GIFT_SHOP_CLOSE', 3117: 'COGNAC_GIFT_SHOP_OPEN', 3118: 'COGNAC_GIFTING_COMPLETE', 3125: 'MAP_LAYER_ACTION', 3127: 'MAP_LAYER_CLOSE', 3131: 'MAP_LAYER_OPEN', 3132: 'MAP_LAYER_PICKER_ACTION', 3136: 'SPECTACLES_GALLERY_OPEN', 3137: 'COGNAC_GIFT_IMPRESSION', 3138: 'COGNAC_SHOP_BANNER_IMPRESSION', 3139: 'COGNAC_SHOP_BANNER_TAP', 3140: 'SPECTACLES_CONTENT_PAGE_ACTION_COMPLETE', 3143: 'SPECTACLES_CONTENT_PAGE_ACTION_START', 3144: 'SPECTACLES_CONTENT_PAGE_LOAD_COMPLETE', 3148: 'BITMOJI_AVATAR_BUILDER_PAGE_VIEW', 3155: 'CONTACTS_INVITES_PAGE_END', 3156: 'CONTACTS_INVITES_PAGE_VIEW', 3160: 'CREATIVE_TOOLS_CAMERA_ACTION', 3162: 'STORY_PROFILE_ITEM_ACTION', 3163: 'STORY_PROFILE_PAGE_OPEN', 3164: 'STORY_PROFILE_PAGE_VIEW', 3166: 'COMMERCE_HERO_SESSION_CLOSE', 3175: 'MAP_LIVE_LOCATION_SHARING_VIEWED', 3184: 'AUTHENTICATION_FLOW_PAGE_VIEW', 3185: 'AUTHENTICATION_STATE_TRANSITION', 3189: 'MUSIC_PICKER_ACTION_FAIL', 3191: 'MUSIC_PICKER_LOAD_LATENCY', 3195: 'MAGIC_LOGIN_PAD_ACTION', 3204: 'PREVIEW_NOTIFICATION_BANNER_DISMISS', 3205: 'PREVIEW_NOTIFICATION_BANNER_DISPLAY', 3209: 'REMOTE_API_AUTH_FLOW_FAILED', 3211: 'REMOTE_API_AUTH_FLOW_STARTED', 3212: 'REMOTE_API_AUTH_FLOW_SUCCEEDED', 3213: 'REMOTE_API_AUTH_TOKEN_ERROR', 3216: 'REMOTE_API_AUTH_TOKEN_FOUND', 3217: 'REMOTE_API_AUTH_TOKEN_NOT_AVAILABLE', 3245: 'MEDIA_PLAYER_SEEK_EVENT', 3252: 'MUSIC_TRACK_EDITOR_ACTION', 3253: 'MUSIC_TRACK_PLAYBACK', 3269: 'SNAP_OS_LOCKSCREEN_DISMISS', 3271: 'SNAP_OS_LOCKSCREEN_UNLOCK_ATTEMPT', 3273: 'SPECTACLES_DEVICE_SECURITY_SETTINGS', 3288: 'PUBLICPROFILE_MANAGE_STORY_REPLY_ACTION', 3292: 'CAMERA_FPS', 3293: 'CAMERA_VIEW_FINDER_FPS', 3297: 'MAP_PLACE_PROFILE_READY', 3298: 'SNAP_OS_LENS_PUSH_EVENT', 3301: 'COGNAC_TRAY_HIDE_H_N_ITEM', 3305: 'SCAN_SESSION_QUERY_SNAPCODE_USECASE_DISPLAYED', 3316: 'QUICK_TAP_AUTH_UPDATE', 3320: 'CUSTOM_STORY_ITEM_ACTION', 3322: 'CUSTOM_STORY_ITEM_IMP', 3324: 'LOCKSCREEN_APPLICATION_CLOSE', 3325: 'LOCKSCREEN_APPLICATION_OPEN', 3327: 'STICKER_EDITOR_CHANGE_MODE', 3328: 'STICKER_EDITOR_CROP_COMPLETE', 3333: 'LOCK_SCREEN_TAP_TO_OPEN_APP', 3335: 'CHAT_VOICE_NOTE_PLAYBACK', 3337: 'CHANGE_USERNAME_FLOW_ACTION_EVENT', 3338: 'CHANGE_USERNAME_PAGE_VIEW_EVENT', 3340: 'CHANGE_USERNAME_RESPONSE_EVENT', 3341: 'BITMOJI_AVATAR_SHARE_OUTFIT_SEND', 3342: 'BITMOJI_AVATAR_SHARE_OUTFIT_TAP', 3354: 'FRIEND_SUGGESTIONS_POPUP_EVENT', 3362: 'UNIFIED_PROFILE_FLATLAND_TOAST_DISPLAYED', 3368: 'QUICK_TAP_STATUS', 3371: 'REMOTE_API_REQUEST_SENT', 3372: 'REMOTE_API_RESPONSE_FAILED', 3373: 'REMOTE_API_RESPONSE_SUCCEEDED', 3374: 'BLOOPS_CAMEOS_VIEW', 3393: 'CAMERA_ROLL_SNAPCODE_ATTEMPTED', 3394: 'LEGACY_SNAPCODE_MODAL_DISPLAYED', 3395: 'LEGACY_SNAPCODE_MODAL_METADATA_FETCHED', 3396: 'LEGACY_SNAPCODE_MODAL_SNAPCODE_DETECTED', 3402: 'ONE_TAP_LOGIN_PERSISTENT_RECORD_LOADED', 3404: 'ONE_TAP_LOGIN_OPT_IN', 3414: 'COGNAC_SHOP_TAP', 3421: 'CONTACTS_PERMISSION_PROMPT_RESPONSE', 3428: 'MAP_USER_VIEW_ACTIONMOJI', 3429: 'MAP_USER_VIEW_ACTIONMOJI_SENSITIVE', 3432: 'PLAYBACK_TIMELINE', 3433: 'PLAYBACK_TIMELINE_EVENT', 3437: 'INCLUSION_PANEL_EVENT', 3440: 'CHAT_VOICE_NOTE_PLAYBACK_SPEED', 3442: 'CHAT_VOICE_NOTE_SCRUB', 3460: 'REAL_TIME_SCAN_BANNER_ACTION', 3461: 'REAL_TIME_SCAN_BANNER_DISPLAYED', 3462: 'REAL_TIME_SCAN_CLASSIFIER_RESPONSE', 3466: 'MUSIC_LINKFIRE_ACTION', 3489: 'AUTH_ACTION_EVENT_BASE', 3494: 'B_I_P_A_ACCEPTED', 3495: 'PREVIEW_PERFORMANCE_SUMMARY', 3512: 'AD_VIEW_RANKING_INFO', 3519: 'MUSIC_ARTIST_PAGE_OPEN', 3521: 'SEND_TO_SELECTION', 3522: 'COGNAC_GRABBER_HINT_IMPRESSION', 3525: 'CODEC_CAPABILITIES_BENCHMARK', 3526: 'CODEC_INFO', 3572: 'LENS_ANALYTICS_STANDARD_EVENT', 3577: 'SNAPPRO_CREATOR_TERMS_OF_SERVICE_ACTION', 3578: 'SNAPPRO_VIEWER_TERMS_OF_SERVICE_ACTION', 3579: 'VIEWER_GIFT_MESSAGE_ACTION', 3581: 'NEW_CHAT_BUTTON_CLICK', 3583: 'PUBLICPROFILE_MANAGE_INSIGHTS_ACTION', 3585: 'TIV_CHANGE_PASSWORD', 3587: 'TIV_CONTACT_SUPPORT', 3588: 'TIV_EVENT_BASE', 3589: 'TIV_NOTIFICATION_DISPLAYED', 3590: 'TIV_NOTIFICATION_RECEIVED', 3592: 'TIV_USER_RESPONSE', 3599: 'SNAP_KIT_IDENTITY_WEB_VIEW_COMPLETE', 3600: 'SNAP_KIT_IDENTITY_WEB_VIEW_MODAL_ACCEPT', 3601: 'SNAP_KIT_IDENTITY_WEB_VIEW_MODAL_DISMISS', 3602: 'SNAP_KIT_IDENTITY_WEB_VIEW_OPEN', 3618: 'MUSIC_SCAN_RESULT', 3619: 'MUSIC_TRACK_FAVORITE', 3621: 'BILLBOARD_CAMPAIGN', 3630: 'GALLERY_TAB_SESSION_END', 3632: 'PLACES_CARD_DATA_LOADED', 3634: 'CAMERA_DECISION_EVENT', 3636: 'COGNAC_TRAY_SESSION_WITH_CAMERA_HINT', 3638: 'DUMMY_EVENT_WITH_ALL_FIELD_COMBINATIONS', 3644: 'FRIENDS_FETCH_EVENT', 3652: 'LOGIN_KIT1_P_A_USER_ACCEPT_TERMS', 3653: 'NON_FRIEND_MESSAGING_ACTION', 3655: 'CAPTURE_INTENT_EVENT', 3656: 'CHEERIOS_DEVICE_SETTINGS_PAGE_EVENT', 3658: 'CHEERIOS_FLIGHT_SETTINGS_PAGE_EVENT', 3660: 'CHEERIOS_SETTINGS_PAGE_EVENT', 3665: 'LENS_ICON_IMPRESSION', 3671: 'SHOPPING_REMOTE_ASSET_LOAD', 3672: 'CAMERA_SPOTLIGHT_CREATE_TAP', 3679: 'COGNAC_SNIPPET_VIEW', 3684: 'COGNAC_PARTNER_CONNECTION_DELETE_PROTECTED_DATA', 3685: 'COGNAC_PARTNER_CONNECTION_DELETE_PROTECTED_DATA_ALERT_DISMISS', 3686: 'COGNAC_PARTNER_CONNECTION_LEARN_MORE', 3687: 'COGNAC_PARTNER_CONNECTION_MINIS_TAP', 3688: 'COGNAC_PARTNER_CONNECTION_REMOVE_MINI', 3689: 'COGNAC_PARTNER_CONNECTION_REMOVE_MINI_ALERT_DISMISS', 3690: 'COGNAC_PARTNER_CONNECTION_TAP', 3691: 'B_I_P_A_ACCEPTED_FOR_SPECTACLES', 3693: 'LENS_EXPLORER_MRC_IMP', 3702: 'MAP_VIEWPORT_VIEW', 3706: 'COGNAC_AUTO_REDIRECTION_CANCEL', 3707: 'MAPS_VIEWPORT_PLACES_ADS_IMPRESSION', 3728: 'AUTH_BUTTON_ACTION_EVENT', 3729: 'SPONSORED_LENS_METADATA', 3737: 'INVALID_AD_DATA_SERVE', 3752: 'SEAMLESS_DATA_VERIFICATION', 3766: 'GALLERY_PENDING_OPERATION', 3770: 'COMMERCE_WIDGET_IMPRESSION', 3771: 'MEDIA_PACKAGE_LIFECYCLE_INFO', 3775: 'RECENT_CAMERA_ROLL_ITEM_CLICK', 3776: 'RECENT_CAMERA_ROLL_ITEM_IMPRESS', 3777: 'AD_MEDIA_DOWNLOAD_FAILURE', 3778: 'AD_MEDIA_DOWNLOAD_SUCCESS', 3783: 'MAP_FOCUS_VIEW_TRAY_ACTION', 3784: 'MAP_FOCUS_VIEW_TRAY_CLOSE', 3785: 'MAP_FOCUS_VIEW_TRAY_OPEN', 3789: 'F_F_C_T_A_IMPRESSION', 3791: 'LENS_F_F_C_T_A_ACTION', 3793: 'SHORTCUT_SESSION_END', 3808: 'NOTIFICATION_TAP_TO_MESSAGE_READY', 3811: 'PLACES_PLACE_PROFILE_IMPRESSION', 3829: 'BITMOJI_AVATAR_STYLE_CHANGE', 3850: 'FAMILY_CENTER_INVITE_PAGE_VIEW', 3851: 'FAMILY_CENTER_INVITE_SEND', 3852: 'FAMILY_CENTER_LEAVE', 3853: 'FAMILY_CENTER_PAGE_VIEW', 3854: 'FAMILY_CENTER_RECENT_CONVERSATION_FRIEND_PAGE_VIEW', 3855: 'FAMILY_CENTER_SEND_INVITE_PAGE_VIEW', 3856: 'FAMILY_CENTER_VIEW_FRIENDS_PAGE_VIEW', 3862: 'SPONSORED_LENS_PLACEMENT', 3877: 'MUSIC_PICKER_PAGE_LOAD_STAGE_LATENCY', 3886: 'BITMOJI_FASHION_CLOSET_ACTION', 3889: 'APP_APPLICATION_LOGOUT_ATTEMPT', 3895: 'MUSIC_CARD_VIEW', 3901: 'VOICE_NOTE_SHOW_TRANSCRIPT_TAPPED', 3903: 'DWEB_CHAT_EXPLAINER_TRAY_OPEN', 3904: 'DWEB_CHAT_STATUS_MESSAGE_DISPLAY', 3907: 'MAP_PIN_CARD_ACTION', 3908: 'MAP_PIN_CARD_IMPRESSIONS', 3909: 'MAP_PIN_CARD_OPEN', 3910: 'MAP_PIN_DROP', 3918: 'AR_CORE_TRACKING_DATA', 3924: 'COMMUNITY_ONBOARD_ACTION', 3925: 'COMMUNITY_ONBOARD_PAGE_OPEN', 3926: 'COMMUNITY_ONBOARD_RESPONSE', 3928: 'DIRECT_SEGMENT_CREATE', 3931: 'SHOPPING_LINK_CLICK_EVENT', 3932: 'SHOPPING_LINK_IMPRESSION_EVENT', 3935: 'PLUS_SUBSCRIBE_RESULT', 3944: 'AD_PREFETCH_MISS', 3949: 'DIRECT_SEGMENT_SEND', 3951: 'DIRECT_SEGMENT_SAVE', 3953: 'STORY_SEGMENT_POST', 3955: 'RDC_PROPERTY_LOOKUP_EVENT', 3957: 'RDC_SYNC_PERSISTENCE_EVENT', 3958: 'RDC_SYNC_SCHEDULE_EVENT', 3959: 'LIVE_LOCATION_PUSH_NOTIFICATION_ACK', 3960: 'LIVE_LOCATION_PUSH_NOTIFICATION_RESULT', 3962: 'AD_THIRD_PARTY_MIRROR_REQUEST', 3963: 'CREATIVE_KIT_DEEPLINK_START', 3964: 'PHONE_NUMBER_SUGGESTION_DIALOG', 3971: 'REGISTRATION_USER_NETWORK_REQUEST', 3972: 'REGISTRATION_USER_NETWORK_RESPONSE', 3975: 'MINIS_PLATFORM_PERMISSION_EDIT_TAP', 3976: 'MINIS_PLATFORM_PERMISSION_SET', 3982: 'QUICK_TAP_TO_SNAP_SETTINGS_UPDATE', 3988: 'CAMERA_VIDEO_RECORD_STICKY_FRAMES', 3990: 'PERF_LOGGER_APP_PLATFORM_EVENT', 3991: 'PERF_LOGGER_BASE_EVENT', 3996: 'MAP_USER_LOCATION_SHARING_NOTIF_TAP', 3997: 'MAP_USER_LOCATION_SHARING_NOTIF_VIEW', 4000: 'APP_APPLICATION_LOGIN_ATTEMPT_RESPONSE', 4001: 'PLUS_SUBSCRIBE_PAGE_ITEM_ACTION', 4002: 'PLUS_SUBSCRIBE_PAGE_LOAD', 4007: 'MAP_STATUS_ACTION', 4009: 'PREVIEW_EDIT_EXPORT_EVENT', 4012: 'BITMOJI_FASHION_DROP_ACTION', 4014: 'DIRECT_SEGMENT_DISCARD', 4029: 'COGNAC_TRAY_VIEW_SECTION_LOAD_TIME', 4035: 'CREATIVE_KIT_CAMERA_LOAD', 4036: 'CREATIVE_KIT_PREVIEW_LOAD', 4037: 'PLUS_MANAGEMENT_PAGE_ITEM_ACTION', 4038: 'PLUS_UPSELL_PAGE_VIEW', 4039: 'CAMERA_ADD_SNAP_TAP', 4050: 'WEB3_CONNECT_WALLET_ACTION', 4052: 'WEB3_REMOVE_WALLET_ACTION', 4053: 'WEB3_WALLET_PAGE_DISMISSED', 4054: 'WEB3_WALLET_PAGE_DISPLAYED', 4055: 'WIDGET_ADD', 4056: 'WIDGET_EDIT', 4057: 'WIDGET_REMOVE', 4059: 'WIDGET_USAGE_INFO', 4064: 'CREATIVE_KIT_CAMERA_VIEW_STICKER_INTERACTION', 4065: 'BITMOJI_AVATAR_BUILDER_LAUNCH', 4066: 'IN_APP_SUPPORT_LOGIN_HELP', 4070: 'PLUS_MANAGEMENT_PAGE_ITEM_IMPRESSION', 4071: 'PLUS_SUBSCRIBE_PAGE_ITEM_IMPRESSION', 4073: 'GALLERY_SETTING_PROMPT', 4081: 'LENS_MEMORIES_PICKER_CLOSED', 4084: 'LENS_MEMORIES_PICKER_REQUESTED', 4086: 'BITMOJI_AVATAR_BUILDER_LAUNCH_TO_LOAD_PREVIEW', 4088: 'COMMERCE_SCREENSHOT_SESSION_CLOSE', 4101: 'PLUS_MANAGEMENT_PAGE_OPEN', 4102: 'PLUS_SUBSCRIBE_ENTRY_POINT_IMPRESSION', 4103: 'PLUS_SUBSCRIBE_PAGE_OPEN', 4104: 'MAP_VISUAL_TRAY_ACTION', 4105: 'MAP_VISUAL_TRAY_CLOSE', 4106: 'MAP_VISUAL_TRAY_IMPRESSION', 4107: 'MAP_VISUAL_TRAY_LOADED', 4108: 'MAP_VISUAL_TRAY_OPEN', 4109: 'MAP_VISUAL_TRAY_STORIES_LOADED', 4113: 'EMAIL_VERIFICATION_REROUTE_DIALOG', 4123: 'EMAIL_DOMAIN_SUGGESTION_USE', 4124: 'COMMERCE_SECTION_OPEN_EVENT', 4125: 'FIREBASE_FIRST_OPEN', 4132: 'V_COMMERCE_PURCHASE_TRAY_CLOSE', 4135: 'V_COMMERCE_PURCHASE_TRAY_OPEN', 4136: 'SAVE_SNAP_TRANSCODE', 4140: 'CLIENT_VENDOR_ATTESTATION_EVENT', 4141: 'CLIENT_VENDOR_ATTESTATION_FETCH_LATENCY', 4148: 'CREATIVE_KIT_DEEPLINK_PROCESSING_START', 4149: 'CREATIVE_KIT_ERROR_EVENT', 4153: 'CHAT_WALLPAPER_PAGE_CANCELLATION', 4157: 'FF_SHORTCUTS_PAGE_VIEW_END', 4160: 'GALLERY_OVERLAY_BANNER', 4173: 'OFF_PLATFORM_SHARE_OPERATION', 4187: 'AD_WEB_VIEW_USER_INTERACTION', 4190: 'REAL_TIME_SCAN_DECODE_RESPONSE', 4194: 'COMMERCE_IMAGE_PRODUCT_TAP', 4202: 'BITMOJI_AVATAR_BUILDER3_D_ERROR', 4203: 'BITMOJI_AVATAR_BUILDER3_D_F_P_S', 4204: 'BITMOJI_AVATAR_BUILDER3_D_PREVIEW_LOAD', 4206: 'BITMOJI_AVATAR_BUILDER_TAP_TO_PREVIEW', 4208: 'FIDELIUS_ANDROID_BACKUP_OPERATION', 4213: 'COMMERCE_DYNAMIC_COMPONENT_IMPRESSION', 4236: 'CHAT_CHAT_REPORT', 4237: 'UNIFIED_PROFILE_BITMOJI_STYLE_PROMPT_VIEW', 4238: 'MUSIC_BANNER_TAP', 4239: 'MUSIC_BANNER_VIEW', 4240: 'DEVICE_U_I_LAYOUT', 4242: 'REGISTRATION_FEATURE_SUGGESTION_USERNAME_SWITCH_TO_USER_INPUT', 4243: 'REGISTRATION_FEATURE_USERNAME_ACCEPT', 4252: 'DURABLE_JOB_EVENT', 4254: 'AUDIO_EDITOR_SESSION_END', 4257: 'MUSIC_RECOMMENDATION_VIEW', 4258: 'MUSIC_RECOMMENDATION_PICK', 4259: 'MUSIC_RECOMMENDATION_REMOVE', 4260: 'MUSIC_LATENCY', 4261: 'AD_CUSTOM_TAB_SESSION', 4269: 'AD_TRACK_USER_EVENT', 4271: 'ADDRESS_TRAY_ACTION', 4273: 'ADDRESS_TRAY_CLOSE', 4274: 'ADDRESS_TRAY_OPEN', 4278: 'PLUS_GIFTING_PURCHASE_RESULT', 4279: 'MUSIC_FAILURE', 4319: 'LENS_CAROUSEL_SNAPSHOT', 4321: 'MAP_VISUAL_TRAY_NEW_SESSION', 4325: 'REAL_TIME_SCAN_START_TIME', 4329: 'MUSIC_SEARCH_LATENCY', 4333: 'STORIES_FEED_SECTION_LOAD', 4346: 'CAMERA_FEATURE_LOAD_RESULT', 4349: 'STREAK_RESTORE_PAGE_OPEN', 4350: 'STREAK_RESTORE_PURCHASE_RESULT', 4354: 'BLOOPS_OPEN_ATTACHMENT', 4368: 'REGISTRATION_USER_PHONE_INITIAL_INPUT', 4370: 'STORY_BOOST_CARD_VIEW', 4371: 'STORY_BOOST_RESULT', 4384: 'STREAK_RESTORE_SUPPORT_PAGE_OPEN', 4386: 'MUSIC_RECOMMENDATION_RESPONSE', 4387: 'AI_GENERATION_ATTEMPT', 4388: 'BITMOJI_AVATAR_BUILDER3_D_LAUNCH', 4389: 'APP_APPLICATION_LOGIN_CHANNEL_CODE_REQUEST', 4390: 'APP_APPLICATION_LOGIN_CHANNEL_CODE_RESPONSE', 4391: 'APP_APPLICATION_LOGIN_CHANNEL_VERIFICATION_REQUEST', 4392: 'APP_APPLICATION_LOGIN_CHANNEL_VERIFICATION_RESPONSE', 4393: 'CONTENT_TOOLTIP_IMP', 4406: 'BLOOPS_WEB_OPEN', 4408: 'REGISTRATION_USER_EXIT_PROMPT', 4410: 'APP_APPLICATION_OPEN_METADATA', 4416: 'LENS_EXPLORER_FEED_BUTTON_OPEN', 4423: 'APP_STARTUP_COMPLETE_V2', 4437: 'SPOTLIGHT_PLACE_TAGS', 4439: 'EEL_RE_ENCRYPT', 4442: 'CHAT_SEARCH_AD_IMPRESSION', 4447: 'STREAK_RESTORE_FLOW_START', 4451: 'MAP_BANNER_ACTION', 4453: 'MAP_BANNER_DISPLAY', 4456: 'STREAK_RESTORE_BUTTON_IMPRESSION', 4460: 'COMMERCE_SCREENSHOP_ONBOARDING_POPUP_EVENT', 4464: 'REROUTE_FROM_LOGIN_TO_REGISTRATION_DIALOG', 4467: 'LENS_ACTIVITY_CENTER_NOTIFICATION_DISPLAYED', 4468: 'LENS_ACTIVITY_CENTER_NOTIFICATION_HIDDEN', 4469: 'LENS_ACTIVITY_CENTER_NOTIFICATION_LONG_PRESSED', 4470: 'LENS_ACTIVITY_CENTER_NOTIFICATION_OPENED', 4472: 'LENS_ACTIVITY_CENTER_NOTIFICATION_UNSUBSCRIBED', 4473: 'LENS_ACTIVITY_CENTER_SESSION', 4476: 'LENS_MIXER_REQUEST_STATUS', 4480: 'DIRECT_SEGMENT_REORDER', 4482: 'BITMOJI_GENDER_PICKER_ACTION', 4484: 'LENS_ACTIVITY_CENTER_NOTIFICATION_SUBSCRIBED', 4496: 'REGISTRATION_USER_BIRTHDAY_SUBMIT', 4497: 'REGISTRATION_USER_INITIAL_INPUT', 4499: 'AD_TRACK_FUNNEL_EVENT', 4503: 'LENS_CAROUSEL_ACTIVATION_REQUESTED', 4505: 'LENS_CAROUSEL_USABLE', 4507: 'PLUS_OFFBOARD_PAGE_ACTION', 4508: 'PLUS_OFFBOARD_SURVEY_PAGE_ACTION', 4513: 'FRIEND_SHORTCUT_SESSION_END_EVENT', 4514: 'C_O_INFO', 4521: 'BIRTHDAY_PAGE_CLOSE_EVENT', 4522: 'BIRTHDAY_PAGE_ITEM_ACTION_EVENT', 4523: 'BIRTHDAY_PAGE_ITEM_IMPRESSION_EVENT', 4525: 'BIRTHDAY_PAGE_OPEN_EVENT', 4529: 'AD_ATTACHMENT_PRESENTER_EVENT', 4532: 'MY_A_I_JUST_IN_TIME_ACTION', 4534: 'MY_A_I_JUST_IN_TIME_IMPRESSION', 4536: 'POST_CAPTURE_CAROUSEL_FILTER_ORDER', 4541: 'AD_OPPORTUNITY_EVENT', 4543: 'REGISTRATION_USER_SIGNUP_SUGGESTED_USERNAME_PAGEVIEW', 4554: 'PLACES_CARD_ACTION', 4558: 'BACKUP_JOB_EXECUTION_FINISH', 4559: 'BACKUP_JOB_EXECUTION_START', 4560: 'BACKUP_JOB_SCHEDULING_ATTEMPT', 4561: 'BACKUP_JOB_SCHEDULING_FAILURE', 4562: 'BACKUP_JOB_SCHEDULING_SUCCESS', 4564: 'BACKUP_OPERATION_ADDED', 4565: 'BACKUP_OPERATION_COMPLETED', 4566: 'BACKUP_OPERATION_SCHEDULING_FINISH', 4567: 'BACKUP_OPERATION_SCHEDULING_START', 4568: 'BACKUP_OPERATION_STEP_ATTEMPT', 4569: 'BACKUP_OPERATION_STEP_FAILURE', 4570: 'BACKUP_OPERATION_STEP_SUCCESS', 4575: 'WEB_UPSELL', 4581: 'STORY_IN_CHAT_DELETE', 4590: 'AD_TILE_LIFECYCLE', 4604: 'REAL_TIME_SCAN_DECODE_ATTEMPT', 4605: 'REAL_TIME_SCAN_RESULT_DETECTED', 4613: 'WEB_PERMISSION_UPDATE', 4621: 'SNAPBOT_WELCOME_CARD_IMPRESSION', 4622: 'SNAPBOT_WELCOME_CARD_ITEM_ACTION', 4623: 'SNAPBOT_WELCOME_CARD_ITEM_IMPRESSION', 4627: 'BITMOJI_FASHION_SMART_TRY_ON_ACTION', 4633: 'SETTING_BITMOJI_SELFIE_PICKER_SESSION', 4635: 'MERLIN_RESTORE_EVENT', 4640: 'DREAMS_PAGE_SESSION', 4641: 'GENERATION_ATTEMPT', 4646: 'AI_ONBOARDING_ATTEMPT', 4650: 'AI_ONBOARDING_SELFIE_CLEAR', 4655: 'CHAT_MERLIN_FEEDBACK_RESPONSE', 4657: 'CHAT_MERLIN_FEEDBACK_VIEW', 4658: 'PLUS_STREAK_RESTORE_PAGE_LOAD', 4660: 'STREAK_RESTORE_PAGE_ACTION', 4665: 'REAL_TIME_SCAN_STATE', 4666: 'COMMERCE_SCREENSHOP_SETTINGS_UPDATE', 4670: 'FRIEND_FAVORITE_TRAY_ACTION', 4671: 'FRIEND_FAVORITE_TRAY_CLOSE', 4672: 'FRIEND_FAVORITE_TRAY_OPEN', 4674: 'CHAT_ACTION_SUGGESTION_ACTION', 4675: 'CHAT_ACTION_SUGGESTION_VIEW', 4677: 'CHAT_SUGGESTED_SEARCH_IMPRESSION', 4679: 'NATIVE_APPEAL_DIALOG_ACTION', 4680: 'NATIVE_APPEAL_DIALOG_VIEW', 4681: 'NATIVE_APPEAL_FORM_ACTION', 4682: 'NATIVE_APPEAL_FORM_VIEW', 4683: 'NATIVE_APPEAL_STATUS_ACTION', 4684: 'NATIVE_APPEAL_STATUS_VIEW', 4688: 'BITMOJI_HOME_PAGE_ACTION', 4692: 'GALLERY_SAVE_EVENT', 4695: 'POST_CAPTURE_VISUAL_TAG_RESPONSE', 4715: 'PLACES_PLACE_CHECKIN_OPTION_SEEN', 4716: 'WEB_STATE_FOREGROUND', 4717: 'DREAMS_UNPACK', 4722: 'REGISTRATION_DIALOG_INTERACTION', 4724: 'MODERATION_ALERT_GUIDELINE_ACTION', 4726: 'MODERATION_ALERT_VIEW', 4727: 'GOOGLE_SIGN_UP_RESULT', 4729: 'ACTIVATION_NETWORK_REQUEST', 4730: 'ACTIVATION_NETWORK_RESPONSE', 4731: 'COMMERCE_SCAN_EVENT', 4738: 'REGISTRATION_USER_SIGNUP_USERNAME_PASSWORD_PAGEVIEW', 4747: 'CONTENT_COMMENTS_ACTION', 4755: 'LENS_VIEWS_SHOWN', 4758: 'LIVE_LOCATION_ALLOWLIST_ACTION', 4759: 'LIVE_LOCATION_ALLOWLIST_CLOSE', 4760: 'LIVE_LOCATION_ALLOWLIST_OPEN', 4762: 'CAMERA_SETTINGS_SNAPSHOT_EVENT', 4764: 'LOCK_SCREEN_OPEN_SETTING', 4768: 'MAP_MODAL_ACTION', 4769: 'MAP_MODAL_DISPLAY', 4771: 'LENS_CAROUSEL_TAB_SESSION', 4777: 'AI_DISCLAIMER_SHOW', 4797: 'LENS_CAMERA_MODE_APPLICATION', 4798: 'LENS_CAMERA_MODE_APPLICATION_CANCEL', 4799: 'LENS_CAMERA_MODE_APPLICATION_FAILURE', 4801: 'LENS_CAMERA_MODE_APPLICATION_SUCCESS', 4802: 'LENS_CAMERA_MODE_AVAILABILITY_CHECK', 4803: 'NOTIFICATION_DISPLAY_SUPPRESSED', 4817: 'GEN_AI_TOOL_IMPRESSION', 4818: 'GEN_AI_TOOL_INTERACTION', 4824: 'BITMOJI_FASHION_SHOPPABLE_ACTION', 4826: 'DREAMS_UNLOCK_PAGE_ACTION', 4827: 'DREAMS_UNLOCK_PAGE_OPEN', 4829: 'SNAP_RENDERER_RENDER_TO_DESTINATION', 4836: 'PUSH_NOTIFICATION_CHANNELS_STATE', 4837: 'TINY_SNAP_CAMERA_DISMISS', 4838: 'TINY_SNAP_CAMERA_PRESENT', 4839: 'TINY_SNAP_EXPAND_TO_SNAP', 4845: 'SEND_TO_SESSION_VISIBILITY', 4846: 'DURABLE_DEVICE_ID_AUTH_EVENT', 4847: 'DURABLE_DEVICE_ID_POST_AUTH_EVENT', 4848: 'DURABLE_DEVICE_ID_PREAUTH_EVENT', 4854: 'BUSINESS_EXPERIENCE_APP_PAGE_VIEW', 4855: 'BUSINESS_EXPERIENCE_APP_TAP', 4856: 'BUSINESS_EXPERIENCE_IAP_ERROR', 4860: 'MAP_NOTIFICATION_ACTION', 4869: 'REMIX_SELECTION', 4878: 'DREAMS_NOTIFICATION_ACTION', 4881: 'DREAMS_NOTIFICATION_IMPRESSION', 4883: 'BUSINESS_EXPERIENCE_APP_ERROR', 4885: 'BUSINESS_EXPERIENCE_APP_FORM_CHANGED', 4886: 'BUSINESS_EXPERIENCE_APP_FORM_SUBMIT_RESULT', 4887: 'BUSINESS_EXPERIENCE_APP_FORM_SUBMITTED', 4888: 'BUSINESS_EXPERIENCE_APP_FORM_VALIDATION', 4890: 'BITMOJI_AVATAR_VIEWER_GESTURE', 4893: 'AD_CUSTOM_TAB_FUNNEL_EVENT', 4896: 'FIDELIUS_BLOCKSTORE_ERROR', 4899: 'COUNTDOWN_CREATION_SESSION_EVENT', 4900: 'COUNTDOWN_INFORMATION_EVENT', 4902: 'COUNTDOWN_UNIFIED_EVENT', 4906: 'CONTACTS_SECTION_IMPRESSION', 4907: 'A_I_CAPTION_SELECT', 4908: 'SPOTLIGHT_POSTING_WIDGET_ACTION_EVENT', 4912: 'DREAMS_FRIEND_SELECTION', 4922: 'LENS_INFO_CARD_SESSION', 4924: 'SNAP_OS_LENS_NATIVE_EXCEPTION', 4925: 'SPECTACLES_LENS_APPLY', 4926: 'SPECTACLES_LENS_INIT', 4927: 'MAP_FRIEND_FOOTER_ACTION', 4929: 'REQUEST_LOGIN_CODE_ATTEMPT', 4931: 'REQUEST_LOGIN_CODE_RESPONSE', 4937: 'ONE_TAP_LOGIN_PERSISTENT_RECORD_STORED', 4945: 'IN_APP_WARNING_DIALOG_BUTTON_ACTION', 4946: 'IN_APP_WARNING_DIALOG_DISMISS', 4947: 'IN_APP_WARNING_DIALOG_VIEW', 4948: 'IN_APP_WARNING_LINK_CLICKED', 4951: 'QA_LENS_IMAGE_PROMPT_UPLOAD', 4958: 'PLUS_MANAGEMENT_PAGE_CLOSE', 4959: 'CALLING_NOTIFICATION_MUTE', 4960: 'GALLERY_OPERA_EXIT', 4962: 'PHONE_VERIFICATION_RECEIVER_RESULT', 4968: 'ILC_LENS_CUSTOMIZATION_SET', 4969: 'ILC_LENS_CUSTOMIZATION_UNLOCKED', 4975: 'COS_ANSWER_CHALLENGE_ATTEMPT', 4976: 'COS_ANSWER_CHALLENGE_RESULT', 4978: 'COS_CHALLENGE_LOAD_LATENCY', 4979: 'COS_CHALLENGE_RECEIVED', 4982: 'COS_WORKFLOW_END', 4983: 'COS_WORKFLOW_START', 4985: 'APP_BATTERY_HIGH_CPU_EVENT', 4993: 'MEMORIES_PICKER_SNAP_PRO', 5006: 'AD_SSF_FUNNEL_EVENT', 5008: 'PREVIEW_SCAN_BANNER_ACTION', 5009: 'PREVIEW_SCAN_BANNER_DISPLAYED', 5011: 'CAMERA_CHARACTERISTIC_EVENT', 5013: 'MAP_HOME_SETTINGS_PAGE_ACTION', 5014: 'MAP_HOME_SETTINGS_PAGE_OPEN', 5015: 'SPECTRUM_AD_TRACK', 5019: 'LENS_BADGE_BUTTON_IMPRESSION', 5034: 'AR_EXPERIENCE_EVENT', 5040: 'MAP_MAP_ZOOM', 5045: 'ONE_TAP_LOGIN_PERSISTENT_LOAD_ERROR', 5046: 'ONE_TAP_LOGIN_PERSISTENT_STORE_ERROR', 5048: 'AD_OPPORTUNITY_FUNNEL_EVENT', 5052: 'ONE_TAP_LOGIN_PERSISTENT_BLOCKSTORE_LOAD_LATENCY', 5054: 'AD_OFFER_DETAIL_IMPRESSION', 5067: 'FRIENDS_FEED_PAGE_OPEN', 5069: 'PLUS_FEATURE_INTERACTION', 5071: 'AD_V_OPERA_DISABLED_COLLECTION_TAP', 5072: 'COMMUNITIES_PROFILE_IMPRESSION', 5074: 'LIVE_LOCATION_PUSH_NOTIFICATION_STREAMING_FAILURE', 5076: 'LIVE_LOCATION_PUSH_NOTIFICATION_STREAMING_UPDATE', 5086: 'BITMOJI_AVATAR_BUILDER_OPTION_VIEW', 5089: 'BITMOJI_AVATAR_TRAIT_CHANGE', 5090: 'SESSION_MANAGEMENT_CENTER_ACTIVE_SESSION_FETCH', 5091: 'SESSION_MANAGEMENT_CENTER_PAGE', 5092: 'SESSION_MANAGEMENT_CENTER_REVOKE_SESSION', 5093: 'REGISTRATION_USER_CONTACT_SKIP_ATTEMPT', 5096: 'DISCOVER_NOTIF_OPEN', 5097: 'DISCOVER_NOTIF_OPEN_ERROR', 5099: 'APP_SETTINGS_MAP', 5103: 'CHAT_DISPLAY_READY', 5108: 'ONE_TAP_LOGIN_PERSISTENT_LOAD_ATTEMPT', 5109: 'ONE_TAP_LOGIN_PERSISTENT_STORE_ATTEMPT', 5113: 'APP_APPLICATION_AUTH_ATTEMPT', 5114: 'APP_APPLICATION_AUTH_REDIRECT', 5124: 'SET_COMMUNICATION_CHANNEL_ATTEMPT', 5125: 'SET_COMMUNICATION_CHANNEL_CLIENT_RESULT', 5127: 'VERIFY_COMMUNICATION_CHANNEL_ATTEMPT', 5128: 'VERIFY_COMMUNICATION_CHANNEL_CLIENT_RESULT', 5132: 'APP_OPEN_LOCATION_SHARING_DEVICE', 5141: 'BITMOJI_UGC_PAGE_ACTION', 5143: 'GALLERY_SEGMENT_SEND', 5149: 'BITMOJI_AVATAR_BUILDER_BATCHED_OPTION_VIEWS', 5150: 'VOICE_NOTES_FEEDBACK', 5152: 'SPONSORED_LENS_TAP_SESSION', 5154: 'FEATURE_STORY_SYNC_REQUEST', 5155: 'FEATURE_STORY_SYNC_RESPONSE', 5158: 'SPECTACLES_OTA_UPDATE_ACTION', 5159: 'SPECTACLES_OTA_UPDATE_SESSION', 5160: 'BUG_REPORTING_SETTINGS_PAGE', 5161: 'HELP_SETTINGS_PAGE', 5162: 'PRIVACY_SETTINGS_PAGE', 5163: 'SAFETY_REPORTING_SETTINGS_PAGE', 5164: 'SHAKE_TO_REPORT_PAGE', 5165: 'SUGGESTION_PAGE', 5169: 'CONTENT_SNAP_TAKEDOWN', 5171: 'BACK_TO_BACK_AD_EVENT', 5174: 'LENS_MEDIA_PICKER_OPEN', 5179: 'ILC_TRENDING_CUSTOMIZATION_ENTERED', 5180: 'ILC_TRENDING_LIST_ABANDONED', 5181: 'ILC_TRENDING_LIST_CUSTOMIZATION_SELECTED', 5183: 'ILC_TRENDING_LIST_OPENED', 5184: 'ILC_TRENDING_RANDOMIZER_BUTTON_TAPPED', 5189: 'UNLOCKABLE_AD_TRACK_DURABLE_JOB_FUNNEL_EVENT', 5191: 'SIMPLIFIED_LOCATION_ONBOARD', 5192: 'HOME_PROFILE_ACTION', 5193: 'HOME_PROFILE_CLOSE', 5194: 'HOME_PROFILE_OPEN', 5204: 'COMMUNITIES_CREATE_CHAT_VIEW', 5209: 'GALLERY_CAMERA_ROLL_INDEX_JOB', 5213: 'LIVE_MIRROR_STEP', 5219: 'MY_REPORTS_DETAILS_ACTIONS_TAP', 5220: 'MY_REPORTS_DETAILS_DISMISS', 5221: 'MY_REPORTS_DETAILS_PAGE_OPEN', 5222: 'MY_REPORTS_LIST_PAGE_OPEN', 5223: 'MY_REPORTS_LIST_REFRESH', 5225: 'SPECTACLES_A_F_WORKER_LIFE_CYCLE', 5230: 'BITMOJI_AVATAR_BUILDER_LAUNCH_TO_CATEGORY_LOAD', 5231: 'BITMOJI_AVATAR_BUILDER_LAUNCH_TO_USABLE', 5237: 'SPECTACLES_CAMERA_CLIENT_EVICTION', 5240: 'LOCATION_ACQUISITION_RESULT', 5241: 'AD_WEB_VIEW_FUNNEL_EVENT', 5246: 'SPECTACLES_APP_CONNECTION_EVENT', 5248: 'SPECTACLES_APP_R_T_C_SERVICE_EVENT', 5250: 'GALLERY_COLLECTION_SNAP_CLIENT_CREATE', 5251: 'GALLERY_COLLECTION_SNAP_CLIENT_START', 5253: 'LEGAL_COMPLIANCE_STATUS', 5255: 'CONVO_SAFETY_PROMPT_ACTION', 5256: 'CONVO_SAFETY_PROMPT_VIEW', 5257: 'SPECTACLES_APP_FLOW_EVENT', 5263: 'ON_DEVICE_M_L_MODEL_CACHE', 5264: 'ON_DEVICE_M_L_MODEL_DOWNLOAD', 5270: 'AD_THIRD_PARTY_LOGIN_EVENT', 5273: 'CAMERA_TRANSCODING_START', 5277: 'SPECTACLES_CAMERA_METRICS', 5278: 'MAP_REMOVE_ALL_PLACES_VISITS', 5279: 'MAP_REMOVE_PLACE_VISIT', 5280: 'SENDTO_PAGE_MODAL_OPEN', 5284: 'COS_CHALLENGE_ERROR', 5286: 'COS_WORKFLOW_RESUME', 5287: 'SNAP_OS_CAPTURE_STEP_EVENT', 5291: 'SPONSORED_LENS_FUNNEL', 5298: 'SPECTACLES_MOBILE_CONTROLLER_CALIBRATION', 5299: 'SPECTACLES_MOBILE_CONTROLLER_SESSION', 5300: 'SPECTACLES_TEXT_INPUT_SESSION', 5312: 'QUICK_POST_TRAY_PAGE_VIEW', 5313: 'MAP_FOOTSTEPS_ACTION', 5314: 'BITMOJI_PROFILE_PROMO_IMPRESSION', 5329: 'SPECTACLES_CREATOR_LENS_LIFECYCLE', 5333: 'PREVIEW_CAROUSEL_UPDATE', 5334: 'PREVIEW_TOOL_READY_LATENCY', 5338: 'SPECTACLES_SYSTEM_U_I_LENS_EXPLORER_EXIT', 5339: 'SPECTACLES_SYSTEM_UI_CATEGORY_ACTIVATION', 5340: 'SPECTACLES_SYSTEM_UI_SESSION_EXIT', 5341: 'SPECTACLES_SYSTEM_UI_SETTINGS_UPDATE', 5342: 'SPECTACLES_TUTORIAL_EXIT', 5344: 'BITMOJI_SHOPPING_CART_PAGE_ACTION', 5350: 'CONTENT_UNIFIED_PROFILE_PAGE_EXIT', 5355: 'BITMOJI_AVATAR_BUILDER_COPY_DEEP_LINK_TAP', 5360: 'STORY_WATCH_ON_SPOTLIGHT_C_T_A_TAP', 5365: 'CALL_SURVEY_IMPRESSION', 5366: 'CALL_SURVEY_RESPONSE', 5369: 'ADD_FRIENDS_BUTTON_BADGE_SEEN', 5379: 'AD_BRAND_SAFETY_EVALUATION', 5388: 'CONTENT_CONSUMPTION', 5389: 'SPONSORED_SNAP_VIEW', 5392: 'CHAT_VOICE_NOTE_FETCH', 5395: 'AD_RENDER_DATA_ERROR', 5396: 'FULL_SCREEN_CONTENT_VIEW_SESSION', 5403: 'CHAT_CONVERSATION_CLEAR', 5405: 'CONTENT_RETRIEVAL', 5406: 'SPECTACLES_MULTIMEDIA_METRICS', 5407: 'IN_APP_REPORTING_POST_SUBMIT_ACTION', 5408: 'IN_APP_REPORTING_POST_SUBMIT_VIEW', 5411: 'PREVIEW_TOOLBAR_STATE', 5412: 'ONE_TAP_LOGIN_RACE_CONDITION', 5415: 'BITMOJI_IDENTITY_CAROUSEL_LAUNCH_TO_USABLE', 5417: 'FOLLOW_CREATORS_LIST_VIEW', 5418: 'FOLLOW_CREATORS_SKIP', 5419: 'FOLLOW_CREATORS_SUBSCRIBE', 5420: 'EXPANDED_PROFILE_IMAGE_VIEW', 5421: 'EXPANDED_PROFILE_IMAGE_VIEW_ACTION', 5424: 'BITMOJI_FASHION_CAROUSEL_TAP', 5428: 'BITMOJI_FASHION_SORT_ACTION', 5430: 'BITMOJI_IDENTITY_CAROUSEL_OPTION_VIEW', 5441: 'SPONSORED_SNAP_LIFECYCLE', 5444: 'FAMILY_CENTER_PLACE_ALERTS_ACTION', 5445: 'FAMILY_CENTER_PLACE_ALERTS_CLOSE', 5446: 'FAMILY_CENTER_PLACE_ALERTS_OPEN', 5447: 'BACKUP_MIGRATION_ATTEMPT', 5448: 'BACKUP_MIGRATION_FAILURE', 5449: 'BACKUP_MIGRATION_SUCCESS', 5450: 'CONTENT_COMMENT_LONG_IMP', 5456: 'BITMOJI_FASHION_FILTER_ACTION', 5458: 'BITMOJI_FILTER_PAGE_LOAD', 5459: 'SIMPLE_SNAPCHAT_SETTINGS_IMPRESSION', 5463: 'REGISTRATION_FEATURE_SUGGESTION_USERNAME_SWITCH_TO_USER_INPUT_V2', 5464: 'REGISTRATION_FEATURE_USERNAME_ACCEPT_V2', 5468: 'DYNAMIC_DELIVERY_ARCHIVE_LIFECYCLE_METRICS', 5480: 'BITMOJI_AVATAR_BUILDER_CATEGORY_LOAD', 5482: 'BITMOJI_AVATAR_BUILDER_CATEGORY_EXIT', 5483: 'BITMOJI_AVATAR_BUILDER_CATEGORY_START', 5486: 'GOOGLE_CREDENTIAL_MANAGER_PROMPT_RESULT', 5490: 'LENS_CORE_CREATED', 5491: 'LENS_CORE_DESTROYED', 5492: 'LENS_PERFORMANCE', 5494: 'GOOGLE_CREDENTIAL_MANAGER_PROMPT_VIEW', 5496: 'GOOGLE_CREDENTIAL_MANAGER_GET_CREDENTIAL_ATTEMPT', 5497: 'GOOGLE_CREDENTIAL_MANAGER_GET_CREDENTIAL_RESULT', 5503: 'NOTIF_APP_OPEN_BADGE_COUNT', 5504: 'MUSIC_PILL_REMOVE', 5505: 'MUSIC_PILL_TAP', 5506: 'GALLERY_SNAP_SELECT', 5509: 'GALLERY_VIDEO_CREATE_ACTION', 5516: 'SPECTACLES_KEYBOARD_SESSION', 5524: 'NATIVE_APPEAL_ACTION', 5526: 'NATIVE_APPEAL_VIEW', 5532: 'FIDELIUS_KEY_PROVIDER_FETCH_FAILURE', 5544: 'SPECTACLES_SYSTEM_UI_CATEGORY_EXIT', 5545: 'SPECTACLES_SYSTEM_UI_LENS_DETAILS_ACTIVATION', 5548: 'SPECTACLES_SYSTEM_UI_LENS_SEARCH', 5551: 'AD_BRAND_SAFETY_SWITCH', 5552: 'DMD_NOTIFICATION_ACTION', 5553: 'DMD_NOTIFICATION_VIEW', 5554: 'SPECTACLES_SYSTEM_UI_LENS_DELETE', 5556: 'SNAP_OS_LENS_LAUNCH_ATTEMPT', 5561: 'AGE_VERIFICATION_CHALLENGE_ACTION', 5562: 'AGE_VERIFICATION_DIALOG_ACTION', 5563: 'AGE_VERIFICATION_PAGE_ACTION', 5564: 'APP_LOGIN_ANSWER_CHALLENGE_RESULT', 5570: 'SPECTACLES_HAND_UI_VIEW', 5573: 'SPECTACLES_HAND_UI_TAP', 5585: 'GALLERY_SESSION_START', 5591: 'TIV_ACTION_BUTTON', 5592: 'TIV_OPENED', 5593: 'MEDIA_CODEC_EVENT', 5595: 'STORY_AUTO_SAVING_TOGGLE_ACTION', 5596: 'AD_BRAND_SAFETY_CACHE_PURGE', 5597: 'AD_BRAND_SAFETY_INSERT', 5614: 'SPECTACLES_GALLERY_ACTION', 5617: 'GALLERY_SNAP_PREVIEW_START', 5618: 'GALLERY_SNAP_SEND_SESSION_START', 5620: 'AD_DEEP_LINK_FAILURE', 5644: 'FACEBOOK_LINKING_STATUS_EVENT', 5651: 'TIMELINE_EDITOR_EDIT_END', 5652: 'TIMELINE_EDITOR_EDIT_START', 5655: 'MAP_ADS_ERROR', 5673: 'EXPANDED_MAP_ACTION', 5674: 'EXPANDED_MAP_OPEN', 5675: 'MAP_CHAT_DRAWER_ACTION', 5676: 'FRIEND_ADDED_ME_SECTION_EVENT', 5680: 'SNAP_OS_LENS_BLUETOOTH_GATT_CONNECTION_EVENT', 5681: 'SNAP_OS_LENS_BLUETOOTH_SCAN_EVENT', 5682: 'BACKUP_OPERATION_ADD_FAILED', 5689: 'REGISTRATION_USER_EMAIL_SKIP', 5690: 'SECURITY_DUPLEX_ACK_TASK_EVENT', 5691: 'SECURITY_DUPLEX_EVENT_RECEIVED', 5693: 'SECURITY_DUPLEX_SUBMIT_CLIENT_PAYLOAD_EVENT', 5694: 'NOTIFICATIONS_SETTINGS_SETTING_UPDATE', 5701: 'SPECTACLES_SEND_MESSAGE', 5709: 'UNIFIED_PROFILE_SCENE', 5716: 'CLOUD_ACCOUNT_ID_FETCH', 5720: 'PLUS_BUDDY_PASS_RESULT', 5721: 'BILLBOARD_F_S_T_COLD_START', 5747: 'APP_SETTINGS_MAP_PAGE_CLOSE', 5748: 'APP_SETTINGS_MAP_PAGE_OPEN', 5752: 'SELF_HARM_RESOURCES_ACTION_TAKEN', 5754: 'SELF_HARM_RESOURCES_VIEWED', 5755: 'AI_FEATURE_ACTION', 5760: 'COMPOSER_AD_TRACK_ERROR_EVENT', 5762: 'STORY_FEED_TILE_VIEW', 5763: 'CONTEXT_TAPPABLE_U_R_L_ELEMENT_ACTION', 5764: 'PLUS_PET_NAMING_ABORT', 5765: 'PLUS_PET_NAMING_ATTEMPT', 5766: 'PLUS_PET_NAMING_COMPLETION', 5767: 'PLUS_PET_NAMING_SUBMIT', 5768: 'OPEN_C_L_CAPABILITY_EVENT', 5771: 'SPECTACLES_MEDIA_SERVICE_TASK', 5772: 'UNLOCKABLE_AD_TRACK_SPECTRUM_FUNNEL_EVENT', 5773: 'LOCATION_SETTINGS_PAGE_ACTION', 5774: 'LOCATION_SETTINGS_PAGE_CLOSE', 5775: 'LOCATION_SETTINGS_PAGE_OPEN', 5795: 'CHAT_EXTENSION_ACTION', 5796: 'CHAT_EXTENSION_SEND', 5797: 'CHAT_EXTENSION_STICKER_SEARCH', 5798: 'CHAT_EXTENSION_TAB_SESSION', 5799: 'CUSTOM_KEYBOARD_EXTENSION_PAGE_ACTION', 5800: 'CUSTOM_KEYBOARD_EXTENSION_PAGE_VIEW', 5806: 'USER_NOTIFICATION_SETTING', 5807: 'SATURN_SETTINGS_VISIBILITY_TAP', 5814: 'MEMORIES_PURGE_LOCAL_DATA', 5815: 'AD_VALDI_COMPONENT_CREATED', 5818: 'VALDI_AD_TRACK_POPULATE_EVENT', 5819: 'GROUP_INVITE_CONFIRMATION_PAGE_VIEW', 5822: 'SEARCHRANKING_TAB_ON_SCREEN', 5824: 'BILLBOARD_ACTION_EVENT', 5827: 'BILLBOARD_LOADED_EVENT', 5829: 'BILLBOARD_NETWORK_REQUEST_EVENT', 5830: 'BILLBOARD_RANKING_REQUEST_EVENT', 5832: 'SETTINGS_ACTION_EVENT', 5838: 'MUSIC_TRACK_BLOCKED', 5843: 'PASSKEY_ENROLLMENT_ERROR', 5844: 'PASSKEY_ENROLLMENT_FLOW', 5847: 'PASSKEY_ENROLLMENT_SUCCESS', 5849: 'PASSKEY_LIST_ERROR', 5850: 'PASSKEY_LIST_FLOW', 5851: 'PASSKEY_LIST_SUCCESS', 5852: 'PASSKEY_LOGIN_FETCH_OPTIONS', 5853: 'PASSKEY_LOGIN_FLOW', 5854: 'PASSKEY_LOGIN_HANDLE_DATA', 5855: 'PASSKEY_LOGIN_OPTIONS', 5859: 'PASSKEY_REVOKE_ERROR', 5860: 'PASSKEY_REVOKE_FLOW', 5861: 'PASSKEY_REVOKE_SUCCESS', 5862: 'CALL_JOIN_FROM_INVITE', 5863: 'INVITE_TAP', 5873: 'BILLBOARD_IMPRESSION_EVENT', 5880: 'VIDEO_RETRANSCODING', 5881: 'PUBLIC_GROUP_CHAT_PAGE_VIEW', 5904: 'AD_CTA_TYPE_MISMATCH_EVENT', 5907: 'APP_APPLICATION_AUTH_INITIAL_INFO_SUBMIT', 5908: 'APP_APPLICATION_AUTH_INITIAL_INFO_SUBMIT_RESPONSE', 5916: 'PHONE_EMAIL_FIRST_PAGE_ACTION', 5917: 'CHAT_PUBLIC_GROUP_JOIN', 5918: 'CHAT_PUBLIC_GROUP_LEAVE', 5921: 'BITMOJI_IDENTITY_VIEW_AVATAR_ACTION', 5923: 'BITMOJI_IDENTITY_VIEW_CLOSE', 5925: 'BITMOJI_IDENTITY_VIEW_LAUNCH', 5927: 'LOGOUT_ENDPOINT_ATTEMPT', 5928: 'LOGOUT_ENDPOINT_RESPONSE', 5930: 'SHORTCUT_FEED_PAGE_VIEW', 5935: 'MAP_ACTIVITY_TICKER_ACTION', 5936: 'MAP_ACTIVITY_TICKER_IMPRESSION', 5937: 'MAP_HEADER_ACTION', 5950: 'ILC_TRENDING_LIST_CUSTOMIZATION_IMPRESSION', 5952: 'NOTIFICATION_CENTER_ACTION', 5953: 'NOTIFICATION_CENTER_PAGE_OPEN', 5954: 'GOOGLE_CREDENTIAL_MANAGER_GET_CREDENTIAL_ERROR', 5955: 'PASSKEY_LOGIN_OPTIONS_EXPIRATION', 5957: 'ADD_FRIEND_INFO_TRAY_ADD_EVENT', 5958: 'ADD_FRIEND_INFO_TRAY_DISMISS_EVENT', 5964: 'CONTENT_COMMENTS_SNAP_REPLY_ACTION', 5975: 'AGE_RANGE_CHECK_RESULT', 5981: 'SATURN_UPSELL_TRAY', 5991: 'SPONSORED_SNAP_CHAT_PAGE_VIEW', 5995: 'LEADERBOARD_OPT_IN_UPDATE', 5996: 'LEADERBOARD_SCORE_SUBMIT', 6006: 'SNAP_OS_ASR_START_LISTENING', 6007: 'SNAP_OS_ASR_STOP_LISTENING', 6010: 'APP_SELF_TERMINATION', 6014: 'CHAT_CHAT_HEADER', 6015: 'PUSH_NOTIFICATION_DISPLAY_ACTION', 6017: 'COMMUNITYPROFILE_ITEM_ACTION', 6018: 'TAP_COMMUNITIES_SATURN_ENTRY', 6022: 'GEN_A_I_OPEN', 6030: 'CREATOR_MANAGEMENT_PAGE_ITEM_ACTION', 6031: 'CREATOR_MANAGEMENT_PAGE_ITEM_IMPRESSION', 6032: 'CREATOR_SUBSCRIBE_ENTRY_POINT_IMPRESSION', 6033: 'CREATOR_SUBSCRIBE_PAGE_OPEN', 6034: 'CREATOR_SUBSCRIBE_RESULT', 6036: 'CREATOR_SUBSCRIPTION_SUBSCRIBER_MANAGEMENT_PAGE_OPEN', 6041: 'BITMOJI_AVATAR_TRAY_ACTION', 6043: 'BITMOJI_AVATAR_TRAY_CLOSE', 6045: 'BITMOJI_AVATAR_TRAY_LAUNCH', 6048: 'MUSIC_EXTERNAL_PROVIDER_AUTH', 6050: 'MUSIC_EXTERNAL_TRACK_SAVE', 6052: 'ILC_TRENDING_LIST_TAB_SELECTED', 6055: 'CHAT_PARTNER_ACTION', 6056: 'IN_APP_WARNING_ACK', 6059: 'IN_APP_WARNING_SYNCED', 6070: 'MY_CREATOR_ONBOARDING_RESULT', 6071: 'MY_CREATOR_SUBSCRIPTION_PAGE_ITEM_ACTION', 6072: 'MY_CREATOR_SUBSCRIPTION_PAGE_OPEN', 6082: 'AI_GENERATION_START', 6089: 'ADDED_ME_PAGE_END_EVENT', 6090: 'MUTUAL_FRIENDS_INTERACTION', 6093: 'MUTUAL_FRIENDS_PAGE_EXIT', 6096: 'MUTUAL_FRIENDS_PAGE_VIEW', 6097: 'MUTUAL_FRIENDS_SETTINGS_UPDATE', 6099: 'MUTUAL_FRIENDS_UPSELL', 6103: 'MUTUAL_FRIENDS_PROFILE_IMPRESSION', 6133: 'BITMOJI_AVATAR_TRAY_OPTION_VIEW', 6134: 'PLUS_UPSELL_BANNER_DISMISS', 6145: 'INPUT_VALIDATION_ERROR', 6146: 'INPUT_VALIDATION_FAILURE', 6149: 'REGISTRATION_USER_DISPLAY_NAME_SUBMIT', 6151: 'CREATE_POST_SESSION_END', 6155: 'REGISTRATION_USER_SIGNUP_PASSKEY_PAGEVIEW', 6165: 'SPECS_K_CAM_STATS_EVENT', 6168: 'SNAP_ACCESS_TOKEN_NETWORK_FETCH_SUCCESS', 6169: 'SNAP_ACCESS_TOKEN_NETWORK_PREFETCH_SUCCESS', 6170: 'WEB_BROWSER_ACTION', 6175: 'UNIFIED_EVENTS_ACTION', 6182: 'GAMES_MESSAGE_C_T_A_ACTION', 6183: 'GAMES_MESSAGE_IMPRESSION', 6184: 'ADD_FRIENDS_PAGE_INTERACTION_EVENT', 6186: 'CHAT_CUSTOMIZATION_HUB_PAGE_OPEN', 6188: 'CHAT_WALLPAPER_PICKER_PAGE_ACTION', 6189: 'CHAT_WALLPAPER_PICKER_PAGE_OPEN', 6191: 'MUSIC_ACCOUNT_LINK_ACTION', 6195: 'MUSIC_SETTINGS_PAGE_VIEW', 6196: 'MUSIC_SHARING_PREFERENCE_CHANGE', 6199: 'MUSIC_SHARING_VIEW', 6201: 'MUSIC_TRACK_SAVE_ACTION', 6206: 'CHAT_CUSTOMIZATION_HUB_PAGE_ACTION', 6207: 'GALLERY_FACE_TAGGING_DETAIL_VIEW_ACTION', 6210: 'GALLERY_FACE_TAGGING_OPT_IN_ACTION', 6213: 'GALLERY_FACE_TAGGING_PAGE_VIEW', 6214: 'GALLERY_FACE_TAGGING_SCAN_EVENT', 6215: 'GALLERY_TRAY_ACTION', 6219: 'GALLERY_LINK_ACTION', 6223: 'MEMORIES_SEARCH_ACTION', 6224: 'PLAYER_POOL_EVENT', 6226: 'SENDTO_EXTERNAL_SHARE_DESTINATION_TAP', 6228: 'SECURITY_CONFIGURATIONS_CACHED_ITEM_DELETE', 6230: 'REGISTRATION_USER_SIGNUP_PASSKEY_SKIP', 6231: 'GAMES_CHAT_MESSAGE_RECEIVED', 6232: 'GAMES_CHAT_MESSAGE_SENT', 6233: 'GAMES_CHAT_MESSAGE_TYPING', 6234: 'GAMES_CHAT_MESSAGE_VIEW_TRANSITION', 6240: 'CHAT_ACTION_MENU_EXIT', 6242: 'CHAT_CHAT_PRIORITY_SEND', 6250: 'FIND_FRIENDS_PERMISSION_UPSELL_TRAY_DISMISS_EVENT', 6256: 'CONTENT_COMMENTS_STICKER_DRAWER_SESSION', 6261: 'SNAP_OS_PUSH_NOTIFICATION_CONNECTION_EVENT', 6263: 'SNAP_OS_PUSH_NOTIFICATION_MESSAGE_EVENT', 6264: 'SNAP_OS_PUSH_NOTIFICATION_STATE_CHANGE_EVENT', 6267: 'HDR_CAPABILITY_EVENT', 6272: 'LENS_LAUNCH_SESSION_EVENT', 6273: 'PREVIEW_ACTION', 6276: 'SNAP_OS_NOTIFICATION_FILTER_EVENT', 6287: 'WELCOME_BACK_NOTIFICATION_RESULT', 6331: 'SPECS_FLEET_NOTIFICATION_EVENT', 6332: 'QUICK_POST_ROUTE_DECISION', 6334: 'CREATOR_SUBSCRIBE_PAGE_ITEM_ACTION', 6335: 'PENDING_FRIEND_REQUEST_REMINDER_NOTIFICATION_DISPLAYED', 6343: 'SEND_TO_RANKING_COMPLETE', 6350: 'ILC_TRENDING_LIST_CUSTOMIZATION_ACTION', 6352: 'ILC_TRENDING_LIST_IMPRESSION', 6355: 'DELETE_ACCOUNT_AUTO_LOGIN_EVENT', 6356: 'DELETE_ACCOUNT_SETTINGS_TAP_EVENT', 6359: 'SEND_TO_PAGE_READY', 6375: 'SNAP_OS_BT_AUDIO_SESSION_EVENT', 6379: 'SPECS_AUDIO_STATS_EVENT', 6383: 'MAP_A_L_C_PURCHASE_RESULT', 6384: 'MAP_APPEARANCE_TRAY_ACTION', 6387: 'MAP_APPEARANCE_TRAY_OPEN', 6391: 'COMPLIANCE_FLAG_READ', 6393: 'NOTIFICATION_CENTER_ENTER', 6394: 'NOTIFICATION_CENTER_EXIT', 6395: 'NOTIFICATION_CENTER_ICON_IMPRESSION', 6396: 'NOTIFICATION_CENTER_ITEM_ACTION', 6397: 'NOTIFICATION_CENTER_ITEM_DISPLAY', 6398: 'NOTIFICATION_CENTER_ITEM_RECEIVE', 6399: 'NOTIFICATION_CENTER_ITEM_VIEW', 6400: 'SPECTACLES_AI_ASSISTANT_INVOCATION_DEVICE', 6401: 'SPECTACLES_AI_ASSISTANT_SESSION_EVENT_DEVICE', 6402: 'SPECTACLES_AI_ASSISTANT_SESSION_STEP_DEVICE', 6413: 'PREVIEW_SEND_RESULT', 6431: 'NOTIFICATION_DISPLAY_ENDED', 6435: 'SPECTACLES_GNSS_CLIENT_CONNECTS', 6436: 'SPECTACLES_GNSS_CLIENT_DISCONNECTS', 6439: 'SPECTACLES_GNSS_FETCH_ASSISTANCE', 6441: 'SPECTACLES_GNSS_LOAD_ASSISTANCE', 6443: 'SPECTACLES_GNSS_START_SERVICE', 6445: 'SNAP_OS_LOCALE_CHANGE', 6446: 'FPNV_PROMPT_RESULT', 6448: 'FPNV_PROMPT_START', 6449: 'FPNV_SET_PHONE_ATTEMPT', 6450: 'FPNV_SET_PHONE_RESULT', 6470: 'FRIEND_SURFACE_IMPRESSION_EVENT', 6474: 'CUSTOM_STICKER_EDIT_ACTION', 6483: 'SNAP_OS_SESSION_MODE_END', 6484: 'SNAP_OS_SESSION_MODE_START', 6495: 'SPECS_HOME_BACKEND_EVENT', 6496: 'SPECS_HOME_CONTEXT_EVENT', 6497: 'SPECS_HOME_RECOMMENDATION_EVENT', 6506: 'SNAP_OS_COMPANION_ACTION', 6509: 'SNAP_OS_DEVICE_SETTINGS_OPERATION_EVENT', 6513: 'NETWORK_HEALTH_BANNER_SHOWN', 6520: 'SEND_PERSISTED', 6521: 'SEND_TAPPED', 6525: 'SNAP_OS_BT_DEVICE_MANAGEMENT_OPERATION_EVENT', 6530: 'SNAP_OS_BT_DEVICE_MANAGEMENT_SCAN_SESSION_EVENT', 6534: 'SNAP_OS_BT_NOTIFICATION_EVENT', 6556: 'MAP_ARRIVAL_NOTIFICATIONS_ACTION', 6557: 'MAP_ARRIVAL_NOTIFICATIONS_OFF', 6558: 'MAP_ARRIVAL_NOTIFICATIONS_ON', 6559: 'SNAP_OS_CALL_NOTIFICATION_EVENT', 6562: 'SNAP_OS_DISPLAY_STATE_EVENT', 6563: 'SNAP_OS_NOTIFICATION_BUTTON_CLICKED', 6564: 'SNAP_OS_NOTIFICATION_INTERACTION_EVENT', 6566: 'WHATSAPP_BROADCAST_VALIDATION_RESULT', 6568: 'WHATSAPP_HANDSHAKE_INITIATED', 6571: 'REGISTRATION_FIND_FRIENDS_PAGE_END_EVENT', 6579: 'WHATSAPP_OTP_BROADCAST_RECEIVED', 6582: 'AGE_RANGE_CHECK_COOLDOWN_RECORD', 6584: 'AGE_RANGE_CHECK_GATE', 6586: 'AGE_RANGE_CHECK_SHOWN', 6588: 'PLUS_SNAP_PASS_RESULT', 6611: 'SNAP_OS_ACCOUNT_OPERATION_EVENT', 6617: 'SNAP_OS_ACCOUNT_TOKEN_REQUEST_EVENT', 6620: 'SNAP_OS_ACCOUNT_TOKEN_REQUEST_SUMMARY_EVENT', 6621: 'SNAP_OS_ACCOUNT_USER_INFO_EVENT', 6626: 'POLL_CREATE', 6627: 'POLL_VOTE', 6631: 'SPECTACLES_AI_ASSISTANT_REQUEST_DEVICE', 6632: 'SPECTACLES_AI_ASSISTANT_STREAM_STATS_DEVICE', 6636: 'CONTACT_FULL_SYNC_RPC_ATTEMPT', 6637: 'CONTACT_FULL_SYNC_RPC_RESULT', 6638: 'NOTIFICATION_COMMUNICATION_ONLY_OS_PERMISSION_CHANGE', 6639: 'NOTIFICATION_COMMUNICATION_ONLY_TOGGLE_CHANGE', 6640: 'NOTIFICATION_COMMUNICATION_ONLY_TOGGLE_IMPRESSION', 6641: 'EMAIL_CHANGE_ATTEMPT', 6642: 'EMAIL_CHANGE_RESULT', 6651: 'MATCHMAKING_OPT_IN_UPDATE', 6653: 'GAMES_MESSAGE_INVITE_SENDER_CONSENT', 6654: 'NOTIFICATION_SETTINGS_SUB_PAGE_VIEW', 6660: 'ATLAS_BLOCKED_RECONCILIATION', 6664: 'PLUS_PURCHASE_RECOVERY_RUN', 6665: 'GALLERY_HEADER_BANNER_BUTTON_ACTION', 6670: 'SNAP_EXIT_SAVE_MODAL_SHOW', 6672: 'SNAP_OS_STUDIO_SYNC_CONNECTION_EVENT', 6676: 'SNAP_OS_STUDIO_SYNC_DEV_TOOL_EVENT', 6680: 'SNAP_OS_STUDIO_SYNC_LENS_EVENT', 6684: 'GAMES_MATCHMAKING_RESULT', 6685: 'GAMES_MATCHMAKING_START', 6686: 'GAMES_SESSION_END', 6688: 'GAMES_SESSION_START', 6691: 'ADD_FRIENDS_SNAPCODE_SCAN_EVENT', 6698: 'WIDGET_REFRESH_ENDED', 6701: 'WIDGET_REFRESH_STARTED', 6707: 'FIND_FRIENDS_SETTINGS_ENABLE_RESULT', 6708: 'FIND_FRIENDS_SETTINGS_NOTICE_ACTION', 6710: 'FIND_FRIENDS_SETTINGS_NOTICE_IMPRESSION', 6711: 'FIND_FRIENDS_SETTINGS_RECOMMENDATION_ACTION', 6713: 'FIND_FRIENDS_SETTINGS_RECOMMENDATION_DECISION', 6715: 'FIND_FRIENDS_SETTINGS_RECOMMENDATION_IMPRESSION', 6723: 'SNAP_OS_TTS_SYNTHESIS', 6726: 'SNAP_OS_HAND_TRACKING_SERVICE_SESSION_END', 6727: 'SNAP_OS_HAND_TRACKING_SERVICE_SESSION_START', 6728: 'REFORM_SCHOOL_CLIENT_EVENT', 6741: 'GALLERY_ARCHIVE_SESSION', 6744: 'GALLERY_GRID_IMPRESSION', 6746: 'GAMES_MESSAGE_SEND', 6757: 'MY_AI_CHAT_COMMAND_ACTION', 6760: 'MY_AI_CHAT_COMMAND_MENU_IMPRESSION', 6761: 'CREATIVE_TOOLS_COLLAGE_CREATE', 6763: 'BFF_PIN', 6764: 'MEMORIES_PICKER_IMPRESSION', 6773: 'FEED_KEBAB_MENU_EXIT', 6775: 'MY_AI_SCHEDULED_REMINDER_ACTION', 6779: 'MY_AI_SCHEDULED_REMINDER_IMPRESSION', 6783: 'MY_AI_SCHEDULED_REMINDER_TRAY_SESSION', 6786: 'SNAP_OS_STUDIO_SYNC_SERVICE_EVENT', 6788: 'CUSTOM_STICKER_CUTOUT_TRAY', 6790: 'SNAP_OS_LOCK_STATE_EVENT', 6791: 'CAMERA_PERSONALIZATION_DECISION', 6794: 'WIDGET_TAP', 6799: 'PUSH_RECEIVED_ON_DEVICE', 6802: 'MEMORIES_ARCHIVE_HALF_SHEET_ACTION', 6804: 'PLUS_CAMPAIGN_DELIVERY_TRACE', 6809: 'MEMORIES_ARCHIVE_PAGE_ACTION', 6812: 'AI_GENERATION_OUTPUT_IMPRESSION', 6815: 'LEAD_GEN_AD_ERROR'}
BLIZZARD_FIELDS = {115: {3: 'app_open_ts', 6: 'channel_id', 7: 'deep_link_id', 8: 'deep_link_source', 12: 'long_client_id', 13: 'notification_id', 14: 'notification_open_action', 15: 'notification_type', 16: 'open_state', 18: 'source', 22: 'share_id'}, 473: {3: 'chat_erase_mode', 4: 'correspondent_guid', 8: 'media_type', 9: 'mention_count', 10: 'message_type', 11: 'mischief_id', 15: 'source', 16: 'subpage_name', 17: 'unique_mention_count', 18: 'is_sender', 19: 'reaction_count', 21: 'chat_id', 22: 'text_scale_value', 23: 'snap_erase_mode', 24: 'non_participant_mention_count', 25: 'unique_non_participant_mention_count', 26: 'community_id', 27: 'is_community', 28: 'reaction_emoji_count'}, 475: {4: 'batch_stack_size', 6: 'camera', 7: 'cell_view_position', 8: 'char_count', 9: 'chat_erase_mode', 10: 'chat_id', 12: 'chat_sticker_source', 13: 'client_message_id', 14: 'context_session_id', 15: 'correspondent_guid', 18: 'drawer_session_id', 22: 'friendship_status', 26: 'media_drawer_tab', 27: 'media_type', 29: 'message_type', 30: 'mischief_id', 31: 'note_time_sec', 32: 'parcel_type', 33: 'position_index', 34: 'poster_id', 37: 'recipient_count', 38: 'section', 42: 'source', 44: 'sticker_id', 45: 'sticker_id_full', 46: 'sticker_pack_id', 47: 'story_type', 48: 'story_type_specific', 51: 'user_present_count', 53: 'search_source', 64: 'message_type_specific', 65: 'reaction_intent_id', 66: 'reaction_source', 67: 'respond_chat_id', 68: 'respond_media_type', 69: 'respond_message_type', 74: 'creative_tool_item_entity', 76: 'avatar_options_ids', 77: 'action_ts', 78: 'in_my_contacts', 80: 'dweb_user_present_count', 81: 'map_pin_id', 82: 'friend_feed_shortcut_type', 87: 'venue_id', 88: 'filter_lens_id', 89: 'lens_info', 90: 'lens_source', 91: 'chat_ai_mentioned', 93: 'text_scale_value', 94: 'entry_id', 97: 'image_media_count', 98: 'video_media_count', 99: 'ad_id', 100: 'ad_serve_item_id', 101: 'community_id', 102: 'is_community', 104: 'reaction_send_source', 105: 'gallery_source', 106: 'memories_send_source', 107: 'with_map_icon', 109: 'sponsored_snap_ad_id', 110: 'sponsored_snap_server_item_id', 112: 'is_public_group', 115: 'sticker_bitmoji_style', 116: 'group_member_count', 117: 'public_group_name', 119: 'share_id', 123: 'conversation_id', 124: 'is_initial_reaction', 125: 'reaction_count', 126: 'reaction_count_from_sender', 130: 'lens_index_count', 131: 'lens_namespace', 135: 'ranking_results_id'}, 478: {2: 'ack_time_sec', 4: 'camera', 6: 'chat_erase_mode', 7: 'chat_id', 8: 'correspondent_guid', 11: 'friendship_status', 14: 'media_type', 16: 'message_type', 17: 'mischief_id', 18: 'note_time_sec', 19: 'parcel_type', 26: 'source', 29: 'teamsnap_id', 34: 'reaction_intent_id', 35: 'in_my_contacts', 36: 'chat_ai_mentioned', 38: 'story_type', 39: 'text_scale_value', 43: 'community_id', 44: 'is_community', 50: 'sticker_bitmoji_style', 51: 'share_id', 53: 'conversation_id', 54: 'is_priority_chat_notification', 56: 'ai_song_info', 57: 'creative_tool_item_entity', 59: 'comment_share_trigger'}, 502: {3: 'correspondent_guid', 7: 'mischief_id', 17: 'chat_close_timestamp_ms', 18: 'chat_open_timestamp_ms', 19: 'conversation_id', 29: 'chat_erase_mode', 30: 'earliest_retention_managed_chat_timestamp_ms', 35: 'entry_source', 36: 'next_page'}, 733: {6: 'cell_view_position', 7: 'correspondent_guid', 23: 'media_type', 24: 'mischief_id', 27: 'replay_amount', 29: 'snap_id', 30: 'snap_time_is_loop', 31: 'snap_time_sec', 32: 'source', 34: 'view_time_sec'}, 734: {2: 'altitude_meter', 3: 'animated_filter_count', 4: 'animated_sticker_count', 5: 'audio_tool_name', 6: 'brush_cancel_count', 7: 'brush_final_tint_count', 8: 'brush_has_tint', 9: 'brush_resize_count', 10: 'brush_session_count', 11: 'brush_stroke', 12: 'brush_total_tint_count', 13: 'camera', 14: 'camera_api', 15: 'camera_mode', 16: 'camera_sdk', 17: 'caption', 18: 'caption_add_count', 19: 'caption_deletion_count', 20: 'caption_has_styling', 21: 'caption_style_list', 22: 'caption_tracking', 23: 'caption_use_count', 24: 'capture_session_id', 25: 'capture_source', 26: 'context_filter_generated_count', 27: 'context_filter_id', 28: 'context_filter_is_seen', 29: 'context_filter_portrait_type', 30: 'context_filter_sky_type', 31: 'deleted_segments', 32: 'device_score', 33: 'drawing', 34: 'drawing_v2_brush_strokes', 35: 'entry_id', 36: 'eraser_cancel_count', 37: 'eraser_is_inpainted', 38: 'eraser_last_erase_count', 39: 'eraser_session_count', 40: 'eraser_total_erase_count', 41: 'face_back_camera_count', 42: 'face_front_camera_count', 43: 'filter_info', 44: 'filter_lens_id', 45: 'filter_motion', 46: 'filter_reverse', 47: 'filter_visual', 48: 'filter_weather_temperature_unit', 49: 'filter_weather_view_type_info', 50: 'flash', 51: 'gallery_context_menu_source', 52: 'hands_free', 53: 'has_individual_creative_tools', 54: 'has_split', 55: 'laguna_transfer_batch_id', 56: 'laguna_user_agent', 57: 'lens_bundle_url', 58: 'lens_index_count', 59: 'lens_index_pos', 60: 'lens_info', 61: 'lens_option_id', 62: 'lens_source', 63: 'light_sensor_value', 64: 'low_light_status', 65: 'magic_cancel_count', 66: 'magic_final_edit_count', 67: 'magic_has_magic_image', 68: 'magic_session_count', 69: 'magic_total_edit_count', 70: 'media_id', 71: 'media_type', 72: 'multi_snap_count', 73: 'music_track_id', 74: 'night_mode_state', 75: 'prefix_match_sticker_tag_select_count', 76: 'pretype_sticker_tag_select_count', 77: 'processing_latency', 78: 'purikura_cancel_count', 79: 'purikura_last_draw_count', 80: 'purikura_resource_id', 81: 'purikura_session_count', 82: 'purikura_total_edit_count', 83: 'queueing_latency', 84: 'role_type', 85: 'save_session_id', 86: 'save_source', 87: 'scene_intelligence_request_id', 88: 'snap_editing_angle_list', 89: 'snap_id', 90: 'snap_session_id', 91: 'snap_time_is_loop', 92: 'snap_time_sec', 93: 'source', 94: 'sticker_auto_generated_usage_count', 95: 'sticker_bitmoji_count', 96: 'sticker_bitmoji_from_recents_count', 97: 'sticker_bitmoji_list', 98: 'sticker_bloop_count', 100: 'sticker_contextual_count', 101: 'sticker_contextual_list', 102: 'sticker_count', 103: 'sticker_custom_count', 104: 'sticker_custom_create_count', 105: 'sticker_custom_delete_count', 106: 'sticker_custom_from_recents_count', 107: 'sticker_deletion_count', 108: 'sticker_emoji_count', 109: 'sticker_emoji_from_recents_count', 110: 'sticker_emoji_list', 111: 'sticker_from_search_count', 112: 'sticker_giphy_count', 115: 'sticker_info_list', 116: 'sticker_info_tap_count', 117: 'sticker_snapchat_count', 119: 'sticker_snapchat_list', 120: 'sticker_tracking_count', 122: 'sticker_unlocked_list', 123: 'sticker_user_enter_search_count', 124: 'story_invite_i_d_hashed', 125: 'swipe_count', 126: 'trimmed', 128: 'video_mode', 129: 'view_time_sec', 130: 'visual_filter_is_seen', 131: 'voice_scan_request_id', 135: 'with_context_filter_enabled', 136: 'with_context_filter_high_end_model_enabled', 137: 'with_cropping', 138: 'with_gallery', 139: 'with_purikura', 140: 'with_recovered_media', 142: 'zsl_capture', 146: 'sticker_custom_list', 147: 'sticker_interaction_count', 148: 'sticker_interaction_list', 149: 'caption_time_based_use_count', 158: 'sticker_cameo_from_favorites_count', 163: 'shortcut_id', 166: 'flash_mode', 183: 'scan_result_id', 184: 'snapcode_session_id', 185: 'recording_speed', 186: 'smart_template_effect', 187: 'auto_crop_enabled', 188: 'sponsored_lens_ad_id', 189: 'sponsored_type', 190: 'lens_session_id', 194: 'brightness_value', 195: 'scan_history_session_id', 196: 'detailed_camera_modes', 198: 'is_multi_frame_capture', 201: 'sticker_camera_roll_list', 202: 'with_gallery_draft', 203: 'lens_type', 204: 'with_ctlens_effect', 205: 'with_magic_eraser', 206: 'repost_source_snap_id', 207: 'ring_flash_auto_enable', 208: 'ring_flash_tooltip_shown', 210: 'recovered_snap', 213: 'real_time_scan_objects_session_id', 214: 'text_to_speech_count', 215: 'lens_tab_session_id', 217: 'with_mention', 218: 'back_camera_device_type', 220: 'camera_lens_position', 221: 'post_capture_carousel_session_id', 222: 'is_pinched', 223: 'content_loss_reason', 224: 'music_lyrics_sticker_type', 226: 'sticker_custom_create_from_suggestions_count', 227: 'sticker_custom_delete_from_suggestions_count', 228: 'with_cropping_state_changed', 230: 'targeting_campaign_id', 232: 'is_aspect_ratio_button_activated', 233: 'lyrics_rendered_in_lens', 234: 'lyrics_track_id_in_lens', 237: 'snap_editor', 238: 'timeline_edit', 239: 'timeline_layer', 240: 'context_session_id', 241: 'matched_track_id', 242: 'music_session_id', 243: 'is_temporary_storage', 244: 'paywall_displayed', 245: 'sound_sync_track_id_in_lens', 246: 'is_continuous_capture', 247: 'freemium_group_id', 248: 'is_lens_post_capture_locked', 249: 'lens_post_capture_lock_reason', 250: 'template_source', 251: 'triggering_section', 252: 'caption_pin_use_count', 253: 'sound_visualizer_tools', 254: 'sticker_menu_open', 255: 'sticker_pin_use_count', 256: 'sticker_from_caption_count', 257: 'caption_animated_count', 258: 'is_snap_back', 259: 'creative_tools_edit_session_id', 260: 'entry_type', 261: 'is_lens_locked', 262: 'lens_lock_reason', 263: 'storage_status', 265: 'client_processing_type', 266: 'collage_info', 267: 'flow_session_id', 268: 'media_response_request_id'}, 736: {7: 'correspondent_id', 20: 'media_type', 21: 'mischief_id', 29: 'snap_id'}, 737: {2: 'altitude_meter', 3: 'animated_filter_count', 4: 'animated_sticker_count', 6: 'audio_tool_name', 7: 'brush_cancel_count', 8: 'brush_final_tint_count', 9: 'brush_has_tint', 10: 'brush_resize_count', 11: 'brush_session_count', 12: 'brush_stroke', 13: 'brush_total_tint_count', 14: 'camera', 15: 'camera_api', 16: 'camera_mode', 17: 'camera_sdk', 18: 'caption', 19: 'caption_add_count', 20: 'caption_deletion_count', 21: 'caption_has_styling', 22: 'caption_style_list', 23: 'caption_tracking', 24: 'caption_use_count', 25: 'capture_session_id', 26: 'capture_source', 27: 'client_message_id', 28: 'context_filter_generated_count', 29: 'context_filter_id', 30: 'context_filter_is_seen', 31: 'context_filter_portrait_type', 32: 'context_filter_sky_type', 33: 'correspondent_count', 34: 'correspondent_guid', 35: 'correspondent_id', 36: 'correspondent_type', 38: 'deleted_segments', 39: 'device_score', 40: 'drawing', 41: 'drawing_v2_brush_strokes', 42: 'eraser_cancel_count', 43: 'eraser_is_inpainted', 44: 'eraser_last_erase_count', 45: 'eraser_session_count', 46: 'eraser_total_erase_count', 47: 'face_back_camera_count', 48: 'face_front_camera_count', 49: 'facecraft_style_id', 50: 'filter_info', 51: 'filter_lens_id', 52: 'filter_motion', 53: 'filter_reverse', 54: 'filter_streak', 55: 'filter_venue_id', 56: 'filter_visual', 57: 'filter_weather_temperature_unit', 58: 'filter_weather_view_type_info', 59: 'flash', 60: 'friendship_status', 61: 'gallery_context_menu_source', 62: 'gallery_media_id', 63: 'gallery_media_sync', 64: 'group_non_unique_user_recipient_count', 65: 'group_unique_user_recipient_count', 66: 'hands_free', 67: 'invite_id_hash', 68: 'invite_recipient_count', 69: 'invite_recipient_shown', 70: 'is_from_send_to', 71: 'laguna_device_id', 72: 'laguna_user_agent', 73: 'lens_bundle_url', 74: 'lens_index_count', 75: 'lens_index_pos', 76: 'lens_info', 77: 'lens_option_id', 78: 'lens_source', 79: 'light_sensor_value', 80: 'low_light_status', 81: 'magic_cancel_count', 82: 'magic_final_edit_count', 83: 'magic_has_magic_image', 84: 'magic_moment_applied', 85: 'magic_moment_slider_position', 86: 'magic_moment_tried_count', 87: 'magic_session_count', 88: 'magic_total_edit_count', 89: 'media_type', 90: 'mischief_id', 91: 'multi_snap_count', 92: 'multi_snap_index', 94: 'music_track_id', 95: 'night_mode_state', 96: 'prefix_match_sticker_tag_select_count', 97: 'pretype_sticker_tag_select_count', 98: 'product_media_type', 99: 'purikura_cancel_count', 100: 'purikura_last_draw_count', 101: 'purikura_resource_id', 102: 'purikura_session_count', 103: 'purikura_total_edit_count', 104: 'ranking_id', 105: 'ranking_model_id', 106: 'recipient_count', 107: 'reply', 108: 'role_type', 109: 'scene_intelligence_request_id', 110: 'send_source', 111: 'server_ranking_id', 112: 'snap_create_ts', 115: 'snap_time_is_loop', 116: 'snap_time_sec', 117: 'snapcraft_style_id', 119: 'source', 120: 'specs_content_id', 122: 'sticker_bitmoji_count', 123: 'sticker_bitmoji_from_recents_count', 124: 'sticker_bitmoji_list', 125: 'sticker_bloop_count', 127: 'sticker_canvas_id', 128: 'sticker_contextual_count', 129: 'sticker_contextual_list', 130: 'sticker_count', 131: 'sticker_custom_count', 135: 'sticker_deletion_count', 136: 'sticker_emoji_count', 137: 'sticker_emoji_from_recents_count', 138: 'sticker_emoji_list', 139: 'sticker_from_search_count', 140: 'sticker_game_snippet_count', 142: 'sticker_giphy_count', 146: 'sticker_info_tap_count', 147: 'sticker_pack_ids', 148: 'sticker_snapchat_count', 149: 'sticker_snapchat_from_recents_count', 158: 'swipe_count', 163: 'view_time_sec', 165: 'voice_scan_request_id', 166: 'widget_value_list', 183: 'lens_namespace', 184: 'sticker_custom_list', 185: 'sticker_interaction_count', 186: 'sticker_interaction_list', 187: 'caption_time_based_use_count', 188: 'remix_source_snap_id', 189: 'navigation_action', 190: 'context_session_id', 191: 'source_page_session_id', 192: 'lens_collection_id', 193: 'music_picker_session_id', 194: 'music_track_page_source', 195: 'caption_is_background_style', 196: 'sticker_bitmoji_from_favorites_count', 197: 'sticker_cameo_from_favorites_count', 198: 'sticker_custom_from_favorites_count', 199: 'sticker_emoji_from_favorites_count', 201: 'scan_session_id', 202: 'shortcut_id', 203: 'auto_caption_enabled', 205: 'flash_mode', 206: 'caption_menu_open', 207: 'has_cameos', 210: 'sticker_time_based_use_count', 211: 'is_recorded_by_rendering', 212: 'post_capture_lens_id', 213: 'voiceover_enabled', 214: 'with_attachment_tool_click', 215: 'action_ts', 219: 'scan_query_id', 220: 'scan_request_id', 221: 'scan_response_timestamp_ms', 222: 'scan_result_id', 223: 'snapcode_session_id', 224: 'recording_speed', 226: 'smart_template_effect', 227: 'auto_crop_enabled', 228: 'sponsored_lens_ad_id', 229: 'sponsored_type', 230: 'lens_session_id', 234: 'brightness_value', 235: 'scan_history_session_id', 236: 'friend_feed_shortcut_type', 237: 'detailed_camera_modes', 239: 'is_multi_frame_capture', 241: 'sticker_camera_roll_count', 242: 'sticker_camera_roll_list', 243: 'is_streak_restore_reply', 244: 'expired_streak_count', 245: 'lens_type', 246: 'with_ctlens_effect', 247: 'with_magic_eraser', 248: 'repost_source_snap_id', 249: 'ring_flash_auto_enable', 250: 'ring_flash_tooltip_shown', 252: 'recovered_snap', 253: 'full_snap_time_sec', 254: 'segment_time_sec', 258: 'chat_erase_mode', 259: 'snap_erase_mode', 260: 'chat_erase_modes', 261: 'snap_erase_modes', 262: 'remix_allowed', 263: 'real_time_scan_objects_session_id', 264: 'text_to_speech_count', 265: 'lens_tab_session_id', 266: 'include_caption_on_present', 268: 'with_mention', 269: 'back_camera_device_type', 271: 'camera_lens_position', 272: 'post_capture_carousel_session_id', 273: 'is_pinched', 274: 'content_loss_reason', 276: 'music_lyrics_sticker_type', 278: 'community_id', 279: 'is_community', 280: 'sticker_custom_create_from_suggestions_count', 281: 'sticker_custom_delete_from_suggestions_count', 282: 'with_cropping_state_changed', 284: 'targeting_campaign_id', 286: 'gallery_send_id', 287: 'is_batch_send', 288: 'memories_send_source', 289: 'snap_send_source', 290: 'is_aspect_ratio_button_activated', 291: 'lyrics_rendered_in_lens', 292: 'in_chat_source', 293: 'reply_cta', 294: 'feed_cell_position', 295: 'lyrics_track_id_in_lens', 298: 'client_snap_id', 299: 'snap_editor', 300: 'timeline_edit', 301: 'timeline_layer', 302: 'matched_track_id', 303: 'music_session_id', 304: 'sound_sync_track_id_in_lens', 305: 'is_continuous_capture', 306: 'freemium_group_id', 307: 'send_to_session_id', 308: 'is_lens_post_capture_locked', 309: 'lens_post_capture_lock_reason', 310: 'has_saturn_status_visible', 311: 'template_source', 312: 'triggering_section', 315: 'is_fan_pass', 316: 'caption_pin_use_count', 317: 'sound_visualizer_tools', 318: 'sticker_menu_open', 319: 'sticker_pin_use_count', 320: 'sticker_from_caption_count', 321: 'caption_animated_count', 322: 'is_snap_back', 323: 'creative_tools_edit_session_id', 324: 'ranking_results_id', 325: 'is_lens_locked', 326: 'lens_lock_reason', 328: 'client_processing_type', 329: 'collage_info', 330: 'flow_session_id', 331: 'media_response_request_id'}, 739: {2: 'ack_time_sec', 4: 'available_context_cards', 5: 'available_context_types', 7: 'bidirectional_friend_mention_count', 11: 'cell_view_position', 12: 'context_actions', 13: 'context_c_t_a_visible_latency', 14: 'context_session_id', 15: 'correspondent_guid', 24: 'filter_lens_id', 29: 'friendship_status', 33: 'invite_id_hash', 35: 'media_type', 36: 'mischief_id', 39: 'music_track_id', 40: 'non_friend_mention_count', 42: 'playback_audio', 43: 'playback_volume', 52: 'snap_id', 53: 'snap_time_is_loop', 54: 'snap_time_sec', 56: 'source', 57: 'story_invite_i_d_hashed', 60: 'teamsnap_id', 61: 'unidirectional_friend_mention_count', 63: 'view_time_sec', 65: 'with_animated', 66: 'with_attachment', 68: 'music_track_blocked', 69: 'action_ts', 74: 'repost_source_snap_id', 75: 'chat_erase_mode', 76: 'snap_erase_mode', 78: 'has_magic_caption', 79: 'music_lyrics_sticker_type', 80: 'community_id', 81: 'is_community', 85: 'snap_send_source', 86: 'launch_source_ad_id', 88: 'lyrics_track_id_in_lens', 91: 'is_fan_pass', 92: 'has_topic_sticker'}, 918: {2: 'apply_delay_sec', 3: 'attachment_type', 4: 'avg_fps', 5: 'camera', 8: 'face_back_camera_count', 9: 'face_front_camera_count', 10: 'filter_count', 11: 'filter_index_count', 12: 'filter_index_pos', 13: 'filter_lens_id', 16: 'first_face_render_timestamp', 17: 'first_trigger_timestamp', 19: 'info_card_available', 20: 'lens_bundle_url', 22: 'lens_frame_processing_time_ms_avg', 23: 'lens_frame_processing_time_ms_std', 24: 'lens_option_swipe_count', 25: 'lens_session_id', 26: 'lens_source', 27: 'lens_type', 29: 'media_type', 32: 'snap_time_sec', 33: 'source', 36: 'time_since_last_flip_sec', 37: 'trigger_action', 38: 'view_time_sec', 40: 'with_attachment_open', 41: 'lens_namespace', 44: 'post_capture_filter_lens_type', 51: 'snapcode_session_id', 52: 'sponsored_lens_ad_id', 53: 'sponsored_type', 59: 'is_rendered', 60: 'ad_serve_item_id', 61: 'mixer_request_id', 62: 'snap_session_id', 63: 'lens_selection_type', 64: 'lens_usage_cpu_time_ms', 65: 'lens_ready_delay_sec', 67: 'lens_tab_session_id', 68: 'post_capture_carousel_session_id', 69: 'swipe_id', 70: 'lens_stages', 71: 'was_spinning', 72: 'context_session_id', 73: 'targeting_campaign_id', 74: 'lens_selection_specifics', 76: 'is_lens_locked', 77: 'lens_lock_reason', 78: 'freemium_group_id', 79: 'game_play_time'}, 1033: {2: 'altitude_meter', 3: 'animated_filter_count', 4: 'animated_sticker_count', 6: 'audio_tool_name', 7: 'brush_cancel_count', 8: 'brush_final_tint_count', 9: 'brush_has_tint', 10: 'brush_resize_count', 11: 'brush_session_count', 12: 'brush_stroke', 13: 'brush_total_tint_count', 14: 'business_story_post_count', 15: 'camera', 16: 'camera_mode', 17: 'caption', 18: 'caption_add_count', 19: 'caption_deletion_count', 20: 'caption_has_styling', 21: 'caption_style_list', 22: 'caption_tracking', 23: 'caption_use_count', 24: 'client_message_id', 25: 'context_filter_generated_count', 26: 'context_filter_id', 27: 'context_filter_is_seen', 28: 'context_filter_portrait_type', 29: 'context_filter_sky_type', 30: 'correspondent_count', 31: 'correspondent_guid', 32: 'correspondent_id', 33: 'deleted_segments', 34: 'destinations', 35: 'drawing', 36: 'drawing_v2_brush_strokes', 37: 'entry_id', 38: 'entry_type', 39: 'eraser_cancel_count', 40: 'eraser_is_inpainted', 41: 'eraser_last_erase_count', 42: 'eraser_session_count', 43: 'eraser_total_erase_count', 44: 'external_id', 45: 'face_back_camera_count', 46: 'face_front_camera_count', 47: 'facecraft_style_id', 48: 'failure_reason', 49: 'filter_info', 50: 'filter_lens_id', 51: 'filter_motion', 52: 'filter_reverse', 53: 'filter_visual', 54: 'filter_weather_temperature_unit', 55: 'filter_weather_view_type_info', 56: 'flash', 57: 'gallery_collection_category', 58: 'gallery_collection_id', 59: 'gallery_context_menu_source', 60: 'gallery_media_id', 61: 'gallery_media_sync', 62: 'gallery_media_type', 63: 'group_non_unique_user_recipient_count', 64: 'group_story_post_count', 65: 'group_unique_user_recipient_count', 66: 'hands_free', 67: 'has_creative', 68: 'invite_id_hash', 69: 'invite_recipient_count', 70: 'invite_recipient_shown', 71: 'laguna_device_id', 72: 'laguna_user_agent', 73: 'latency_ms', 74: 'lens_bundle_url', 75: 'lens_index_count', 76: 'lens_index_pos', 77: 'lens_info', 78: 'lens_option_id', 79: 'lens_source', 80: 'magic_cancel_count', 81: 'magic_final_edit_count', 82: 'magic_has_magic_image', 83: 'magic_moment_applied', 84: 'magic_moment_slider_position', 85: 'magic_moment_tried_count', 86: 'magic_session_count', 87: 'magic_total_edit_count', 88: 'media_format', 89: 'media_type', 90: 'mem_session', 91: 'meo', 92: 'mischief_id', 93: 'multi_snap_count', 94: 'multi_snap_index', 96: 'music_track_id', 97: 'official_story_post_count', 98: 'orientation', 99: 'page_height', 100: 'page_name', 101: 'page_position', 102: 'player_version', 103: 'prefix_match_sticker_tag_select_count', 104: 'pretype_sticker_tag_select_count', 105: 'product_media_type', 106: 'purikura_cancel_count', 107: 'purikura_last_draw_count', 108: 'purikura_resource_id', 109: 'purikura_session_count', 110: 'purikura_total_edit_count', 111: 'recipient_count', 112: 'reply', 115: 'send_source', 116: 'shared_story_post_count', 117: 'smart_shared', 119: 'snap_id', 120: 'snap_session_id', 122: 'snap_time_sec', 123: 'snapcraft_style_id', 124: 'source', 125: 'specs_content_id', 126: 'sticker_auto_generated_usage_count', 127: 'sticker_bitmoji_count', 128: 'sticker_bitmoji_from_recents_count', 129: 'sticker_bitmoji_list', 130: 'sticker_bloop_count', 135: 'sticker_count', 136: 'sticker_custom_count', 137: 'sticker_custom_create_count', 138: 'sticker_custom_delete_count', 139: 'sticker_custom_from_recents_count', 140: 'sticker_deletion_count', 142: 'sticker_emoji_from_recents_count', 146: 'sticker_game_snippet_list', 147: 'sticker_giphy_count', 148: 'sticker_giphy_list', 149: 'sticker_info_count', 158: 'sticker_unlocked_list', 163: 'subpage_name', 165: 'total_unique_user_recipient_count', 183: 'with_search', 184: 'with_snap_reply_sticker', 186: 'lens_namespace', 187: 'sticker_custom_list', 188: 'sticker_interaction_count', 189: 'sticker_interaction_list', 190: 'caption_time_based_use_count', 191: 'remix_source_snap_id', 192: 'navigation_action', 193: 'context_session_id', 194: 'source_page_session_id', 195: 'lens_collection_id', 196: 'music_picker_session_id', 197: 'music_track_page_source', 198: 'caption_is_background_style', 199: 'auto_caption_enabled', 201: 'has_cameos', 203: 'sticker_time_based_use_count', 204: 'voiceover_enabled', 205: 'with_attachment_tool_click', 206: 'action_ts', 209: 'decrypted_media_size', 210: 'media_id', 211: 'smart_template_effect', 212: 'mem_tab_session_id', 213: 'auto_crop_enabled', 215: 'friend_feed_shortcut_type', 217: 'camera_roll_source', 219: 'is_camera_roll_screenshot', 220: 'view_source', 221: 'pos_index', 222: 'is_favorited', 223: 'sticker_camera_roll_count', 224: 'sticker_camera_roll_list', 225: 'with_ctlens_effect', 226: 'with_magic_eraser', 228: 'repost_source_snap_id', 230: 'client_processing_type', 231: 'dreams_session_id', 232: 'set_id', 233: 'template_id', 235: 'chat_erase_mode', 236: 'snap_erase_mode', 237: 'chat_erase_modes', 238: 'snap_erase_modes', 239: 'full_snap_time_sec', 240: 'segment_time_sec', 242: 'with_mention', 243: 'post_capture_carousel_session_id', 244: 'is_pinched', 245: 'lens_id', 246: 'music_lyrics_sticker_type', 248: 'featured_story_template_name', 249: 'sticker_custom_create_from_suggestions_count', 250: 'sticker_custom_delete_from_suggestions_count', 251: 'with_cropping_state_changed', 252: 'gallery_snap_session_id', 253: 'is_multi_select', 255: 'targeting_campaign_id', 256: 'chat_id', 257: 'recap_snap_category', 258: 'lyrics_rendered_in_lens', 259: 'lyrics_track_id_in_lens', 260: 'video_create_session_id', 262: 'client_snap_id', 263: 'send_format', 264: 'snap_editor', 265: 'timeline_edit', 266: 'timeline_layer', 267: 'matched_track_id', 268: 'with_preview', 269: 'music_session_id', 270: 'is_temporary_storage', 271: 'sound_sync_track_id_in_lens', 272: 'is_client_processed_story', 273: 'triggering_section', 274: 'caption_pin_use_count', 275: 'sound_visualizer_tools', 276: 'sticker_menu_open', 277: 'sticker_pin_use_count', 278: 'face_tag_count', 279: 'sticker_from_caption_count', 280: 'caption_animated_count', 281: 'featured_story_logging_info', 282: 'freemium_group_id', 285: 'ranking_results_id', 286: 'storage_status', 287: 'collage_info'}, 1083: {3: 'altitude_meter', 4: 'animated_filter_count', 5: 'animated_sticker_count', 6: 'audio_tool_name', 7: 'brush_cancel_count', 8: 'brush_final_tint_count', 9: 'brush_has_tint', 10: 'brush_resize_count', 11: 'brush_session_count', 12: 'brush_stroke', 13: 'brush_total_tint_count', 14: 'camera', 15: 'camera_mode', 16: 'caption', 17: 'caption_add_count', 18: 'caption_deletion_count', 19: 'caption_has_styling', 20: 'caption_style_list', 21: 'caption_tracking', 22: 'caption_use_count', 23: 'context_filter_generated_count', 24: 'context_filter_id', 25: 'context_filter_is_seen', 26: 'context_filter_portrait_type', 27: 'context_filter_sky_type', 28: 'deleted_segments', 30: 'drawing', 31: 'drawing_v2_brush_strokes', 33: 'eraser_cancel_count', 34: 'eraser_is_inpainted', 35: 'eraser_last_erase_count', 36: 'eraser_session_count', 37: 'eraser_total_erase_count', 38: 'face_back_camera_count', 39: 'face_front_camera_count', 40: 'filter_geofilter_id', 44: 'filter_info', 45: 'filter_motion', 46: 'filter_reverse', 48: 'filter_visual', 49: 'filter_weather_temperature_unit', 50: 'filter_weather_view_type_info', 51: 'flash', 52: 'gallery_context_menu_source', 53: 'hands_free', 54: 'has_individual_creative_tools', 55: 'has_split', 56: 'laguna_transfer_batch_id', 57: 'laguna_user_agent', 58: 'lens_bundle_url', 59: 'lens_index_count', 60: 'lens_index_pos', 61: 'lens_info', 64: 'magic_cancel_count', 65: 'magic_final_edit_count', 66: 'magic_has_magic_image', 67: 'magic_session_count', 68: 'magic_total_edit_count', 69: 'media_type', 70: 'multi_snap_count', 71: 'prefix_match_sticker_tag_select_count', 72: 'pretype_sticker_tag_select_count', 73: 'purikura_cancel_count', 74: 'purikura_last_draw_count', 75: 'purikura_resource_id', 76: 'purikura_session_count', 77: 'purikura_total_edit_count', 78: 'role_type', 79: 'save_source', 80: 'snap_editing_angle_list', 81: 'snap_session_id', 82: 'snap_time_is_loop', 83: 'snap_time_sec', 84: 'source', 85: 'sticker_auto_generated_usage_count', 86: 'sticker_bitmoji_count', 87: 'sticker_bitmoji_from_recents_count', 88: 'sticker_bitmoji_list', 89: 'sticker_bloop_count', 91: 'sticker_contextual_count', 92: 'sticker_contextual_list', 93: 'sticker_count', 94: 'sticker_custom_count', 95: 'sticker_custom_create_count', 96: 'sticker_custom_delete_count', 97: 'sticker_custom_from_recents_count', 98: 'sticker_deletion_count', 99: 'sticker_emoji_count', 100: 'sticker_emoji_from_recents_count', 101: 'sticker_emoji_list', 102: 'sticker_from_search_count', 103: 'sticker_geo_bitmoji_count', 104: 'sticker_geo_bitmoji_from_recents_count', 105: 'sticker_geo_bitmoji_list', 106: 'sticker_giphy_count', 107: 'sticker_giphy_list', 108: 'sticker_info_count', 109: 'sticker_info_list', 110: 'sticker_info_tap_count', 111: 'sticker_snapchat_count', 112: 'sticker_snapchat_from_recents_count', 115: 'sticker_unlocked_count', 116: 'sticker_unlocked_list', 117: 'sticker_user_enter_search_count', 119: 'swipe_count', 120: 'trimmed', 122: 'video_mode', 123: 'view_time_sec', 124: 'visual_filter_is_seen', 125: 'with_animated', 126: 'with_attachment', 127: 'with_camera_roll', 128: 'with_context_filter_enabled', 129: 'with_context_filter_high_end_model_enabled', 130: 'with_cropping', 131: 'with_gallery', 135: 'sticker_bloops_count', 136: 'sticker_bloops_list', 137: 'sticker_custom_list', 138: 'sticker_interaction_count', 139: 'sticker_interaction_list', 140: 'caption_time_based_use_count', 142: 'lens_collection_id', 146: 'caption_is_background_style', 147: 'sticker_bitmoji_from_favorites_count', 148: 'sticker_cameo_from_favorites_count', 149: 'sticker_custom_from_favorites_count', 158: 'with_attachment_tool_click', 166: 'sticker_camera_roll_count', 183: 'is_continuous_capture', 184: 'triggering_section', 185: 'caption_pin_use_count', 186: 'sound_visualizer_tools', 187: 'sticker_menu_open', 188: 'sticker_pin_use_count', 189: 'sticker_from_caption_count', 190: 'caption_animated_count', 191: 'is_snap_back'}, 1084: {3: 'altitude_meter', 4: 'animated_filter_count', 5: 'animated_sticker_count', 7: 'audio_tool_name', 8: 'brush_cancel_count', 9: 'brush_final_tint_count', 10: 'brush_has_tint', 11: 'brush_resize_count', 12: 'brush_session_count', 13: 'brush_stroke', 14: 'brush_total_tint_count', 17: 'camera', 18: 'camera_mode', 19: 'caption', 20: 'caption_add_count', 21: 'caption_deletion_count', 22: 'caption_has_styling', 23: 'caption_style_list', 24: 'caption_tracking', 25: 'caption_use_count', 26: 'client_message_id', 27: 'context_filter_generated_count', 28: 'context_filter_id', 29: 'context_filter_is_seen', 30: 'context_filter_portrait_type', 31: 'context_filter_sky_type', 32: 'correspondent_count', 33: 'correspondent_guid', 34: 'correspondent_id', 35: 'deleted_segments', 37: 'drawing', 38: 'drawing_v2_brush_strokes', 40: 'enc_geo_data', 41: 'eraser_cancel_count', 42: 'eraser_is_inpainted', 43: 'eraser_last_erase_count', 44: 'eraser_session_count', 45: 'eraser_total_erase_count', 46: 'face_back_camera_count', 47: 'face_front_camera_count', 48: 'facecraft_style_id', 49: 'filter_geofilter_id', 50: 'filter_geofilter_id_list', 54: 'filter_info', 55: 'filter_motion', 56: 'filter_reverse', 59: 'filter_visual', 60: 'filter_weather_temperature_unit', 61: 'filter_weather_view_type_info', 62: 'flash', 63: 'gallery_context_menu_source', 64: 'gallery_media_id', 65: 'gallery_media_sync', 66: 'group_non_unique_user_recipient_count', 67: 'group_unique_user_recipient_count', 68: 'hands_free', 69: 'invite_id_hash', 70: 'invite_recipient_count', 71: 'invite_recipient_shown', 73: 'laguna_device_id', 74: 'laguna_user_agent', 75: 'lens_bundle_url', 76: 'lens_index_count', 77: 'lens_index_pos', 78: 'lens_info', 81: 'magic_cancel_count', 82: 'magic_final_edit_count', 83: 'magic_has_magic_image', 84: 'magic_moment_applied', 85: 'magic_moment_slider_position', 86: 'magic_moment_tried_count', 87: 'magic_session_count', 88: 'magic_total_edit_count', 89: 'media_type', 90: 'mischief_id', 91: 'multi_snap_count', 92: 'multi_snap_index', 94: 'music_track_id', 95: 'prefix_match_sticker_tag_select_count', 96: 'pretype_sticker_tag_select_count', 97: 'product_media_type', 98: 'purikura_cancel_count', 99: 'purikura_last_draw_count', 100: 'purikura_resource_id', 101: 'purikura_session_count', 102: 'purikura_total_edit_count', 103: 'recipient_count', 104: 'reply', 105: 'role_type', 106: 'snap_create_ts', 107: 'snap_session_id', 108: 'snap_time_is_loop', 109: 'snap_time_sec', 110: 'snapcraft_style_id', 112: 'source', 115: 'sticker_bitmoji_count', 116: 'sticker_bitmoji_from_recents_count', 117: 'sticker_bitmoji_list', 120: 'sticker_canvas_id', 122: 'sticker_contextual_list', 123: 'sticker_count', 124: 'sticker_custom_count', 125: 'sticker_custom_create_count', 126: 'sticker_custom_delete_count', 127: 'sticker_custom_from_recents_count', 128: 'sticker_deletion_count', 129: 'sticker_emoji_count', 130: 'sticker_emoji_from_recents_count', 131: 'sticker_emoji_list', 135: 'sticker_geo_bitmoji_count', 136: 'sticker_geo_bitmoji_from_recents_count', 137: 'sticker_geo_bitmoji_list', 138: 'sticker_giphy_count', 139: 'sticker_giphy_list', 140: 'sticker_info_count', 142: 'sticker_info_tap_count', 146: 'sticker_snapchat_list', 147: 'sticker_tracking_count', 148: 'sticker_unlocked_count', 149: 'sticker_unlocked_list', 163: 'visual_filter_is_seen', 165: 'with_animated', 166: 'with_attachment', 183: 'sticker_interaction_count', 184: 'sticker_interaction_list', 185: 'caption_time_based_use_count', 186: 'remix_source_snap_id', 187: 'navigation_action', 188: 'distance_from_snap', 189: 'venue_is_from_search', 190: 'context_session_id', 191: 'source_page_session_id', 192: 'lens_collection_id', 193: 'music_picker_session_id', 194: 'music_track_page_source', 195: 'caption_is_background_style', 196: 'auto_caption_enabled', 197: 'caption_menu_open', 198: 'has_cameos', 201: 'voiceover_enabled', 202: 'with_attachment_tool_click', 203: 'action_ts', 206: 'smart_template_effect', 207: 'auto_crop_enabled', 212: 'friend_feed_shortcut_type', 214: 'sticker_camera_roll_count', 215: 'sticker_camera_roll_list', 216: 'repost_source_snap_id', 218: 'chat_erase_mode', 219: 'snap_erase_mode', 220: 'chat_erase_modes', 221: 'snap_erase_modes', 222: 'full_snap_time_sec', 223: 'segment_time_sec', 224: 'geofilter_venue_id', 225: 'with_mention', 226: 'post_capture_carousel_session_id', 227: 'is_pinched', 228: 'music_lyrics_sticker_type', 229: 'sticker_custom_create_from_suggestions_count', 230: 'sticker_custom_delete_from_suggestions_count', 231: 'with_cropping_state_changed', 233: 'targeting_campaign_id', 234: 'lyrics_rendered_in_lens', 235: 'lyrics_track_id_in_lens', 237: 'client_snap_id', 238: 'snap_editor', 239: 'timeline_edit', 240: 'timeline_layer', 241: 'matched_track_id', 242: 'music_session_id', 243: 'sound_sync_track_id_in_lens', 244: 'triggering_section', 245: 'caption_pin_use_count', 246: 'sound_visualizer_tools', 247: 'sticker_menu_open', 248: 'sticker_pin_use_count', 249: 'sticker_from_caption_count', 250: 'caption_animated_count', 251: 'ranking_results_id'}, 1113: {15: 'camera', 32: 'enc_geo_data', 41: 'filter_geofilter_id', 42: 'filter_geofilter_id_list', 75: 'media_type', 92: 'snap_session_id', 96: 'source', 115: 'sticker_geo_bitmoji_from_recents_count', 116: 'sticker_geo_bitmoji_list', 122: 'sticker_pack_ids', 130: 'story_type', 135: 'venue_tap_index', 146: 'with_geofilter_transition'}, 1292: {2: 'failed_step', 3: 'is_group_conversation', 4: 'lens_size_bytes', 5: 'load_message_attempt_id', 6: 'load_message_attempt_type', 7: 'load_message_end_timestamp', 8: 'load_message_start_timestamp', 9: 'load_message_status', 10: 'load_message_user_present_total_latency_ms', 11: 'media_id', 12: 'media_size_bytes', 13: 'media_type', 14: 'message_id', 15: 'message_type', 16: 'step_latencies_ms', 17: 'user_present_start_timestamp', 21: 'multi_snap_bundle_id', 22: 'segment_count', 23: 'segment_index', 24: 'media_duration_sec'}, 1485: {3: 'is_system', 4: 'notification_type', 7: 'latency_ms', 8: 'notification_id', 9: 'received_client_ts', 11: 'content_id', 12: 'conversation_prefetch_attempted', 13: 'conversation_prefetch_error', 15: 'conversation_prefetch_response_size', 19: 'from_recovery', 21: 'notification_source_client', 22: 'redrive_attempt', 24: 'concurrent_prefetch_count', 25: 'destination_routing_latency_ms', 26: 'in_app_display_preparation_latency_ms', 27: 'payload_deserialization_latency_ms', 28: 'payload_processing_latency_ms', 29: 'receive_to_handler_latency_ms', 30: 'system_display_preparation_latency_ms', 31: 'campaign_event_type', 32: 'from_durable_job', 33: 'logged_out_eligible', 34: 'logged_out_handled', 35: 'notification_avatar_type'}, 1775: {3: 'failed_step', 4: 'is_group_conversation', 6: 'media_type', 7: 'message_id', 8: 'message_receipt_type', 9: 'message_type', 10: 'receive_message_attempt_id', 11: 'receive_message_end_timestamp', 12: 'receive_message_start_timestamp', 13: 'receive_message_status', 14: 'receive_message_total_latency_ms', 15: 'step_latencies_ms', 16: 'is_chat_reply', 17: 'decrypt_latency_us', 18: 'decrypt_result', 19: 'encryption', 20: 'is_sender', 23: 'multi_snap_bundle_id', 24: 'segment_count', 25: 'segment_index', 26: 'media_duration_sec', 27: 'user_pk_id', 28: 'decrypt_failure', 29: 'eel_ack_enabled', 30: 'eel_init_enabled', 31: 'message_version', 32: 'in_active_conversation', 33: 'message_creation_timestamp', 34: 'watermark_diff', 35: 'device_time_offset_ms'}, 2313: {2: 'action', 3: 'attached_info', 4: 'correspondent_guid', 5: 'correspondent_id', 6: 'gesture', 7: 'interaction_context', 8: 'is_exploration_story', 10: 'is_promoted', 11: 'is_subscribed', 12: 'item_id', 13: 'item_layout', 14: 'item_pos', 15: 'item_type', 16: 'item_type_specific', 17: 'page_session_id', 18: 'page_type', 19: 'specs_device_id', 20: 'reranking_id', 21: 'section', 22: 'boot_id', 23: 'firmware_build_version_major', 24: 'source', 25: 'stream_id', 26: 'subitem_id', 27: 'subitem_index', 28: 'tile_id', 30: 'triggering_section', 31: 'variant_id', 33: 'creator_id', 34: 'is_pay_to_promote', 36: 'poster_guid', 37: 'is_share_upsold', 38: 'replies_time_viewed_secs', 39: 'raw_group_id', 40: 'is_blended_feed', 41: 'is_cameos', 42: 'hpo_data', 44: 'topic_id', 45: 'topic_type', 46: 'device_timestamp', 47: 'node_id', 48: 'is_discover_up_next_infinite_scroll', 49: 'context_label_type', 50: 'scrubbing_end_time_sec', 51: 'scrubbing_start_time_sec', 52: 'is_continuous_exploration_story', 53: 'opera_session_id', 54: 'context_session_id', 55: 'comment_id', 56: 'parent_comment_id', 57: 'filter_lens_id', 58: 'firmware_build_version_minor', 59: 'device_u_t_c_timestamp', 60: 'notification_id', 61: 'search_query_id', 62: 'search_session_id', 63: 'mixer_region', 67: 'page_refresh_count', 68: 'in_feed_survey_choice', 69: 'in_feed_survey_distribution_start_first_n', 71: 'in_feed_survey_distribution_strat_random_sampling', 72: 'in_feed_survey_distribution_strategy', 73: 'in_feed_survey_experiment_id', 74: 'in_feed_survey_id', 75: 'in_feed_survey_response_ts', 76: 'share_id', 77: 'original_post_composite_story_id', 78: 'story_type_variant', 80: 'comments_suggested_search_query_text', 81: 'speed', 82: 'is_captured_on_snap_camera', 83: 'in_feed_survey_response_polarity', 84: 'trend_metadata_string', 85: 'interaction_context_pos', 86: 'ranking_results_id', 89: 'in_feed_survey_impression_id', 91: 'opera_navigation_type', 92: 'comment_share_trigger', 93: 'recipient_kind'}, 2317: {2: 'attached_info', 3: 'correspondent_guid', 4: 'correspondent_id', 5: 'exit_event', 6: 'gesture', 7: 'imp_minimal_visible_frac', 8: 'imp_start_ts', 9: 'imp_time_secs', 10: 'is_exploration_story', 11: 'is_magellan', 12: 'is_promoted', 13: 'is_subscribed', 14: 'item_id', 15: 'item_layout', 16: 'item_pos', 17: 'item_type', 18: 'item_type_specific', 19: 'page_session_id', 20: 'page_type', 21: 'specs_device_id', 22: 'reranking_id', 23: 'section', 24: 'boot_id', 25: 'firmware_build_version_major', 26: 'source', 27: 'stream_id', 28: 'teamsnap_id', 29: 'tile_autoplay_time_secs', 30: 'tile_autoplayed', 31: 'tile_id', 32: 'triggering_item_id', 33: 'triggering_item_playlist_offset', 34: 'variant_id', 35: 'with_viewed_state', 36: 'creator_id', 37: 'is_expiring', 38: 'has_cameos', 39: 'poster_guid', 40: 'raw_group_id', 41: 'is_blended_feed', 42: 'ring_badge_type', 43: 'hpo_data', 44: 'broccoli_page_type', 45: 'device_timestamp', 46: 'node_id', 47: 'is_continuous_exploration_story', 48: 'firmware_build_version_minor', 49: 'device_u_t_c_timestamp', 50: 'carousel_row_num', 51: 'topic_id', 52: 'topic_type', 53: 'organic_garm_brand_safety', 54: 'story_type_variant', 55: 'mixer_region', 56: 'lens_id', 57: 'media_type'}, 2320: {2: 'attached_info', 3: 'correspondent_guid', 5: 'entry_event', 6: 'entry_intent', 7: 'exit_event', 8: 'exit_intent', 11: 'is_exploration_story', 14: 'is_promoted', 15: 'is_subscribed', 16: 'item_id', 17: 'item_layout', 18: 'item_pos', 19: 'item_type', 20: 'item_type_specific', 21: 'max_subitem_view_index', 22: 'media_type', 23: 'num_subitems_available', 24: 'num_unique_subitems_viewed', 25: 'opera_navigation_type', 26: 'opera_session_id', 27: 'page_session_id', 28: 'page_type', 29: 'specs_device_id', 30: 'reranking_id', 31: 'section', 32: 'boot_id', 33: 'firmware_build_version_major', 34: 'source', 35: 'stream_id', 36: 'subitem_id', 37: 'subitem_index', 38: 'tile_id', 39: 'total_media_duration_secs', 40: 'total_view_time_secs', 41: 'triggering_item_id', 42: 'triggering_item_playlist_offset', 43: 'triggering_section', 44: 'variant_id', 45: 'view_session_start_ts', 46: 'view_session_type', 47: 'view_time_secs', 48: 'with_viewed_state', 49: 'creator_id', 51: 'has_cameos', 52: 'is_pay_to_promote', 53: 'raw_group_id', 54: 'spotlight_replies_enabled', 55: 'spotlight_replies_live_count', 56: 'is_blended_feed', 57: 'poster_guid', 58: 'is_cameos', 59: 'hpo_data', 63: 'device_timestamp', 64: 'node_id', 65: 'is_discover_up_next_infinite_scroll', 66: 'available_context_cards', 67: 'available_context_types', 68: 'context_c_t_a_visible_latency', 69: 'context_session_id', 71: 'group_story_id', 72: 'is_migrated', 73: 'is_replay', 76: 'num_chats_sent', 77: 'num_snaps_sent', 78: 'num_snaps_viewed', 82: 'snap_index_count', 83: 'snap_index_pos', 84: 'snap_source', 86: 'snap_types', 87: 'story_view_id', 93: 'context_actions', 95: 'story_access_type', 96: 'story_session_id', 97: 'is_continuous_exploration_story', 98: 'notification_id', 99: 'filter_lens_id', 100: 'lens_ranking_id', 101: 'media_playback_session_id', 102: 'lens_customization_id', 103: 'content_share_mischief_id', 104: 'content_sharer_user_id', 105: 'reshare_item_id', 106: 'last_metadata_fetched_ts', 107: 'seek_point_index', 108: 'firmware_build_version_minor', 109: 'device_u_t_c_timestamp', 110: 'carousel_row_num', 117: 'lyrics_track_id_in_lens', 123: 'search_query_id', 124: 'search_session_id', 128: 'mixer_region', 131: 'matched_track_id', 136: 'search_action_id', 137: 'search_result_ranking_id', 138: 'suggested_search_query_text', 139: 'page_refresh_count', 140: 'share_id', 142: 'in_feed_survey_id', 146: 'story_type_variant', 148: 'lens_play_time_secs', 158: 'with_one_tap_to_share', 163: 'one_tap_to_share_ranking_results_id', 165: 'ad_id', 166: 'ad_serve_item_id'}, 2321: {2: 'attached_info', 3: 'correspondent_guid', 5: 'entry_event', 6: 'entry_intent', 7: 'exit_event', 8: 'exit_intent', 11: 'is_exploration_story', 14: 'is_promoted', 15: 'is_subscribed', 16: 'item_id', 17: 'item_layout', 18: 'item_pos', 19: 'item_type', 20: 'item_type_specific', 21: 'max_subitem_view_index', 22: 'media_type', 23: 'num_subitems_available', 24: 'num_unique_subitems_viewed', 25: 'opera_navigation_type', 26: 'opera_session_id', 27: 'page_session_id', 28: 'page_type', 29: 'specs_device_id', 30: 'reranking_id', 31: 'section', 32: 'boot_id', 33: 'firmware_build_version_major', 34: 'source', 35: 'stream_id', 36: 'subitem_id', 37: 'subitem_index', 38: 'tile_id', 39: 'total_media_duration_secs', 40: 'total_view_time_secs', 41: 'triggering_item_id', 42: 'triggering_item_playlist_offset', 43: 'triggering_section', 44: 'variant_id', 45: 'view_session_start_ts', 46: 'view_session_type', 47: 'view_time_secs', 48: 'with_viewed_state', 49: 'creator_id', 51: 'has_cameos', 52: 'is_pay_to_promote', 53: 'raw_group_id', 54: 'spotlight_replies_enabled', 55: 'spotlight_replies_live_count', 56: 'is_blended_feed', 57: 'poster_guid', 58: 'is_cameos', 59: 'hpo_data', 66: 'device_timestamp', 67: 'node_id', 68: 'is_discover_up_next_infinite_scroll', 69: 'available_context_cards', 70: 'available_context_types', 71: 'context_c_t_a_visible_latency', 72: 'context_session_id', 74: 'group_story_id', 75: 'is_migrated', 76: 'is_replay', 79: 'num_chats_sent', 80: 'num_snaps_sent', 81: 'num_snaps_viewed', 85: 'snap_index_count', 86: 'snap_index_pos', 87: 'snap_source', 89: 'snap_types', 90: 'story_view_id', 96: 'context_actions', 98: 'story_access_type', 99: 'story_session_id', 100: 'is_continuous_exploration_story', 101: 'notification_id', 102: 'filter_lens_id', 103: 'lens_ranking_id', 104: 'media_playback_session_id', 105: 'lens_customization_id', 106: 'content_share_mischief_id', 107: 'content_sharer_user_id', 108: 'reshare_item_id', 109: 'last_metadata_fetched_ts', 110: 'seek_point_index', 111: 'firmware_build_version_minor', 112: 'device_u_t_c_timestamp', 117: 'music_track_id', 120: 'lyrics_track_id_in_lens', 126: 'search_query_id', 127: 'search_session_id', 131: 'mixer_region', 136: 'topic_id', 137: 'topic_type', 139: 'search_action_id', 140: 'search_result_ranking_id', 142: 'page_refresh_count', 146: 'in_feed_survey_impression_ts', 147: 'in_feed_survey_item_pos_from_server', 148: 'original_post_composite_story_id', 149: 'story_type_variant', 158: 'trend_metadata_string', 163: 'reposted_by_friend_user_ids', 165: 'comment_share_trigger', 166: 'one_tap_to_share_ranking_results_id'}, 2353: {3: 'animated_filter_count', 4: 'animated_sticker_count', 5: 'audio_tool_name', 9: 'brush_resize_count', 11: 'brush_stroke', 13: 'camera', 14: 'camera_mode', 15: 'camera_source', 16: 'caption', 17: 'caption_add_count', 18: 'caption_deletion_count', 19: 'caption_has_styling', 20: 'caption_style_list', 21: 'caption_tracking', 22: 'caption_use_count', 23: 'capture_session_id', 24: 'community_submission_variant', 25: 'context_filter_generated_count', 26: 'context_filter_id', 27: 'context_filter_is_seen', 29: 'context_filter_sky_type', 33: 'drawing', 40: 'face_back_camera_count', 41: 'face_front_camera_count', 46: 'filter_lens_id', 47: 'filter_motion', 48: 'filter_reverse', 52: 'filter_visual', 55: 'flash', 58: 'gallery_media_id', 59: 'gallery_media_sync', 61: 'group_story_id', 64: 'hands_free', 67: 'invite_id_hash', 71: 'lens_bundle_url', 72: 'lens_index_count', 73: 'lens_index_pos', 74: 'lens_info', 75: 'lens_option_id', 76: 'lens_source', 84: 'media_type', 88: 'music_track_id', 89: 'post_session_client_id', 90: 'poster_guid', 92: 'prefix_match_sticker_tag_select_count', 93: 'pretype_sticker_tag_select_count', 100: 'scene_intelligence_request_id', 101: 'snap_capture_timestamp', 102: 'snap_session_id', 103: 'snap_time', 104: 'snap_time_is_loop', 106: 'source', 109: 'sticker_auto_generated_usage_count', 110: 'sticker_bitmoji_count', 111: 'sticker_bitmoji_from_recents_count', 112: 'sticker_bitmoji_list', 115: 'sticker_canvas_id', 116: 'sticker_contextual_count', 117: 'sticker_contextual_list', 119: 'sticker_custom_count', 120: 'sticker_custom_create_count', 122: 'sticker_custom_from_recents_count', 123: 'sticker_deletion_count', 124: 'sticker_emoji_count', 125: 'sticker_emoji_from_recents_count', 126: 'sticker_emoji_list', 127: 'sticker_from_search_count', 128: 'sticker_game_snippet_count', 129: 'sticker_game_snippet_list', 130: 'sticker_giphy_count', 131: 'sticker_giphy_list', 136: 'sticker_snapchat_count', 137: 'sticker_snapchat_from_recents_count', 138: 'sticker_snapchat_list', 139: 'sticker_tracking_count', 140: 'sticker_unlocked_count', 142: 'sticker_user_enter_search_count', 146: 'story_snap_id', 148: 'story_type', 149: 'story_type_specific', 183: 'source_page_session_id', 184: 'lens_collection_id', 185: 'music_picker_session_id', 186: 'music_track_page_source', 187: 'caption_is_background_style', 193: 'scan_session_id', 195: 'place_item_count', 196: 'place_item_index', 197: 'place_tagged', 198: 'auto_caption_enabled', 201: 'caption_menu_open', 203: 'has_quote', 206: 'sticker_time_based_use_count', 207: 'is_recorded_by_rendering', 209: 'post_capture_lens_id', 210: 'voiceover_enabled', 213: 'scan_query_id', 214: 'scan_request_id', 215: 'scan_response_timestamp_ms', 216: 'scan_result_id', 217: 'snapcode_session_id', 218: 'action_ts', 221: 'smart_template_effect', 223: 'raw_group_id', 224: 'sponsored_lens_ad_id', 226: 'lens_session_id', 229: 'scan_history_session_id', 230: 'friend_feed_shortcut_type', 231: 'detailed_camera_modes', 234: 'custom_t_t_l', 240: 'sticker_camera_roll_count', 241: 'sticker_camera_roll_list', 243: 'related_story_snap_id', 246: 'director_mode_segment_count', 248: 'lens_type', 249: 'with_ctlens_effect', 252: 'repost_source_snap_id', 258: 'full_snap_time_sec', 259: 'segment_time_sec', 266: 'lens_tab_session_id', 268: 'with_mention', 272: 'post_capture_carousel_session_id', 273: 'client_processing_type', 274: 'is_pinched', 276: 'quoted_user_id', 277: 'entry_point', 279: 'is_unsplitted_video', 280: 'music_lyrics_sticker_type', 285: 'with_cropping_state_changed', 290: 'content_source', 291: 'reshare_item_id', 293: 'targeting_campaign_id', 295: 'is_aspect_ratio_button_activated', 297: 'lyrics_track_id_in_lens', 298: 'brightness_value', 302: 'client_snap_id', 303: 'snap_editor', 304: 'timeline_edit', 305: 'timeline_layer', 306: 'matched_track_id', 307: 'night_mode_state', 310: 'is_continuous_capture', 313: 'is_lens_post_capture_locked', 314: 'lens_post_capture_lock_reason', 315: 'creation_media_source', 316: 'cross_post_session_id', 317: 'template_source', 318: 'original_post_composite_story_id', 319: 'story_type_variant', 320: 'triggering_section', 327: 'caption_animated_count', 328: 'send_message_attempt_id', 329: 'sendto_session_id', 330: 'story_post_route', 334: 'story_post_attempt_type', 336: 'is_lens_locked', 337: 'lens_lock_reason', 339: 'collage_info'}, 2378: {9: 'creator_id', 14: 'entry_event', 15: 'entry_intent', 16: 'exit_event', 17: 'exit_intent', 24: 'group_story_id', 29: 'map_session_id', 30: 'map_source_type', 31: 'map_story_type', 35: 'num_snaps_unique_viewed', 36: 'num_snaps_viewed', 41: 'poster_guid', 47: 'server_ranking_id', 48: 'snap_count', 49: 'snap_index_count', 52: 'source', 55: 'story_access_type', 56: 'story_id', 57: 'story_session_id', 58: 'story_type', 59: 'story_type_specific', 61: 'team_snapchat_story_snap_hash', 63: 'time_viewed', 64: 'time_viewed_sans_loading_time_secs', 67: 'view_location_pos', 68: 'view_source', 70: 'is_pay_to_promote', 71: 'place_session_id', 72: 'map_viewport_session_id', 73: 'raw_group_id', 74: 'story_view_id', 76: 'has_cameos', 77: 'is_cameos', 78: 'publisher_id', 79: 'snap_types', 82: 'is_continuous_exploration_story'}, 3638: {2: 'dummy_child_boolean', 6: 'dummy_child_date', 8: 'dummy_child_double', 10: 'dummy_child_enum', 12: 'dummy_child_long', 14: 'dummy_child_string', 16: 'dummy_parent_boolean', 20: 'dummy_parent_date', 22: 'dummy_parent_double', 24: 'dummy_parent_enum', 26: 'dummy_parent_long', 28: 'dummy_parent_string'}, 3665: {2: 'camera', 3: 'exit_method', 4: 'filter_lens_id', 6: 'is_centered', 7: 'is_loaded_on_entry', 8: 'is_loaded_on_exit', 9: 'lens_session_id', 10: 'lens_source', 11: 'lens_type', 12: 'source', 15: 'time_on_screen', 16: 'filter_index_pos', 18: 'ad_id', 19: 'ad_serve_item_id', 20: 'lens_namespace', 21: 'mixer_request_id', 22: 'sponsored_type', 24: 'is_interactable_session', 25: 'is_lens_locked', 26: 'lens_lock_reason', 27: 'media_type', 28: 'post_capture_carousel_session_id'}, 3935: {2: 'has_subscribed_before', 3: 'app_name', 4: 'plan_type', 5: 'result_type', 6: 'cpu_pct', 7: 'total_memory_usage_kb', 8: 'native_heap_memory_usage_kb', 9: 'java_heap_memory_usage_kb', 10: 'graphics_memory_usage_kb', 11: 'code_memory_usage_kb', 12: 'system_memory_usage_kb', 13: 'is_subscribed', 14: 'subscribe_page_type', 15: 'referrer_user_id', 16: 'product_id', 17: 'category_id', 18: 'ranking_request_id', 19: 'run_time_msec', 20: 'active_product_id', 21: 'lens_source', 23: 'source', 24: 'error_reason', 25: 'freemium_group_id', 26: 'is_freemium', 27: 'sub_page_type', 28: 'lens_ranking_request_info'}}
ENUM_TABLES = {'media_type_0': {24: 'NONE', 0: 'VIDEO_NO_SOUND', 1: 'VIDEO', 2: 'IMAGE', 3: 'TEXT', 4: 'APP_INSTALL', 5: 'GIF', 6: 'URL', 7: 'LOCATION', 8: 'PHONE_NUMBER', 9: 'AUDIO', 10: 'WEB', 11: 'STORY', 12: 'SUBSCRIPTION', 13: 'DEEP_LINK_ATTACHMENT', 14: 'AUDIO_STITCH', 15: 'MAP_DOODLE', 16: 'CAMERA', 17: 'SNAPPABLE', 18: 'BLOOP', 19: 'DEPTH', 20: 'PLACE_PROFILE', 21: 'LEAD_GENERATION', 22: 'LENS_COLLECTION', 23: 'LENS_EXPLORER', 25: 'REACTION', 26: 'DWEB_URL', 27: 'MAP_PIN', 29: 'REACTION_EMOJI', 30: 'MAP_SCREENSHOT', 31: 'DEFAULT_BROWSER'}, 'source_0': {0: 'CHAT', 1: 'CAMERA', 2: 'DISCOVER', 3: 'PROFILE', 4: 'PUBLIC_PROFILE', 5: 'STORY', 6: 'STORY_FEED', 7: 'NOTIFICATION', 8: 'EXTERNAL', 9: 'GALLERY', 10: 'CAMERA_QR_SCAN', 11: 'PROFILE_ROLL_QR_SCAN', 12: 'CAMERA_BARCODE_SCAN', 92: 'PERCEPTION_FASHION_SCAN', 13: 'CAMERA_ROLL', 14: 'SUPPORT', 15: 'DISCOVER_LONGFORM_ARTICLE', 16: 'DISCOVER_LONGFORM_VIDEO', 17: 'DISCOVER_EDITION_END', 18: 'MINI_PROFILE', 19: 'GROUP_MINI_PROFILE', 20: 'CAMERA_SEARCH_BOX', 21: 'STICKER_FEELING_LUCKY', 22: 'STICKER_RECOMMENDED', 23: 'SEARCH_QUICK_CHAT', 189: 'SEARCH_AI_BUTTON', 190: 'SEARCH_AI_CARD', 24: 'SEARCH_GROUPS', 25: 'SEARCH_NEW_FRIENDS', 26: 'SEARCH_QUICK_ADD', 27: 'SEARCH_CONTACT', 28: 'SEARCH_UNSPECIFIED', 86: 'LE_SEARCH', 29: 'SEARCH_CONTEXT_MENU', 30: 'SEARCH_SUPER_STORY', 31: 'SEARCH_MAP_CARD', 32: 'SEARCH_LENS_EXPLORER', 33: 'SNAP_ATTACHMENT', 34: 'MAP', 203: 'MAP_CLOUD_FOOTER_TRAY', 147: 'MAP_ADDRESS_TRAY', 35: 'MAP_EXPLORE', 95: 'MAP_FRIENDS_CAROUSEL', 96: 'MAP_MY_BITMOJI_BUTTON', 97: 'MAP_SELF_TAP', 36: 'MAP_REPLY', 37: 'MAP_TRAY', 192: 'MAP_HOME_SETTINGS', 193: 'MAP_HOME_PROFILE', 124: 'MAP_FRIEND_FOCUS_VIEW', 125: 'MAP_GROUP_FOCUS_VIEW', 146: 'MAP_PERSISTED_PIN', 38: 'LOCATION_SHARING_SETTINGS', 39: 'PLACE_PROFILE', 101: 'PLACES_TRAY', 108: 'PLACES_TRAY_SEARCH', 102: 'PLACES_POI', 103: 'SPOTLIGHT', 40: 'SAPS', 41: 'FEED', 42: 'CONTEXT_CARDS', 43: 'CONTEXT_SNAP_REPLY', 44: 'CONTEXT_STORY_REPLY', 243: 'CONTEXT_FANPASS_SNAP_REPLY', 45: 'SETTINGS', 46: 'MY_STORY_SINGLE_SNAP', 47: 'LIVE_STORY', 48: 'GROUP_STORY', 49: 'GROUP_CHAT', 50: 'SHARE', 51: 'DIRECT_SHARE', 52: 'SNAP_DOMO', 53: 'CHAT_HAMBURGER', 54: 'GROUP_CHAT_HAMBURGER', 55: 'CHAT_QUICK_CHAT', 56: 'GALLERY_SEND_TO', 57: 'SNAPCODE', 58: 'LENS', 59: 'LENS_CTA', 60: 'COMMERCE_REVIEW_ORDER_CARD', 61: 'COMMERCE_CHECKOUT', 62: 'COMMERCE_ORDER_DETAILS', 63: 'COMMERCE_SNAP_STORE_SETTINGS_CELL', 64: 'COMMERCE_SPECTACLES_SETTINGS_BUY', 100: 'COMMERCE_SCREENSHOP_MEMORIES', 138: 'COMMERCE_SCREENSHOP_SCANNER', 65: 'WEBVIEW', 66: 'ON_DEMAND_GEOFILTER', 67: 'NEW_CHAT', 68: 'CAMERA_BEFORE_REG', 69: 'HOVA_NAV_BAR', 70: 'ADD_FRIENDS_PAGE', 71: 'CONTACTS_PAGE', 72: 'SEND_TO', 73: 'SHAZAM', 74: 'LOGIN', 75: 'FRIEND_PROFILE', 76: 'GROUP_PROFILE', 77: 'GAMES', 78: 'IN_CHAT_LEADERBOARD_SHARE', 79: 'DEEPLINK', 80: 'STICKER_PREVIEW', 140: 'SHOPPING_LENS_PREVIEW', 81: 'ADS', 82: 'PANEL', 83: 'PANEL_QUICK', 85: 'TOKEN_SHOP', 84: 'SHARE_SHEET', 87: 'CHAT_PLAYBACK', 88: 'FEED_PLAYBACK', 89: 'PROFILE_CAROUSEL_PLAYBACK', 90: 'PROFILE_GALLERY_PLAYBACK', 91: 'PROFILE_GALLERY', 93: 'SNAP_PRO_PROFILE', 94: 'SNAPKIT', 98: 'MUSIC_PICKER', 99: 'IN_APP_NOTIFICATION', 104: 'LAYER_PIN', 105: 'LAYER_TRAY', 106: 'CALL', 107: 'COMMERCE_PROFILE_FAVORITES', 109: 'CAMEOS_STORY', 110: 'LOCKSCREEN', 112: 'QUICK_TAP', 111: 'BITMOJI_OUTFIT_SHARE', 115: 'GAME_SNIPPET_STICKER', 116: 'SHOPPING_LENS_LAUNCHER', 117: 'WEB_BUILDER', 119: 'STORY_SNAP', 120: 'FAMILY_CENTER', 122: 'QUICK_POST', 123: 'STATUS_BAR', 126: 'LENS_INTEROP', 128: 'MY_PROFILE_ACTIVITY_CARD', 129: 'MY_PROFILE_COMMUNITY_BADGE', 130: 'FRIEND_PROFILE_COMMUNITY_BADGE', 131: 'MAP_PIN', 135: 'LOCKSCREEN_WIDGET_CAMERA', 136: 'LOCKSCREEN_WIDGET_PMF', 137: 'LOCKSCREEN_WIDGET_BIRTHDAY', 142: 'MEMORIES_WIDGET', 139: 'FORMA', 148: 'PLUS_MANAGEMENT', 187: 'PLUS_GIFTING', 149: 'CHAT_LOCATION', 158: 'ACTIVITY_CENTER', 163: 'MAIN_CAMERA_ACTION_BUTTON', 165: 'PLUS_UPSELL_CARD', 166: 'NEW_TO_SNAPCHAT_PLUS', 211: 'AI_SNAP_TAB', 194: 'GROUP_CHAT_HEADER_SUBTEXT', 198: 'PLUS_REFERRAL', 183: 'BITMOJI_AVATAR_BUILDER', 184: 'AR_BAR', 185: 'COMMUNITIES', 186: 'ME_TRAY', 191: 'MAP_CHAT_TOGGLE', 195: 'CHAT_LONG_PRESS', 254: 'CREATE_STICKER_BUTTON', 255: 'STICKER_DRAWER_ACTION_MENU', 196: 'PROFILE_ADD_BUTTON', 197: 'CHAT_ADD_MEMBERS_CARD', 199: 'CALL_LOG', 201: 'LANDING_PAGE_CALL', 202: 'LANDING_PAGE', 205: 'EXTERNAL_APP_CLIP', 206: 'BITMOJI_AVATAR_BUILDER_SHOPPABLE_CARD', 207: 'BITMOJI_AVATAR_BUILDER_SHOPPABLE_CARD_FROM_CLOSET', 208: 'BITMOJI_AVATAR_BUILDER_SHOPPING_CART', 209: 'BITMOJI_AVATAR_BUILDER_PLUS_UPSELL_TOAST', 210: 'BITMOJI_AVATAR_BUILDER_BRAND_DETAILS_PAGE', 212: 'MEMORIES_FEATURED_STORY', 213: 'SNAP_FEED', 214: 'WATCH_APP', 215: 'LENS_CAROUSEL', 216: 'PROFILE_CREATOR', 217: 'PROFILE_LENS', 218: 'SOCIAL_UNLOCK_SPOTLIGHT', 219: 'SOCIAL_UNLOCK_SNAP', 220: 'SOCIAL_UNLOCK_STORY', 221: 'DIRECTOR_MODE', 222: 'LENS_CHAT_DRAWER', 223: 'BITMOJI_PLAZA', 224: 'BITMOJI_AVATAR_BUILDER_PLUS_UPSELL_CART_BANNER', 225: 'MAP_PROMOTED_PLACES', 226: 'MAP_SIDEBAR', 227: 'MAP_HEADER', 239: 'STICKER_UPSELL_IN_CHAT', 228: 'SPOTLIGHT_RECOMMEND', 229: 'SPOTLIGHT_REPOST', 230: 'MUTUAL_FRIEND_SECTION', 231: 'MUTUAL_FRIEND_PAGE', 232: 'POST_CAPTURE_CAROUSEL', 233: 'LHS_CAROUSEL_LENS', 234: 'LHS_CAROUSEL_BUTTON', 235: 'CAMERA_TOOLBAR', 236: 'CREATOR_PROFILE', 237: 'CREATOR_STORY', 238: 'CREATOR_STORY_REPLY', 240: 'CREATOR_UNFOLLOW', 241: 'CREATOR_SUB_MANAGEMENT', 242: 'SEND_TO_MASS_SNAP', 245: 'CREATOR_STORY_UPSELL_STICKER', 246: 'CREATOR_STORY_UPSELL_PAYWALL', 248: 'CREATOR_STORY_UPSELL_HEADER', 258: 'PROFILE_CREATOR_UPSELL_CARD', 244: 'PUBLIC_GROUPS_SEARCH', 247: 'NEAR_ME_SHORTCUT', 249: 'QUICK_SHARE', 250: 'ONE_TAP_SHARE', 251: 'NOTIFICATION_CENTER', 252: 'SHARE_YOURS', 253: 'EXTERNAL_CONTACT', 256: 'EXTERNAL_CONTACT_CALL', 257: 'EXTERNAL_CONTACT_CHAT', 259: 'SOUND_TOPIC_PAGE', 260: 'LIVE_ACTIVITY', 261: 'CHAT_HEADER', 262: 'CHAT_CALL_CARD', 263: 'OPERA_MEDIA_PILL', 264: 'AI_PROMPT_EDIT_GATE', 265: 'SPOTLIGHT_IN_CHAT', 266: 'APP_BACKGROUND', 267: 'FEED_KEBAB_MENU', 268: 'QUICK_CUT_CTA', 269: 'QUICK_CUT_NEXT', 270: 'QUICK_CUT_PREVIEW_PLAYBACK_COMPLETE', 271: 'QUICK_CUT_PREVIEW_SAVE', 272: 'QUICK_CUT_PREVIEW_POST', 273: 'QUICK_CUT_PREVIEW_SEND_TO', 274: 'QUICK_CUT_PREVIEW_CREATIVE_TOOLS', 275: 'QUICK_CUT_PREVIEW_ON_SCREEN_EDIT', 276: 'QUICK_CUT_PREVIEW_LENS_CAROUSEL_SCROLL'}, 'message_type_0': {0: 'MEDIA', 1: 'STICKER', 2: 'NOTE', 3: 'DISCOVER_SHARE', 4: 'STORY_REPLY', 5: 'SPEEDWAY', 6: 'SNAPCHATTER', 7: 'STORY_SHARE', 56: 'GROUP_STORY_SHARE', 8: 'TEXT', 9: 'CUSTOM_STICKER', 28: 'MAP_DROP_SHARE', 10: 'MAP_HEAT_SNAP_SHARE', 11: 'MAP_STORY_SNAP_SHARE', 12: 'MAP_SCREENSHOT_SHARE', 13: 'MAP_STORY_SHARE', 14: 'SEARCH_STORY_SHARE', 15: 'MESSAGE_PARCEL', 16: 'LOCATION_SHARE', 25: 'LIVE_LOCATION_SHARE', 37: 'LIVE_LOCATION_GROUP_SHARE', 17: 'LOCATION_REQUEST', 18: 'GAME_SCORE_SHARE', 19: 'SNAP_PRO_PROFILE_SHARE', 20: 'SNAP_PRO_SNAP_SHARE', 21: 'GAME_CLOSE', 22: 'CANVAS_APP_SHARE', 23: 'SNAP', 24: 'SPOTLIGHT_STORY_SHARE', 26: 'BITMOJI_OUTFIT_SHARE', 27: 'CREATIVE_TOOL_ITEM', 29: 'FAMILY_CENTER_INVITE', 30: 'SNAP_KIT_INVITE_SHARE', 31: 'BLOOPS_STORY_SHARE', 32: 'SNAP_PRO_SAVED_STORY_SHARE', 34: 'PLACE_PROFILE_SHARE', 35: 'PLACE_STORY_SHARE', 36: 'SAVED_STORY_SHARE', 38: 'SPOTLIGHT_COMMENT', 39: 'TINY_SNAPS', 40: 'PREMIUM_STORY_SHARE', 41: 'PROMPT_LENSES_RESPONSE', 42: 'MAP_REACTION', 43: 'FAMILY_CENTER_LOCATION_REQUEST', 44: 'REPLY_REACTIONS', 45: 'GAME_LENS', 46: 'DELPHI_RESPONSE', 47: 'PUBLIC_GROUPS_MESSAGE_SHARE', 48: 'PUBLIC_GROUPS_INVITE', 49: 'VISITED_BY_SHARE', 50: 'SPORTS_GAME_MESSAGE_SHARE', 51: 'BOT_RESPONSE', 52: 'LIVE_LOCATION_REQUEST', 53: 'EVENT_INVITE', 54: 'POLL', 55: 'SOUND_SHARE', 57: 'MY_SELFIE_INVITE', 58: 'MY_SELFIE_CREATED', 59: 'GIFT'}, 'friendship_status_0': {0: 'NONE', 1: 'FOLLOWING', 2: 'FOLLOWED', 3: 'MUTUAL', 4: 'BLOCKED'}, 'lens_source_0': {0: 'CAMERA', 1: 'REPLY_CAMERA', 2: 'VIDEOCHAT', 3: 'SNAPCODE', 4: 'LOGIN_CAMERA', 5: 'PREVIEW', 6: 'MEMORIES', 7: 'ON_DEMAND', 8: 'DISCOVER', 9: 'STORY', 10: 'AD_TO_LENS', 11: 'REPLY_TO_SNAP', 12: 'SCAN', 13: 'CREATE', 22: 'SHOPPING', 14: 'LENS_EXPLORER', 15: 'FAVORITE_CAROUSEL', 16: 'FAVORITE_PAGE', 17: 'COLLECTION', 18: 'SCAN_AR_BAR', 19: 'SCAN_BUTTON', 20: 'SCAN_PH', 26: 'SCAN_HISTORY', 42: 'SCAN_RTS_OBJECTS', 21: 'FAVORITE_CAROUSEL_MAIN', 23: 'FILTER_CAROUSEL', 24: 'POST_CAPTURE_EXPLORER', 25: 'MINI', 27: 'LE_CAROUSEL_MAIN', 28: 'LENS_ACTIVITY_CENTER', 29: 'GROWTH_NOTIFICATIONS', 30: 'MASS_SNAP', 31: 'CHAT_FEED_PSA', 32: 'CAMERA_ROLL', 33: 'CONTEXT', 48: 'CONTEXT_CARD_SNAP', 49: 'CONTEXT_CARD_STORY', 50: 'CONTEXT_CARD_SPOTLIGHT', 51: 'CONTEXT_CARD_CHAT', 34: 'LE_TOOLBAR', 35: 'QUICK_EDIT_BAR', 36: 'SMART_CTA', 37: 'PREVIEW_TOOLBAR', 38: 'MASS_CHAT', 39: 'BILLBOARD_FHP', 40: 'QUICK_EDIT_BAR_MEMORIES', 41: 'DIRECTOR_MODE', 43: 'AR_BAR', 44: 'INFO_CARD_SIMILAR_LENSES', 45: 'MEMORIES_CREATE_BUTTON', 46: 'MISSED_CALL_PAGE', 47: 'MEMORIES_GENERATIVE_AI', 52: 'AR_BAR_SEARCH', 53: 'QUICK_CUT', 54: 'SEARCH', 55: 'POST_CAPTURE_AR_BAR', 56: 'LENS_STORY', 57: 'AR_BAR_VIDEOCHAT', 58: 'AR_BAR_PREVIEW_MODE', 59: 'CHAT_DRAWER', 60: 'MESSAGE_CTA', 61: 'FRIENDS_FEED_CTA', 62: 'SPOTLIGHT_GAMES_FEED', 63: 'GAMES_EXPLORER', 64: 'AI_CREATION_FLOW', 65: 'TURN_REPLY', 66: 'GAMES_FRIENDS_FEED', 67: 'GAMES_EXPLORER_IN_CALL'}, 'lens_type_0': {0: 'BUNDLED', 1: 'GEO', 2: 'SCHEDULED', 3: 'SCAN_UNLOCKED', 4: 'ARCADIA', 5: 'TEST', 6: 'PRELOGIN', 7: 'SCHEDULED_REAR', 8: 'PUSHED_FROM_STUDIO', 9: 'PINNED', 10: 'ON_DEMAND', 11: 'SOCIAL_UNLOCKED', 12: 'SCHEDULED_PRECACHED', 13: 'PICKED', 14: 'GROWTH_NOTIFICATIONS', 15: 'MASS_SNAP', 16: 'CHAT_FEED_PSA', 17: 'SMART_CTA', 18: 'MASS_CHAT', 19: 'BILLBOARD_FHP', 20: 'AR_BAR', 21: 'SIMILAR_LENSES', 22: 'AR_BAR_SEARCH', 23: 'GAME_EXPLORER', 24: 'GAME_EXPLORER_AUTO_PICKED', 25: 'GAMES_FRIENDS_FEED'}, 'source_1': {0: 'FEED', 1: 'FEED_SNAP_REPLY', 2: 'FEED_TAP_TO_CHAT', 3: 'IN_CHAT', 4: 'QUICK_SNAP', 5: 'DOUBLE_TAP', 6: 'DISCOVER', 7: 'STORY', 8: 'CAMERA', 9: 'MINI_PROFILE', 10: 'GROUP_MINI_PROFILE', 11: 'CAMERA_ROLL', 12: 'GALLERY', 106: 'GOOGLE_PHOTO_PICKER', 13: 'GALLERY_PRIVATE', 14: 'GALLERY_STORY', 15: 'MEMORIES_POCKET', 16: 'MEMORIES_RECENTLY_TAKEN', 17: 'STORY_FEED', 18: 'ADD_TO_STORY', 19: 'SEARCH_UNSPECIFIED', 20: 'LE_SEARCH', 21: 'SEARCH_QUICK_CHAT', 22: 'SEARCH_GROUPS', 23: 'SEARCH_NEW_FRIENDS', 24: 'SEARCH_QUICK_ADD', 25: 'SEARCH_CONTACT', 26: 'SCREENSHOT', 27: 'SAPS', 28: 'STORY_SETTINGS', 29: 'SHARE', 30: 'DIRECT_SHARE', 31: 'SNAP_DOMO', 32: 'HAMBURGER', 33: 'PROFILE', 61: 'MAP', 34: 'MAP_DOODLE', 35: 'MAP_SCREENSHOT', 36: 'MAP_REPLY', 37: 'STORY_REPLY', 38: 'CONTEXT_REPLY', 39: 'GALLERY_SEND_TO', 40: 'EAGLE_SEARCH', 41: 'CAMERA_BEFORE_REG', 42: 'CONTEXT_STORY_REPLY', 43: 'CONTEXT_SNAP_REPLY', 44: 'OFFICIAL_ACCOUNT', 45: 'LE_PREVIEW', 46: 'LENS_CREATOR', 47: 'FORWARDED_MESSAGE', 48: 'GAMES_SNIPPET', 49: 'PROFILE_SAVED_CHAT_MEDIA', 50: 'MEMORIES_SCAN_VR', 51: 'CANVAS_APP_SHARE_MESSAGE', 52: 'CANVAS_APP_SHARE_CAMERA', 53: 'PROFILE_TOPIC', 54: 'LENS_TOPICS', 55: 'AURA', 56: 'SHARE_SHEET', 57: 'MAP_LENS', 58: 'CAMEOS_STORY', 59: 'COMMERCE_PRODUCT', 60: 'SPOTLIGHT', 62: 'QUICK_TAP', 64: 'LOCKSCREEN', 63: 'UNLOCK_TO_CAMERA', 65: 'GALLERY_SCREENSHOTS', 66: 'PALMTREE', 67: 'SHOPPING_LENS_LAUNCHER', 69: 'QUICK_POST_GALLERY', 70: 'QUICK_POST_CAMERA_ROLL', 80: 'QUICK_POST_CAMERA', 107: 'PLUS_REFERRAL', 71: 'SPOTLIGHT_SHORTCUT', 72: 'FEED_LENS_CTA_SUGGESTION', 73: 'CREATIVE_KIT_REMIX', 74: 'DUAL_CAM_SHORTCUT', 75: 'FORMA', 77: 'CREATIVE_KIT', 79: 'MADE_FOR_US', 78: 'MUSIC_SYNC_MEMORIES_CAMERA_ROLL', 81: 'DRAFTS', 82: 'LENS_ACTIVITY_CENTER', 83: 'GROWTH_NOTIFICATIONS', 84: 'MASS_SNAP', 85: 'FORWARDED_MESSAGE_FROM_ACTION_MENU', 86: 'FORWARDED_MESSAGE_FROM_CTA', 87: 'CHAT_MEDIA', 89: 'FRIENDS_FEED_BILLBOARD', 90: 'GALLERY_DM_DRAFT', 91: 'ACTIVITY_CENTER', 92: 'BIRTHDAY', 93: 'BITMOJI_OUTFIT_SHARE', 94: 'DREAMS', 95: 'SPOTLIGHT_ACTION_CREATE', 96: 'SPOTLIGHT_ACTION_UPLOAD', 97: 'COMMUNITY_NOTIFICATION', 98: 'TEMPLATE', 99: 'QUOTED_REPLY_CAMERA', 100: 'QUOTED_REPLY_CAMERA_ROLL', 101: 'QUOTED_REPLY_MEMORIES', 102: 'CALL', 103: 'CONTENT', 104: 'MAP_SNAP', 105: 'MAP_FOOTSTEPS', 108: 'SPOTLIGHT_SUBMISSION_FLOW', 109: 'LENS_CHAT_DRAWER', 110: 'BITMOJI_PLAZA', 111: 'QUICK_CUT', 112: 'SPOTLIGHT_REPOST', 115: 'CAMERA_TOOLBAR', 116: 'EDIT_RESEND', 117: 'AI_SNAP_TAB', 119: 'PROFILE_QUICK_POST_CAMERA_ROLL', 120: 'PROFILE_QUICK_POST_CAMERA', 122: 'GAME_MESSAGE_CTA', 123: 'EXTERNAL_DEEP_LINK', 124: 'TEXT_MODE', 125: 'AI_CAMERA_MODE', 126: 'MY_AI_QUICK_CAPTURE', 127: 'AI_REMIX', 128: 'CAMERA_ROLL_CAMERA', 129: 'MAIN_CAMERA_ACTION_BUTTON', 130: 'MODULAR_CAMERA', 131: 'MEMORIES_RECENT_CAPTURE_BADGE', 135: 'PUBLIC_STORY_REPOST'}, 'camera_mode_0': {0: 'NONE', 1: 'TIMER', 8: 'VIDEO_TIMER', 2: 'PORTRAIT', 3: 'BATCH_CAPTURE', 4: 'SNAP_3D', 5: 'TIMELINE', 6: 'MUSIC', 7: 'GRID_LEVEL', 9: 'NIGHT', 10: 'TONE', 11: 'DIRECTOR_MODE', 12: 'MULTI_CAM_MODE', 13: 'GREEN_SCREEN_MODE', 14: 'SPEED_MODE', 15: 'ULTRA_WIDE_MODE', 16: 'MULTI_CAM_FALLBACK_MODE', 17: 'VIDEO_STABILIZATION', 18: 'REMIX', 19: 'SELFIE_SETTINGS', 20: 'RING_FLASH_MODE', 21: 'CLOSEUP_CAPTURE', 22: 'AI_MODE', 23: 'TEXT_MODE', 24: 'MY_AI_QUICK_CAPTURE', 25: 'ASPECT_RATIO', 26: 'HD_MODE', 27: 'HANDS_FREE'}, 'page_type_0': {0: 'ADD_BY_USERNAME', 1: 'ADD_FRIENDS', 2: 'ADDED_ME', 3: 'MY_FRIENDS', 4: 'CAMERA_VIEWFINDER', 5: 'CAMERA_PREVIEW', 6: 'CAMERA_SEND_TO', 7: 'CAMERA_SEND_TO_SEARCH', 8: 'CONTEXT_MENU', 9: 'PROFILE', 190: 'PROFILE_PILL_LIST', 10: 'PROFILE_FRIEND_LIST', 253: 'PROFILE_FOLLOWERS_LIST', 254: 'PROFILE_FOLLOWING_LIST', 11: 'PROFILE_ACTION_BAR', 12: 'PROFILE_ADD_FRIEND', 13: 'PUBLIC_PROFILE', 14: 'PUBLIC_PROFILE_MANAGEMENT', 15: 'SNAPCODE_PAGE', 16: 'SEARCH', 17: 'STORY_FEED', 18: 'STORY', 197: 'FRIEND_STORY', 198: 'PUBLIC_STORY', 124: 'SOUND_TOPIC', 96: 'TOPIC', 203: 'TOPIC_SPOTLIGHT', 204: 'TOPIC_FRIEND_STORY', 205: 'TOPIC_PUBLIC_STORY', 19: 'DISCOVER_FEED', 20: 'DISCOVER_MANAGEMENT', 21: 'DISCOVER_EDITION', 22: 'CHAT_FEED', 23: 'CHAT', 24: 'CHAT_BURGER', 122: 'CHAT_HEADER_TITLE', 123: 'CHAT_HEADER_SUBTEXT', 229: 'CHAT_PRESENCE_PILL_ONE_ON_ONE', 230: 'CHAT_PRESENCE_PILL_GROUP', 25: 'FULL_QUICK_ADD', 26: 'FULL_QUICK_ADD_STORIES', 27: 'EXTERNAL', 28: 'SETTINGS', 97: 'PAY_HUB', 130: 'ACTIVITY_FEED', 29: 'REGISTRATION_USER_SPLASH_SCREEN', 30: 'REGISTRATION_USER_SIGNUP', 31: 'REGISTRATION_PERMISSIONS', 184: 'REGISTRATION_USER_CLIENT_INTEGRITY', 32: 'REGISTRATION_USER_SIGNUP_EMAIL', 33: 'REGISTRATION_USER_SIGNUP_PASSWORD', 34: 'REGISTRATION_USER_SIGNUP_BIRTHDAY', 35: 'REGISTRATION_USER_SIGNUP_USERNAME', 36: 'REGISTRATION_USER_SIGNUP_SUGGEST_USERNAME', 183: 'REGISTRATION_USER_SIGNUP_CAPTCHA', 37: 'REGISTRATION_USER_PHONE', 38: 'REGISTRATION_USER_CAPTCHA', 39: 'REGISTRATION_USER_CONTACT', 129: 'REGISTRATION_USER_CONTACT_PRE_PROMPT', 40: 'REGISTRATION_USER_FIND_FRIENDS_SPLASH', 41: 'REGISTRATION_USER_FIND_FRIENDS_SNAPCHATTERS', 42: 'REGISTRATION_USER_FIND_FRIENDS_NONSNAPCHATTERS', 43: 'REGISTRATION_USER_DISPLAY_NAME', 44: 'REGISTRATION_USER_NAME_BIRTHDAY', 45: 'REGISTRATION_USER_SET_PHONE', 46: 'REGISTRATION_USER_VERIFY_PHONE', 196: 'REGISTRATION_USER_ONBOARDING_SUBSCRIPTION', 47: 'REGISTRATION_RESET_PASSWORD', 48: 'REGISTRATION_DATA_SAVING_MODE', 49: 'REGISTRATION_CPV_VIDEO', 104: 'REGISTRATION_PHONE_COUNTRY_CODE', 50: 'GALLERY_LAGUNA_TRANSFER', 51: 'GALLERY_BROWSE_SNAP', 52: 'LAGUNA_PAIRING', 53: 'LAGUNA_SETTING', 221: 'QUICK_CUT', 54: 'MAP', 55: 'MAP_ONBOARDING', 56: 'LOCATION_SHARING_SETTINGS', 57: 'MAP_PLACES_ONBOARDING', 186: 'MF_CITY_STORIES', 187: 'MF_HEATMAP_STORIES', 188: 'MF_POI_STORIES', 189: 'MF_PLACE_STORIES', 58: 'STORY_VIEWERS_LIST', 59: 'REGISTRATION_USER_LOGIN', 60: 'REGISTRATION_USER_ONE_TAP_LOGIN', 61: 'REGISTRATION_TWO_FACTOR', 62: 'LOGIN_ON_DEMAND_VERIFICATION', 63: 'LOGIN_ODLV_LANDING', 64: 'LOGIN_ODLV_VERIFYING', 65: 'LOGIN_TWO_FACTOR_AUTHENTICATOR', 66: 'LOGIN_TWO_FACTOR_SMS', 158: 'LOGIN_EMAIL_VERIFICATION_VERIFYING', 67: 'ACCOUNT_RECOVERY_SELECT_CREDENTIAL', 68: 'ACCOUNT_RECOVERY_USERNAME_EMAIL_CREDENTIAL', 69: 'ACCOUNT_RECOVERY_PHONE_CREDENTIAL', 70: 'ACCOUNT_RECOVERY_VERIFY_PHONE', 71: 'ACCOUNT_RECOVERY_EMAIL_SENT', 72: 'ACCOUNT_RECOVERY_RESET_PASSWORD', 73: 'ACCOUNT_RECOVERY_RESET_PASSWORD_SUCCESS', 74: 'ACCOUNT_RECOVERY_DISPLAY_NAME_CONFIRM', 75: 'ACCOUNT_RECOVERY_PROFILE', 108: 'ACCOUNT_RECOVERY_CHALLENGE_SELECTION', 109: 'ACCOUNT_RECOVERY_CHALLENGE_USERNAME', 110: 'ACCOUNT_RECOVERY_CHALLENGE_EMAIL', 111: 'ACCOUNT_RECOVERY_CHALLENGE_DISPLAYNAME', 112: 'ACCOUNT_RECOVERY_CHALLENGE_BIRTHDAY', 76: 'LENS_EXPLORER', 77: 'LENS_EXPLORER_CREATOR', 78: 'COMMERCE_PRODUCT', 79: 'COMMERCE_FRIEND_SELECTOR', 80: 'PROFILE_ACTION_MENU', 81: 'CAMERA', 82: 'GROUP_PROFILE', 83: 'GALLERY_SAVED_TAB', 271: 'LOCKED_SNAPS', 272: 'ARCHIVE', 273: 'ARCHIVE_CARD', 274: 'STORAGE_MANAGE', 275: 'ARCHIVE_INFO', 84: 'PREMIUM_FEED', 92: 'SPOTLIGHT_FEED', 125: 'SUPER_FEED', 85: 'COGNAC', 86: 'COGNAC_LEADERBOARD', 87: 'RECOMMENDED_ACCOUNT', 88: 'PROFILE_SAVED_MEDIA', 89: 'REGISTRATION_BITMOJI_PRE_PROMPT', 226: 'REGISTRATION_BITMOJI_PRE_PROMPT_BITMOJI_APP', 90: 'REGISTRATION_BITMOJI_LIVE_MIRROR', 91: 'REGISTRATION_BITMOJI_LIVE_MIRROR_INTERSTITIAL', 94: 'BITMOJI_CREATION_NOTIFICATION', 93: 'PROFILE_LINK_DEEPLINK', 98: 'LOGIN_KIT', 95: 'MUSIC_PICKER', 131: 'MUSIC_PICKER_TRENDING_SOUNDS', 142: 'MUSIC_FILTER', 220: 'PREVIEW_RECOMMENDATION', 199: 'MUSIC_LENS_RECOMMENDATION_CAMERA_AUTOAPPLY', 201: 'MUSIC_LENS_EXTERNAL_PLAYBACK', 255: 'SPOTLIGHT_TRENDING_SOUNDS', 99: 'SET_PHONE_OVERLAY', 100: 'PHONE_SETTINGS', 101: 'TWO_FACTOR_SETTINGS', 102: 'FORGOT_PASSWORD_SETTINGS', 103: 'LOGIN_WITH_CODE', 105: 'CALL', 106: 'FRIEND_PROFILE', 107: 'PALMTREE', 115: 'BITMOJI_CAMERA_TAKEOVER', 116: 'CHAT_OUTFIT_SHARE', 126: 'BITMOJI_FASHION_SHARE_DEEPLINK', 194: 'IDENTITY', 209: 'IDENTITY_FASHION_CAROUSEL', 117: 'CAMERA_TOOLBAR', 119: 'PREVIEW_TOOLBAR', 120: 'PREVIEW_SCRUBBER', 127: 'SCAN', 128: 'WEB_BUILDER', 195: 'PLUS_APP_THEME_V2', 135: 'PLUS_SUBSCRIBE', 136: 'PLUS_MANAGEMENT', 137: 'PLUS_TAKEOVER', 149: 'PLUS_GIFTING', 163: 'PLUS_OFFBOARD_SURVEY', 191: 'PLUS_SUBSCRIBE_UPGRADE', 202: 'PLUS_SNAP_MODES_TRAY', 265: 'PLUS_UNIFIED_PAYWALL', 237: 'CREATOR_UPSELL', 238: 'SUGGESTED_CREATORS', 239: 'CREATOR_PAYWALL', 240: 'CREATOR_PROFILE', 241: 'CREATOR_STORY', 242: 'CREATOR_STORY_REPLY', 245: 'CREATOR_SUB_MANAGEMENT', 248: 'CREATOR_STORY_UPSELL_STICKER', 249: 'CREATOR_STORY_UPSELL_PAYWALL', 246: 'MY_CREATOR_SUB_MANAGEMENT', 247: 'SEND_TO_MASS_SNAP_NOTIFICATION', 138: 'OPERA', 139: 'PRIVATE_PROFILES_DEEPLINK', 165: 'SHARE_MY_PROFILE_DEEPLINK', 140: 'COMMUNITIES_DEEPLINK', 235: 'COMMUNITIES_MEMBERS', 236: 'COMMUNITIES_GROUPS', 146: 'CONTENT_DEEP_LINK', 147: 'MINI_TRAY', 148: 'MUSIC_SYNC_MEMORIES_CAMERA_ROLL', 264: 'CREATE_STICKER_TRAY', 166: 'ACTIVITY_CENTER', 192: 'CAMERA_MINI_CAROUSEL', 193: 'SOUND_PILL', 210: 'AGE_VERIFICATIONL_BIRTHDAY_SELECTION', 211: 'AGE_VERIFICATIONL_VERIFICATION_METHOD', 212: 'AGE_VERIFICATIONL_WEBVIEW_CHALLENGE', 213: 'AGE_VERIFICATIONL_DIALOG_UNDERAGE', 214: 'AGE_VERIFICATIONL_DIALOG_DETAULT_ERROR', 215: 'AGE_VERIFICATIONL_DIALOG_INVALID_PARENT_EMAIL', 216: 'AGE_VERIFICATIONL_DIALOG_PARENT_EMAIL_INPUT', 217: 'AGE_VERIFICATIONL_DIALOG_PARENT_EMAIL_COMPLETE', 218: 'AGE_VERIFICATIONL_DIALOG_PARENT_VERIFY_SUCCESS', 219: 'AGE_VERIFICATIONL_DIALOG_PARENT_VERIFY_FAILURE', 231: 'AGE_VERIFICATION_REGISTRATION_CONFIRMATION', 232: 'AGE_VERIFICATION_REGISTRATION_FAILURE', 256: 'AGE_VERIFICATION_RESULT', 257: 'AGE_VERIFICATION_WEBVIEW_TOS', 258: 'AGE_VERIFICATION_PENDING', 259: 'AGE_VERIFICATION_ENTRY', 260: 'AGE_VERIFICATION_DECLARED_AGE_GATE', 261: 'AGE_VERIFICATION_POST_REGISTRATION_LANDING', 262: 'AGE_VERIFICATION_POST_REGISTRATION_INELIGIBLE', 263: 'AGE_VERIFICATION_DECLARED_AGE_INELIGIBLE', 206: 'NATIVE_APPEAL_TRAY', 207: 'NATIVE_APPEAL_FORM', 208: 'NATIVE_APPEAL_STATUS', 222: 'PHONE_FIRST_SPLASH', 223: 'EMAIL_FIRST_SPLASH', 224: 'LOGIN_ACCOUNT_CONFIRMATION', 225: 'PHONE_EMAIL_FIRST_VERIFICATION_CODE', 227: 'AVATAR_BUILDER', 228: 'CONTENT_COMMENTS_SNAP_REPLIES', 233: 'CONTENT_SNAP_REPLY_ORIGINAL_STORY', 234: 'CONTENT_COMMENTS_TRAY', 250: 'REGISTRATION_USER_SIGNUP_PASSKEY', 251: 'REGISTRATION_USER_SIGNUP_PASSKEY_PENDING', 252: 'REGISTRATION_USER_SIGNUP_PASSKEY_FAILURE', 266: 'SPOTLIGHT_UPLOAD_BANNER', 267: 'GAMES_VIEW', 268: 'SPOTLIGHT_IN_CHAT', 269: 'AUDIO_CALL', 270: 'VIDEO_CALL'}, 'correspondent_type_0': {0: 'REGULAR', 1: 'INFLUENCER'}, 'send_source_1': {0: 'SELECT_MODE', 1: 'CHAT_DRAWER', 2: 'CHAT_DRAWER_PREVIEW', 3: 'SCREENSHOT', 4: 'QUICK_ACTION_MENU', 5: 'CONTEXT_MENU', 6: 'GRID_ACTION_MENU', 7: 'FULLSCREEN_ACTION_MENU', 8: 'PREVIEW', 9: 'SEND_TO', 10: 'MEMORIES_POCKET', 11: 'RECENTLY_TAKEN', 12: 'CONSOLIDATED_STORY', 13: 'STORY_EDITOR', 14: 'FAVORITE_SNAPS_STORY', 15: 'SELECT_MODE_TAP', 16: 'SELECT_MODE_LONG_PRESS', 17: 'DISCOVER', 18: 'PROFILE', 19: 'QUICK_POST'}, 'item_type_0': {0: 'UNSPECIFIED', 1: 'FRIEND', 2: 'PUBLISHER', 3: 'PROMOTED', 4: 'OFFICIAL', 5: 'PUBLIC', 27: 'SAVED_STORY', 6: 'CURATED', 7: 'DYNAMIC', 8: 'MAP', 9: 'GROUP', 10: 'LIVE', 11: 'SOLO', 12: 'LENS_OBJECT', 25: 'LENS_COLLECTION', 13: 'INTEREST', 14: 'INTEREST_RELATED', 15: 'PRIVATE', 16: 'CUSTOM', 17: 'GEO', 18: 'CREATOR', 19: 'PIVOT', 20: 'TOOLTIP', 21: 'LENS_CHALLENGE_STORY', 22: 'COGNAC', 23: 'COMMUNITY', 24: 'BUTTON', 26: 'SHARED', 28: 'SHARED_COMMUNITY', 29: 'MY_STORY_VARIANT', 30: 'GROUP_CHAT', 31: 'FAN_PASS', 32: 'LENS_STORY', 33: 'TILED_INTERSTITIAL', 34: 'FRIEND_OF_GROUP'}, 'action_0': {0: 'VIEW', 1: 'OPEN_ACTION_MENU', 2: 'SEND', 3: 'SHARE_EXTERNALLY', 4: 'SHARE_EXTERNALLY_PANEL_READY', 5: 'SHARE_EXTERNALLY_COMPLETED', 6: 'FAVORITE', 7: 'UNFAVORITE', 8: 'HIDE', 79: 'HIDE_CREATOR', 80: 'HIDE_STORY', 9: 'UNHIDE', 10: 'VIEW_RELATED_SNAPCHATTER_STORY', 11: 'FAVORITE_RELATED_SNAPCHATTER', 12: 'UNFAVORITE_RELATED_SNAPCHATTER', 13: 'EXPAND_SECTION', 14: 'ADD_FRIENDS_BUTTON_CLICK', 15: 'REPORT_INAPPROPRIATE', 16: 'REPORT_IRRELEVANT', 17: 'REPORT_IRRELEVANT_NEW', 18: 'REPORT_NUDITY', 19: 'REPORT_HATE_OR_HARASSMENT', 20: 'REPORT_VIOLENCE', 21: 'REPORT_ILLEGAL', 22: 'REPORT_SHOCKING', 23: 'REPORT_OTHER', 24: 'REPORT_SPAM', 25: 'REPORT_INFRINGEMENT_COPYRIGHT', 26: 'REPORT_INFRINGEMENT_TRADEMARK', 27: 'REPORT_INFRINGEMENT_PUBLICITY', 28: 'OPT_INTO_NOTIFICATION', 29: 'OPT_OUT_OF_NOTIFICATION', 30: 'MANUAL_ADVANCE_ITEM', 31: 'GO_TO_PREV_ITEM', 32: 'AUTO_ADVANCE_ITEM', 33: 'MANUAL_ADVANCE', 34: 'GO_TO_PREV', 35: 'AUTO_ADVANCE', 36: 'SHOW_CONTEXT_CARDS', 37: 'TAP_CONTEXT_CARD', 38: 'BOOST', 39: 'UNBOOST', 40: 'OPEN_CONTEXT_MENU', 41: 'SCREENSHOT', 42: 'PRESS_SHOW_MORE', 43: 'PRESS_VIEW_EARLIER', 44: 'ONBOARD_MAP', 45: 'OPT_OUT_MAP', 46: 'NAVIGATE_PAST_AT_UP_NEXT', 47: 'DISMISS_AT_UP_NEXT', 48: 'OPEN_MINI_PROFILE_AT_UP_NEXT', 49: 'ENABLE_CAPTION', 50: 'UNLOCK_LENS', 86: 'OPEN_LENS_COLLECTION', 51: 'VIEW_LEADERBOARD', 52: 'OPEN_PROFILE', 82: 'OPEN_TOPIC_PAGE', 84: 'OPEN_PLACE_PAGE', 85: 'OPEN_APP_PAGE', 83: 'TRY_LENS', 53: 'ADD_TO_STORY', 54: 'OPEN_CHAT_VIEW', 55: 'OPEN_SNAP_VIEW', 56: 'OPEN_CAMERA', 57: 'PIVOT', 58: 'ENTER_MANAGEMENT_PAGE', 59: 'ENTER_STORY_CREATION_VIEW', 60: 'ENTER_SUBS_MANAGEMENT_VIEW', 61: 'ENTER_INTERESTS_MANAGEMENT_VIEW', 62: 'ENTER_HIDDEN_ITEMS_MANAGEMENT_VIEW', 73: 'ENTER_BOOSTS_MANAGEMENT_VIEW', 63: 'ENTER_STORY_VIEW_HISTORY_MANAGEMENT_VIEW', 64: 'CLEAR_RECENTLY_VIEWED', 65: 'SKIP_FORWARD', 66: 'SKIP_BACK', 67: 'SCRUBBER_NAVIGATION', 68: 'VIEW_SCRUBBER_BAR', 69: 'PAUSE_PLAYBACK', 70: 'UNPAUSE_PLAYBACK', 71: 'SNAP_SEND', 72: 'CHAT_SEND', 74: 'RATE_PP', 75: 'RATE_P', 76: 'RATE_N', 77: 'RATE_M', 78: 'RATE_MM', 87: 'VIEW_MORE_UNVIEWED', 88: 'VIEW_MORE_WATCHED', 89: 'VIEW_MORE_MUTED', 90: 'VIEW_LESS', 91: 'OPEN_SNAP_EDIT_PAGE', 92: 'GO_TO_TOP', 93: 'TRENDING_BADGE_MUSIC', 94: 'TRENDING_BADGE_LENS', 95: 'TRENDING_BADGE_HASHTAG', 96: 'TRENDING_BADGE_CHALLENGE', 98: 'OPEN_REPLIES', 99: 'DISMISS_REPLIES', 100: 'CREATE_REPLY', 101: 'SEND_REPLY', 125: 'SEND_REPLY_SUCCESS', 102: 'SOUND_TOGGLE_ON', 103: 'SOUND_TOGGLE_OFF', 104: 'ENTER_FULLSCREEN', 105: 'EXIT_FULLSCREEN', 106: 'VIEW_CONTENT_PIP', 107: 'DISMISS_CONTENT_PIP', 110: 'OPEN_CREATION_MENU', 111: 'TAP_CREATE', 112: 'TAP_UPLOAD', 115: 'OPEN_DSA_EXPLAINER', 116: 'ENABLE_PERSONALIZED_CONTENT', 117: 'TAP_CONTEXT_LABEL', 119: 'BLOCK_USER', 120: 'SCRUB', 122: 'UNREPOST_PUBLIC_CONTENT', 123: 'OPEN_ORGANIC_ATTACHMENT', 124: 'CHAT_OPEN', 126: 'OPEN_PUBLIC_STORY', 127: 'HIDE_NOT_INTERESTED', 128: 'FEED_TOGGLE', 129: 'OPEN_REPOSTERS_TRAY', 130: 'SUBTITLES_TURN_ON', 131: 'SUBTITLES_TURN_OFF', 135: 'AUTO_ADVANCE_TURN_OFF', 136: 'JOIN_THE_CHAT', 137: 'OPEN_SUGGESTED_SEARCH_FEED', 138: 'REFRESH_FEED', 139: 'IN_FEED_SURVEY_RESPONSE_SUBMITTED', 140: 'DIRECT_SHARE', 142: 'OPEN_MEDIA_PICKER', 146: 'TOGGLE_AUTO_PLAY_TILE_SOUND_ON', 147: 'TOGGLE_AUTO_PLAY_TILE_SOUND_OFF', 148: 'IN_FEED_SURVEY_RESPONSE_POSITIVE', 149: 'IN_FEED_SURVEY_RESPONSE_NEGATIVE'}, 'gesture_0': {0: 'SWIPE_DOWN', 1: 'SWIPE_UP', 2: 'SWIPE_LEFT', 3: 'SWIPE_RIGHT', 4: 'TAP_AND_HOLD', 5: 'TAP', 6: 'PINCH', 7: 'PAN', 8: 'DOUBLE_TAP', 9: 'FOREGROUNDED', 10: 'BACKGROUNDED', 11: 'VOL_KEY_UP', 12: 'VOL_KEY_DOWN', 13: 'SYS_BACK_BTN', 14: 'SYS_LOCK_DEVICE', 15: 'SYS_SCREENSHOT', 16: 'TAP_LOCATION_FILTER', 17: 'TAP_LOCATION_STICKER', 18: 'TAP_LOCATION_SEARCH', 19: 'TYPE_LOCATION_SEARCH', 20: 'TAP_SPOTLIGHT_PLACE_TAG', 21: 'KEYPRESS_SEND', 22: 'TAP_LEFT', 23: 'PULL', 24: 'RELEASE_TAP_AND_HOLD'}, 'source_2': {0: 'UP_NEXT', 1: 'NOTIFICATION', 2: 'IN_APP_NOTIFICATION', 3: 'BADGING', 4: 'RECOMMENDATION', 5: 'NAV_CAROUSEL', 6: 'BOOST_BASED_RECOMMENDATION', 7: 'DEEPLINK'}, 'section_0': {0: 'UNSPECIFIED', 1: 'DF_FRIENDS', 2: 'DF_SUBSCRIPTIONS', 3: 'DF_QUICK_ADD', 4: 'DF_FOR_YOU', 5: 'DF_CATEGORICAL', 32: 'DF_BLENDED', 6: 'INTEREST_ONBOARDING', 7: 'INTEREST_SELECTION', 8: 'DF_FOR_YOU_PIVOTS', 9: 'DF_FLOATING_PIVOTS', 10: 'SHOWS_KEEP_WATCHING', 11: 'SHOWS_MORE_SHOWS', 12: 'COMMUNITY_LENSES', 13: 'LENS_STORIES', 14: 'LENS_CHALLENGE_STORIES', 15: 'DFM_LAST_WATCHED', 16: 'DFM_SUBSCRIPTIONS', 17: 'DFM_INTERESTS', 18: 'DFM_HIDDEN_ITEMS', 27: 'DFM_BOOSTS', 19: 'PREMIUM_FEED', 20: 'PF_CONTINUE_WATCHING', 21: 'PF_HAPPENING_NOW', 22: 'PF_HERO_TILE', 23: 'PF_MORE_SHOWS', 24: 'PF_POPULAR', 25: 'PF_SUBSCRIPTIONS', 28: 'SF_SPOTLIGHT', 29: 'SF_TRENDING_TOPIC', 30: 'SF_TRENDING_LENS', 31: 'SF_TRENDING_MUSIC', 33: 'SF_TRENDING_THIRD_PARTY_APP', 34: 'SF_TRENDING_CHALLENGES', 35: 'SUPER_FEED', 36: 'PROFILE_HEADER', 37: 'PROFILE_STORIES', 38: 'HAPPENING_NOW', 39: 'MY_PROFILE_FAVORITES', 40: 'MADE_FOR_US', 41: 'CHAT', 42: 'FF_EVERYWHERE', 43: 'DF_SUGGESTIONS', 44: 'SHARING_DRAWER_SPOTLIGHT', 45: 'MIXED_FEED', 46: 'MIXED_CAROUSEL', 47: 'SF_SPOTLIGHT_MIXED_FEED', 48: 'CHAT_FEED', 49: 'MF_CITY_STORIES', 50: 'MF_HEATMAP_STORIES', 51: 'MF_POI_STORIES', 52: 'MF_PLACE_STORIES', 53: 'DF_FRIENDS_MY', 54: 'DF_FRIENDS_QUICK_ADD', 55: 'DEEPLINK', 56: 'MINI_PROFILE', 57: 'CHAT_HEADER', 58: 'STORY_VIEWERS_ICON', 59: 'NYC', 60: 'STORY_CONTEXT_MENU', 61: 'SEARCH_SF', 62: 'ADD_FRIENDS', 63: 'MY_SPOTLIGHT_SNAPS', 64: 'RECENT_UPDATES', 65: 'MY_STORY', 67: 'MY_STORY_SINGLE_SNAP', 66: 'STORY_PROFILE', 68: 'OPERA_STORY_RING_AVATAR', 69: 'NOTIFICATION', 70: 'IN_APP_NOTIFICATION', 71: 'BADGING', 72: 'SEARCH_SUBSCRIPTIONS', 73: 'PROFILE_SPOTLIGHT', 74: 'STORY_RING_AVATAR', 75: 'RELATED_ACCOUNT_STORY_RING_AVATAR', 76: 'PROFILE_INSIGHTS_SUMMARY', 77: 'PROFILE_INSIGHTS_SUMMARY_TOP_CONTENT', 78: 'PROFILE_INSIGHTS_SPOTLIGHT', 79: 'PROFILE_INSIGHTS_SAVED_STORY', 80: 'PROFILE_INSIGHTS_PUBLIC_STORY', 81: 'ACTIVITY_FEED_ALL_SPOTLIGHT_REPLY', 82: 'ACTIVITY_FEED_ALL_SPOTLIGHT_REPLY_IMAGE', 83: 'ACTIVITY_FEED_ALL_COMMENT_INTERACTIONS', 84: 'ACTIVITY_FEED_ALL_COMMENT_INTERACTIONS_IMAGE', 85: 'ACTIVITY_FEED_ALL_MODERATION_PLAYBACK', 86: 'ACTIVITY_FEED_ALL_TIME_BASED_SUCCESS', 87: 'ACTIVITY_FEED_ALL_CREATOR_MILESTONE', 88: 'ACTIVITY_FEED_ALL_SPOTLIGHT_STATUS_IMAGE', 89: 'ACTIVITY_FEED_ALL_PAY_TO_PROMOTE', 90: 'ACTIVITY_FEED_COMMENTS_SPOTLIGHT_REPLY_IMAGE', 91: 'ACTIVITY_FEED_COMMENTS_SPOTLIGHT_REPLY', 92: 'ACTIVITY_FEED_COMMENTS_COMMENT_INTERACTIONS', 93: 'ACTIVITY_FEED_COMMENTS_COMMENT_INTERACTIONS_IMAGE', 94: 'ACTIVITY_FEED_ACHIEVEMENTS_CREATOR_MILESTONE', 95: 'ACTIVITY_FEED_ACHIEVEMENTS_TIME_BASED_SUCCESS', 96: 'ACTIVITY_FEED_ACHIEVEMENTS_PAY_TO_PROMOTE', 97: 'PROFILE_REPOSTS_PUBLIC_PROFILE', 98: 'PROFILE_REPOSTS_PROFILE_MANAGEMENT', 99: 'ACTIVITY_FEED_FIRST_N_NOTIFICATION', 100: 'SEARCH_SPOTLIGHT', 101: 'SEARCH_OFFICIAL_STORIES', 102: 'SEARCH_TOP_RESULTS', 103: 'SEARCH_RECENT_SEARCHES', 104: 'SEARCH_STARS_PRETYPE', 105: 'SEARCH_EDITIONS_AND_EPISODES', 106: 'SEARCH_PLACES', 107: 'SEARCH_BEST_FRIENDS', 108: 'SEARCH_FRIENDS_AND_GROUPS', 109: 'CONTENT_COMMENTS_SNAP_REPLIES', 110: 'CONTENT_SNAP_REPLY_ORIGINAL_STORY', 111: 'CAMERA_VERTICAL_TOOLBAR', 112: 'CREATORS_PUBLIC_PROFILE_MANAGEMENT', 115: 'GALLERY_PLUS_ACTION', 116: 'CAMERA_ROLL_PLUS_ACTION', 117: 'PROFILE_TOPIC_PAGE', 119: 'FRIEND_FEED_SNAP_VIEW', 120: 'MULTI_SELECT_CREATE_VIDEO', 122: 'SHARE_YOURS_STICKER', 123: 'CHAT_HEADER_BLEND', 124: 'PROFILE_SAVED_PROFILE_MANAGEMENT'}, 'exit_event_0': {0: 'UNSPECIFIED', 1: 'SCROLLED_OUT', 2: 'CURRENT_STORY_ACTION', 3: 'OTHER_STORY_ACTION', 4: 'PAGE_EXIT', 5: 'APP_BACKGROUNDED', 6: 'PULL_TO_REFRESH'}, 'view_session_type_0': {0: 'ITEM', 1: 'SUBITEM', 2: 'LONGFORM', 3: 'MIDROLL_AD', 4: 'POSTROLL_AD'}, 'entry_event_0': {0: 'SWIPE_DOWN', 1: 'SWIPE_UP', 18: 'SWIPE_UP_FROM_CAMERA', 2: 'SWIPE_LEFT', 3: 'SWIPE_RIGHT', 4: 'AUTO_ADVANCE', 5: 'BACK_BUTTON', 6: 'LONG_PRESS', 7: 'TAP', 8: 'TAP_LEFT', 19: 'TAP_DISCOVER_TAB', 9: 'PINCH', 10: 'SHOW_ACTION_MENU_BUTTON', 11: 'ENTER_FOREGROUND', 12: 'TAP_INTERSTITIAL', 13: 'INTERSTITIAL_AA', 14: 'WEB_REPLAY', 15: 'CAROUSEL_NAV', 16: 'DOUBLE_TAP', 17: 'ACTION_MENU', 20: 'TAP_NOTIFICATION', 21: 'OPEN_VIA_CONTENT_PIP', 22: 'TOGGLE', 23: 'CHAT_INPUT_BAR', 24: 'COMPLETE_REPORT'}, 'entry_intent_0': {0: 'OPEN', 1: 'OPEN_BY_BROWSING', 2: 'OPEN_VIA_IN_APP_NOTIF', 3: 'OPEN_VIA_SYSTEM_NOTIF', 4: 'OPEN_VIA_INTERSTITIAL', 18: 'OPEN_VIA_FRIEND_STORY_MENTION', 5: 'NEXT_GROUP_UNINTENDED', 6: 'NEXT_GROUP', 7: 'NEXT_ITEM', 8: 'PREV_GROUP_UNINTENDED', 9: 'PREV_GROUP', 10: 'PREV_ITEM', 11: 'AUTO_ADVANCE', 12: 'BACK_FROM_ATTACHMENT', 13: 'BACK_FROM_PROFILE', 14: 'BACK_FROM_SEND_TO', 15: 'BACK_FROM_CONTEXT_CARDS', 16: 'GENERIC_DISMISSAL', 17: 'FOREGROUND_APP', 19: 'OPEN_VIA_CONTENT_PIP', 20: 'CHANGE_FEED'}, 'exit_event_1': {0: 'SWIPE_DOWN', 1: 'SWIPE_BEGINNING', 2: 'SWIPE_END', 3: 'SWIPE_LEFT', 4: 'SWIPE_RIGHT', 5: 'SWIPE_UP', 6: 'ENTER_BACKGROUND', 7: 'AUTO_ADVANCE', 8: 'BACK_PRESSED', 9: 'ERROR', 10: 'LONG_PRESS_END', 11: 'LONG_PRESS_AND_TAP', 12: 'TAP', 13: 'TAP_LEFT', 14: 'LOADING_SCREEN', 15: 'TAP_THUMBNAIL', 16: 'TAP_CARET', 17: 'TAP_X', 18: 'TAP_DOWN_ARROW', 19: 'NOTIFICATION_IN_APP', 20: 'NOTIFICATION_EXTERNAL', 21: 'TAP_CAMERA_BUTTON', 22: 'TAP_INTERACTIVE', 23: 'TAP_HOME', 24: 'TAP_NEXT', 25: 'OPEN_BROWSER', 26: 'MEMORY_CRASH', 27: 'CAROUSEL_NAV', 28: 'SWIPE', 29: 'EDGE_SWIPE_LEFT', 30: 'EDGE_SWIPE_RIGHT', 31: 'TAP_SEARCH', 32: 'TAP_PROFILE', 33: 'TAP_USER_PROFILE', 34: 'TAP_BRAND_PROFILE', 35: 'TAP_TRENDING', 36: 'TAP_SHARE', 37: 'CLICK_USE_SOUND', 38: 'EXIT_CAROUSEL', 39: 'ENTER_MEMORIES', 40: 'SNAP_BACK_QUICK_TAP_TO_DISMISS', 41: 'TAP_INTERSTITIAL'}, 'exit_intent_0': {0: 'DISMISS', 13: 'DISMISS_BY_NAV_PREV', 14: 'DISMISS_BY_NAV_NEXT', 1: 'NEXT_GROUP', 2: 'NEXT_ITEM', 3: 'PREV_GROUP', 4: 'PREV_ITEM', 5: 'AUTO_ADVANCE', 6: 'OPEN_ATTACHMENT', 7: 'OPEN_PROFILE', 8: 'OPEN_SEND_TO', 9: 'SHOW_CONTEXT_CARDS', 15: 'GENERIC_STACKING', 10: 'RESPOND_TO_IN_APP_NOTIF', 11: 'RESPOND_TO_SYSTEM_NOTIF', 12: 'BACKGROUND_APP', 16: 'USE_SOUND', 17: 'CHANGE_FEED'}, 'exit_method_0': {0: 'SWIPE_LEFT', 1: 'SWIPE_RIGHT', 2: 'EXIT_CAROUSEL', 3: 'CAPTURE_SNAP'}, 'message_receipt_type_0': {0: 'NOTIFICATION', 1: 'CONVERSATION_FETCH_DELTA', 2: 'ACTIVE_CONNECTION'}, 'receive_message_status_0': {0: 'SUCCESS', 1: 'FAILURE', 2: 'NO_CONNECTION'}, 'failed_step_0': {0: 'RECEIVE_NOTIFICATION', 1: 'PROCESS_NOTIFICATION', 2: 'ADD_NOTIFICATION', 3: 'LOCAL_CONVERSATION_FETCH', 4: 'SNAPCHATTER_FETCH', 5: 'GAP_DETECTION', 6: 'REMOTE_CONVERSATION_FETCH', 7: 'ARCHIVE_DELTA_FETCH', 8: 'UNARCHIVE_DELTA_FETCH', 9: 'UPDATE_CONVERSATION', 10: 'EXTENSION_BACKGROUNDED'}, 'encryption_0': {0: 'NONE', 1: 'EEL', 5: 'KRAKEN', 2: 'FIDELIUS', 3: 'CLEAR_TEXT_KEY', 4: 'UNEXPECTED'}, 'decrypt_result_0': {0: 'SUCCESS', 1: 'FAILURE', 2: 'RE_ENCRYPT'}, 'notification_avatar_type_0': {0: 'UNKNOWN', 1: 'NONE', 2: 'THUMBNAIL', 3: 'BITMOJI', 4: 'SILHOUETTE', 5: 'DEFAULT_ICON'}, 'load_message_attempt_type_0': {0: 'USER_INITIATED', 1: 'PREFETCH', 2: 'AUTO_LOAD', 3: 'PREFETCH_NOTIFICATION'}, 'load_message_status_0': {0: 'SUCCESS', 1: 'FATAL', 2: 'FAILURE', 3: 'NO_CONNECTION'}, 'failed_step_1': {0: 'METADATA_FETCH', 1: 'DOWNLOAD_LENS_ASSETS', 2: 'DOWNLOAD_MEDIA', 3: 'STORE_MEDIA', 4: 'GENERATE_THUMBNAIL', 5: 'FETCH_MEDIA', 6: 'FETCH_ARCHIVED_MEDIA', 7: 'UNZIP', 8: 'STORE_ARCHIVED_MEDIA'}, 'open_state_0': {0: 'LOGGED_OUT', 1: 'NOTIFY', 2: 'NORMAL', 3: 'SHORTCUT'}}
EVENT_ENUM_REFS = {473: {'media_type': 'media_type_0', 'source': 'source_0', 'message_type': 'message_type_0'}, 475: {'friendship_status': 'friendship_status_0', 'lens_source': 'lens_source_0', 'lens_type': 'lens_type_0', 'media_type': 'media_type_0', 'source': 'source_0', 'message_type': 'message_type_0'}, 478: {'message_type': 'message_type_0', 'media_type': 'media_type_0', 'source': 'source_0', 'friendship_status': 'friendship_status_0'}, 733: {'source': 'source_0', 'media_type': 'media_type_0'}, 734: {'lens_source': 'lens_source_0', 'lens_type': 'lens_type_0', 'media_type': 'media_type_0', 'source': 'source_1', 'camera_mode': 'camera_mode_0'}, 736: {'media_type': 'media_type_0'}, 737: {'lens_source': 'lens_source_0', 'send_source': 'page_type_0', 'friendship_status': 'friendship_status_0', 'correspondent_type': 'correspondent_type_0', 'lens_type': 'lens_type_0', 'camera_mode': 'camera_mode_0', 'media_type': 'media_type_0', 'source': 'source_1'}, 739: {'source': 'source_0', 'media_type': 'media_type_0', 'friendship_status': 'friendship_status_0'}, 918: {'lens_source': 'lens_source_0', 'lens_type': 'lens_type_0', 'media_type': 'media_type_0', 'source': 'source_1'}, 1033: {'lens_source': 'lens_source_0', 'send_source': 'send_source_1', 'camera_mode': 'camera_mode_0', 'media_type': 'media_type_0', 'source': 'source_1'}, 1083: {'media_type': 'media_type_0', 'source': 'source_1', 'camera_mode': 'camera_mode_0'}, 1084: {'camera_mode': 'camera_mode_0', 'media_type': 'media_type_0', 'source': 'source_1'}, 1113: {'media_type': 'media_type_0', 'source': 'source_1'}, 2313: {'item_type': 'item_type_0', 'action': 'action_0', 'gesture': 'gesture_0', 'source': 'source_2', 'page_type': 'page_type_0', 'section': 'section_0'}, 2317: {'exit_event': 'exit_event_0', 'gesture': 'gesture_0', 'item_type': 'item_type_0', 'source': 'source_2', 'media_type': 'media_type_0', 'page_type': 'page_type_0', 'section': 'section_0'}, 2320: {'item_type': 'item_type_0', 'view_session_type': 'view_session_type_0', 'entry_event': 'entry_event_0', 'entry_intent': 'entry_intent_0', 'exit_event': 'exit_event_1', 'exit_intent': 'exit_intent_0', 'media_type': 'media_type_0', 'source': 'source_2', 'page_type': 'page_type_0', 'section': 'section_0'}, 2321: {'item_type': 'item_type_0', 'view_session_type': 'view_session_type_0', 'entry_event': 'entry_event_0', 'entry_intent': 'entry_intent_0', 'exit_event': 'exit_event_1', 'exit_intent': 'exit_intent_0', 'media_type': 'media_type_0', 'source': 'source_2', 'page_type': 'page_type_0', 'section': 'section_0'}, 2353: {'source': 'source_1', 'media_type': 'media_type_0', 'lens_source': 'lens_source_0', 'camera_mode': 'camera_mode_0', 'lens_type': 'lens_type_0'}, 2378: {'entry_event': 'entry_event_0', 'entry_intent': 'entry_intent_0', 'exit_intent': 'exit_intent_0', 'exit_event': 'exit_event_1', 'source': 'source_0'}, 3665: {'lens_source': 'lens_source_0', 'lens_type': 'lens_type_0', 'source': 'source_1', 'exit_method': 'exit_method_0', 'media_type': 'media_type_0'}, 3935: {'source': 'source_1', 'lens_source': 'lens_source_0'}, 1775: {'message_receipt_type': 'message_receipt_type_0', 'receive_message_status': 'receive_message_status_0', 'failed_step': 'failed_step_0', 'encryption': 'encryption_0', 'decrypt_result': 'decrypt_result_0'}, 1485: {'notification_avatar_type': 'notification_avatar_type_0'}, 1292: {'load_message_attempt_type': 'load_message_attempt_type_0', 'load_message_status': 'load_message_status_0', 'failed_step': 'failed_step_1'}, 115: {'open_state': 'open_state_0', 'source': 'source_0'}}


if __name__ == '__main__':
    root = sys.argv[1] if len(sys.argv) > 1 else sys.exit('usage: python -m snapinsight.parsers.ext.<module> <com.snapchat.android folder>')
    outdir = sys.argv[2] if len(sys.argv) > 2 else None
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    res = run_all(root)
    for name, rows in res.items():
        print('=== %s: %d rows' % (name, len(rows)))
        for r in rows[:2]:
            print('   ', json.dumps(r, ensure_ascii=False, default=str)[:600])
    if outdir:
        os.makedirs(outdir, exist_ok=True)
        for name, rows in res.items():
            with open(os.path.join(outdir, name + '.json'), 'w', encoding='utf-8') as fh:
                json.dump(rows, fh, ensure_ascii=False, default=str, indent=0)
        print('written to', outdir)

