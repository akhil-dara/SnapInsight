#!/usr/bin/env python3
"""
media_cache_extract.py  -  Snapchat Android (14.36.1.0 / vc 334322) cached-media extractor.

Covers:
  * databases/native_content_manager/cache_controller.db
      CACHE_FILE_METADATA, CACHE_FILE_CLAIM, CACHE_FILE_SAMPLED_TOMBSTONE,
      CACHE_KEY_VIRTUALIZATION, TASK_RUN_LOGS, PLAYBACK_RESOLUTION_STATS
  * files/native_content_manager/com.snap.file_manager_{3_SCContent_<uid>,4_SCContent_}/<cachekey>[suffix]
  * files/native_content_manager/com.snap.file_manager_4_upload_/*, ..._4_config_/cached_network_mapping.bin
  * databases/journal.db  (journal / journal_entry  ->  files/file_manager/<feature>/<key>.<n>)
  * databases/media_packages (media_package JSON)
  * databases/upload (UploadState / UploadLocation / UploadLocationCacheConfig)
  * files/streaming (ExoPlayer SimpleCache: cached_content_index.exi + <id>.<pos>.<ts>.v3.exo)
  * files/bloops (fullscreen_images_cache, photos) + databases/feature FriendBloopsDataStorage
  * build_media_table(): one row per on-disk media file with attribution chain
      file -> cache key -> claim(s) -> MediaContextType -> external key -> linked entity
      (arroyo chat message / main.db story Snap / media_package / ...)

Every returned dict carries `_source` ('relpath:table:rowid' or 'relpath[:offset]').
SQLite databases are ALWAYS opened from a temporary copy (db + -wal + -shm + -journal).
Only stdlib is required.

Enum provenance (see media_cache.md):
  MediaContextType   : com/snapchat/client/mdp_common/MediaContextType.java (djinni; DB int == ordinal, verified)
  ContentAttribution : native protobuf enum recovered from lib/arm64-v8a/libclient.so (name blob @0x44f02c)
  DeletionReason     : native protobuf enum from libclient.so (name blob @0x43e597)  - NOT the djinni
                       com/snapchat/client/network_manager/DeletionReason.java ordering
  Lifecycle state    : native enum CACHED_STATE/CONSUMED_STATE/EVICTED_STATE (libclient.so @0x43e474)
  Upload asset type  : native enum (libclient.so @0x44e96c); MediaType: com/snapchat/client/mdp_common/MediaType.java
"""
import base64
import collections
import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
import sys
import tempfile

# ----------------------------------------------------------------------------------------------
# Enumerations
# ----------------------------------------------------------------------------------------------
MEDIA_CONTEXT_TYPE = [
    'BITMOJIIMAGES', 'LENSIMAGES', 'STICKERS', 'CHAT', 'FRIENDSTORYSNAP', 'TEMPUNASSIGNED',
    'FRIENDSTORYTHUMBNAIL', 'RECOMMENDEDSTORYTHUMBNAIL', 'COGNACIMAGES', 'COMMERCEIMAGES', 'ADS',
    'COMPOSERIMAGES', 'LENS', 'ONDEMAND', 'ONBOARDING', 'BLOOPS', 'RECOMMENDEDUSERSTORYSNAP',
    'LOCALIZATIONSTRINGS', 'MUSIC', 'MEMORIESSNAP', 'PUBLISHERSTORYSNAP', 'GIPHYSTICKERS',
    'UGCLENSASSETS', 'FRIENDSTORYFIRSTFRAME', 'RECOMMENDEDUSERSTORYFIRSTFRAME', 'GEOFILTER',
    'MEMORIESTHUMBNAIL', 'LENSBITMOJI', 'PUBLISHERSTORYFIRSTFRAME', 'MAPS', 'SNAPSHOTS',
    'SYSTEMTESTIMAGES', 'SYSTEMTESTVIDEOS', 'ARBUSINESS', 'PREVIEWSNAP', 'SPECTACLES', 'CHEERIOS',
    'EXPORTEDMEDIASHARE', 'INCLUSIONPANELSURVEY', 'COMMUNITIES', 'SPOTLIGHTSNAP', 'TOSHTML',
    'VALDIMODULESARCHIVE', 'NOTIFICATIONS', 'TINSEL', 'AISNAPSINMEMORIES', 'GENAILENSGENERATION']

CONTENT_ATTRIBUTION = {
    0: 'UNSET', 1: 'LEGACY_CHAT_SNAP_ONE_ON_ONE', 2: 'LEGACY_CHAT_SNAP_GROUP',
    3: 'LEGACY_CHAT_MEDIA_ONE_ON_ONE', 4: 'LEGACY_CHAT_MEDIA_GROUP', 5: 'ARROYO_CHAT_SNAP_ONE_ON_ONE',
    6: 'ARROYO_CHAT_SNAP_GROUP', 7: 'ARROYO_CHAT_MEDIA_ONE_ON_ONE', 8: 'ARROYO_CHAT_MEDIA_GROUP',
    9: 'LENS_CONTENT', 10: 'LENS_ICON', 11: 'LENS_REMOTE_ASSET', 12: 'LENS_FILTER_OVERLAY',
    13: 'LENS_EXPLORER_RESOURCES', 14: 'ON_DEMAND_ASSETS_SPECTACLES', 15: 'LENS_DYNAMIC_REMOTE_ASSET',
    16: 'BITMOJI_3D_SELFIE', 17: 'BITMOJI_3D_BIG_SELFIE', 18: 'BITMOJI_3D_POSE',
    19: 'NON_USER_BITMOJI_3D_SELFIE', 20: 'NON_USER_BITMOJI_3D_BIG_SELFIE', 21: 'BITMOJI_SCENE_DATA',
    22: 'BITMOJI_GLB_AVATAR_ASSET', 23: 'BITMOJI_GLB_STICKER_ASSET', 24: 'CHAT_WALLPAPER_MEDIA',
    25: 'GENERATIVE_BACKGROUND', 26: 'GENERATIVE_CHAT_WALLPAPER', 27: 'BITMOJI_UA_SELFIE',
    28: 'BITMOJI_UA_BIG_SELFIE', 29: 'BITMOJI_UA_POSE', 30: 'BITMOJI_UA_STICKER',
    31: 'BITMOJI_UA_PRESENCE_POSE', 32: 'BITMOJI_UA_OTHER_CONTENT', 33: 'ON_DEVICE_ML_MODEL_ASSET',
    34: 'BITMOJI_UA_REACTIONS', 35: 'CHAT_SNAP', 36: 'CHAT_MEDIA', 37: 'CHAT_AUDIO_NOTE',
    38: 'CHAT_CAMEO', 39: 'CHAT_MEMORIES_STORY', 40: 'CHAT_SHARE', 41: 'CHAT_SNAP_THUMBNAIL',
    42: 'CHAT_MEDIA_THUMBNAIL', 43: 'CHAT_VIDEO_OVERLAY', 44: 'CHAT_WALLPAPER', 45: 'CHAT_TEAM_SNAPCHAT_SNAP'}

DELETION_REASON = {0: 'NONE', 1: 'FEATURE', 2: 'INCONSISTENT_STATE', 3: 'EXPIRED', 4: 'LRU', 5: 'USER',
                   6: 'STALE_STATE', 7: 'REVERT', 8: 'RE_RESOLVE', 9: 'RESUMABLE_DOWNLOAD'}
LIFECYCLE_STATE = {0: 'UNSET', 1: 'CACHED_STATE', 2: 'CONSUMED_STATE', 3: 'EVICTED_STATE'}
UPLOAD_ASSET_TYPE = {
    0: 'UNSET', 1: 'BLOOPS_STICKER', 2: 'MUSIC', 3: 'RAW_MEDIA', 4: 'CANVAS_STICKER', 5: 'BASE_MEDIA',
    6: 'OVERLAY', 7: 'EDITS', 8: 'FIRST_FRAME', 9: 'THUMBNAIL', 10: 'CAMEO', 11: 'WEB_THUMBNAIL',
    12: 'WEB_MEDIA', 13: 'LENS_ASSET', 14: 'VOICEOVER', 15: 'AVATAR_IMAGE', 16: 'SPECTACLES_SIXDOF',
    17: 'PLAIN_MEDIA', 18: 'LENS_MEDIA', 19: 'LOCAL_BURN_IN_ASSET', 20: 'CAMERA_ROLL_INDEX',
    21: 'MUSIC_AUDIO_CACHE', 22: 'EDITS_REFERENCE_ONLY_MEDIA'}
MEDIA_TYPE = ['UNASSIGNED', 'OVERLAY', 'IMAGE', 'VIDEO', 'ASSETBUNDLE', 'AUDIO', 'ANIMATEDIMAGE', 'FONT',
              'WEBVIEWCONTENT', 'SUBTITLES', 'DATABLOB']
# CACHE_FILE_METADATA.TYPE  (DATA-ONLY: inferred from CHILDREN layout and files on disk)
CACHE_FILE_TYPE = {1: 'SINGLE_FILE', 2: 'CHUNKED_BYTE_RANGES', 3: 'ZIP_EXTRACTED'}


def _enum(table, v):
    if v is None:
        return None
    if isinstance(table, list):
        return table[v] if 0 <= v < len(table) else 'UNKNOWN_%d' % v
    return table.get(v, 'UNKNOWN_%d' % v)


# ----------------------------------------------------------------------------------------------
# Minimal schema-less protobuf decoder (logic from scratch/pb.py)
# ----------------------------------------------------------------------------------------------
def _varint(b, i):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7f) << s
        s += 7
        if c < 0x80:
            return r, i
        if s > 63:
            raise ValueError('varint too long')


def pb_decode(b, depth=0, maxdepth=10):
    """-> list of (field, 'v'|'32'|'64'|'b'|'m', value[, raw]) or None if not a protobuf."""
    if b is None:
        return None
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


def pb_get(msg, path):
    """All values at a field path; length-delimited values are returned as raw bytes."""
    res = []
    if not msg:
        return res

    def rec(m, p):
        for e in m:
            if e[0] != p[0]:
                continue
            if len(p) == 1:
                res.append(e[3] if e[1] == 'm' else e[2])
            elif e[1] == 'm':
                rec(e[2], p[1:])
    rec(msg, tuple(path))
    return res


def pb_first(msg, path, default=None):
    v = pb_get(msg, path)
    return v[0] if v else default


def pb_msgs(msg, path):
    """Sub-messages (decoded) at path."""
    res = []
    if not msg:
        return res

    def rec(m, p):
        for e in m:
            if e[0] != p[0]:
                continue
            if len(p) == 1:
                if e[1] == 'm':
                    res.append(e[2])
                elif e[1] == 'b':
                    res.append([])
            elif e[1] == 'm':
                rec(e[2], p[1:])
    rec(msg, tuple(path))
    return res


def _s(v):
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray)):
        try:
            return bytes(v).decode('utf-8')
        except UnicodeDecodeError:
            return bytes(v).hex()
    return v


# ----------------------------------------------------------------------------------------------
# Safe DB access (temp copy)
# ----------------------------------------------------------------------------------------------
class TempDB:
    """Copy <db> (+ -wal/-shm/-journal) to a temp dir and open the copy. Source is never opened."""

    def __init__(self, root, relpath):
        self.relpath = relpath.replace('\\', '/')
        self.src = os.path.join(root, *self.relpath.split('/'))
        self.tmp = None
        self.conn = None

    def __enter__(self):
        if not os.path.isfile(self.src):
            return None
        self.tmp = tempfile.mkdtemp(prefix='snapmc_')
        dst = os.path.join(self.tmp, os.path.basename(self.src))
        for sfx in ('', '-wal', '-shm', '-journal'):
            if os.path.isfile(self.src + sfx):
                shutil.copy2(self.src + sfx, dst + sfx)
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


def _has_table(conn, name):
    return conn.execute("select 1 from sqlite_master where type='table' and name=?", (name,)).fetchone() is not None


# ----------------------------------------------------------------------------------------------
# File type detection
# ----------------------------------------------------------------------------------------------
def detect_type(h, size=None):
    if size == 0 or not h:
        return 'empty'
    if h[:3] == b'\xff\xd8\xff':
        return 'jpeg'
    if h[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    if h[:4] == b'RIFF' and h[8:12] == b'WEBP':
        return 'webp'
    if h[:4] == b'RIFF' and h[8:12] == b'WAVE':
        return 'wav'
    if h[4:8] == b'ftyp':
        brand = h[8:12]
        if brand in (b'heic', b'heix', b'mif1', b'msf1', b'hevc'):
            return 'heif'
        if brand[:3] == b'M4A':
            return 'm4a'
        return 'mp4'
    if h[4:8] in (b'moov', b'mdat', b'free', b'wide', b'skip', b'moof', b'styp', b'sidx'):
        return 'mp4-fragment'
    if h[:4] == b'glTF':
        return 'glb(glTF-binary)'
    if h[:4] == b'LZC\x00':
        return 'snap-lzc-archive'
    if h[:4] == b'PK\x03\x04':
        return 'zip'
    if h[:2] == b'\x1f\x8b':
        return 'gzip'
    if h[:4] == b'\x28\xb5\x2f\xfd':
        return 'zstd'
    if h[:3] == b'ID3' or h[:2] in (b'\xff\xfb', b'\xff\xf3', b'\xff\xf2'):
        return 'mp3'
    if h[:4] == b'OggS':
        return 'ogg'
    if h[:6] in (b'GIF87a', b'GIF89a'):
        return 'gif'
    if h[:4] in (b'\x00\x01\x00\x00', b'OTTO', b'true', b'ttcf'):
        return 'font'
    if h[:4] in (b'wOFF', b'wOF2'):
        return 'font-woff'
    if h[:15] == b'SQLite format 3':
        return 'sqlite'
    if h[:5] == b'%PDF-':
        return 'pdf'
    if h[:4] == b'\x1aE\xdf\xa3':
        return 'webm/mkv'
    if len(h) >= 20 and h[:4] == b'\x02\x00\x00\x00' and h[16:19] == b'\xff\xd8\xff':
        return 'bloops-bin(jpeg@16)'
    if not any(h[:4096]):
        return 'zero-filled'
    st = h.lstrip()[:1]
    if st in (b'{', b'['):
        return 'json'
    if h[:5] == b'<?xml' or h[:4] == b'<svg':
        return 'xml/svg'
    if h[:1] == b'\x0a' and pb_decode(h[:min(len(h), 2048)]) is not None:
        return 'protobuf'
    try:
        t = h[:512].decode('utf-8')
        if all(ch.isprintable() or ch in '\r\n\t' for ch in t):
            return 'text'
    except UnicodeDecodeError:
        pass
    if pb_decode(h[:min(len(h), 1024)]) is not None and h[:1] in (b'\x0a', b'\x12', b'\x1a', b'\x22'):
        return 'protobuf'
    return 'unknown'


def read_head(path, n=4096):
    try:
        with open(path, 'rb') as f:
            return f.read(n)
    except OSError:
        return b''


# ----------------------------------------------------------------------------------------------
# Embedded metadata (EXIF / MP4)  - presence-oriented
# ----------------------------------------------------------------------------------------------
def _tiff_ifd(t, off, le):
    E = '<' if le else '>'
    res = {}
    try:
        n = struct.unpack_from(E + 'H', t, off)[0]
        for k in range(n):
            tag, typ, cnt, val = struct.unpack_from(E + 'HHI4s', t, off + 2 + 12 * k)
            res[tag] = (typ, cnt, val)
    except struct.error:
        pass
    return res


def _tiff_ascii(t, ent, le):
    typ, cnt, val = ent
    if typ != 2:
        return None
    if cnt <= 4:
        raw = val[:cnt]
    else:
        o = struct.unpack('<I' if le else '>I', val)[0]
        raw = t[o:o + cnt]
    return raw.rstrip(b'\x00').decode('latin1', 'replace')


def jpeg_metadata(data):
    out = {'exif': False, 'exif_datetime': None, 'exif_datetime_original': None, 'gps': False,
           'make_model': None, 'xmp': False}
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        mk = data[i + 1]
        if mk in (0xD8, 0x01) or 0xD0 <= mk <= 0xD7:
            i += 2
            continue
        if mk in (0xDA, 0xD9):
            break
        ln = struct.unpack('>H', data[i + 2:i + 4])[0]
        seg = data[i + 4:i + 2 + ln]
        if mk == 0xE1 and seg[:6] == b'Exif\x00\x00':
            out['exif'] = True
            t = seg[6:]
            le = t[:2] == b'II'
            E = '<' if le else '>'
            try:
                ifd0 = _tiff_ifd(t, struct.unpack_from(E + 'I', t, 4)[0], le)
                if 0x132 in ifd0:
                    out['exif_datetime'] = _tiff_ascii(t, ifd0[0x132], le)
                mm = [_tiff_ascii(t, ifd0[k], le) for k in (0x10F, 0x110) if k in ifd0]
                out['make_model'] = ' '.join(x for x in mm if x) or None
                if 0x8769 in ifd0:
                    ex = _tiff_ifd(t, struct.unpack(E + 'I', ifd0[0x8769][2])[0], le)
                    if 0x9003 in ex:
                        out['exif_datetime_original'] = _tiff_ascii(t, ex[0x9003], le)
                if 0x8825 in ifd0:
                    g = _tiff_ifd(t, struct.unpack(E + 'I', ifd0[0x8825][2])[0], le)
                    out['gps'] = bool(2 in g and 4 in g)
            except struct.error:
                pass
        elif mk == 0xE1 and seg.startswith(b'http://ns.adobe.com/xap/1.0/'):
            out['xmp'] = True
        i += 2 + ln
    return out


def mp4_metadata(path):
    """mvhd creation/modification time and presence of location atoms (©xyz / loci / ISO6709 key)."""
    out = {'mvhd_creation_utc_s': None, 'mvhd_modification_utc_s': None, 'location_atom': False,
           'mvhd_found': False}
    EPOCH_1904 = 2082844800
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            pos = 0
            while pos + 8 <= size:
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                bsz, typ = struct.unpack('>I4s', hdr[:8])
                hl = 8
                if bsz == 1:
                    bsz = struct.unpack('>Q', hdr[8:16])[0]
                    hl = 16
                elif bsz == 0:
                    bsz = size - pos
                if bsz < 8:
                    break
                if typ == b'moov' and bsz < 64 * 1024 * 1024:
                    f.seek(pos + hl)
                    moov = f.read(bsz - hl)
                    k = moov.find(b'mvhd')
                    if k >= 4:
                        out['mvhd_found'] = True
                        ver = moov[k + 4]
                        if ver == 1:
                            c, m = struct.unpack('>QQ', moov[k + 8:k + 24])
                        else:
                            c, m = struct.unpack('>II', moov[k + 8:k + 16])
                        out['mvhd_creation_utc_s'] = (c - EPOCH_1904) if c else 0
                        out['mvhd_modification_utc_s'] = (m - EPOCH_1904) if m else 0
                    out['location_atom'] = (b'\xa9xyz' in moov or b'loci' in moov or
                                            b'com.apple.quicktime.location.ISO6709' in moov)
                    break
                pos += bsz
    except OSError:
        pass
    return out


def embedded_metadata(path, dtype):
    if dtype == 'jpeg':
        with open(path, 'rb') as f:
            return jpeg_metadata(f.read(512 * 1024))
    if dtype == 'bloops-bin(jpeg@16)':
        with open(path, 'rb') as f:
            return jpeg_metadata(f.read(512 * 1024)[16:])
    if dtype in ('mp4', 'm4a'):
        return mp4_metadata(path)
    if dtype == 'png':
        return png_metadata(read_head(path, 4 * 1024 * 1024))
    if dtype == 'webp':
        return webp_metadata(read_head(path, 4 * 1024 * 1024))
    return {}


def png_metadata(b):
    """Walk PNG chunks; EXIF lives in 'eXIf', text in tEXt/iTXt/zTXt."""
    out = {'exif': False, 'text_chunks': []}
    o = 8
    while o + 8 <= len(b):
        ln, typ = struct.unpack('>I4s', b[o:o + 8])
        if typ == b'eXIf':
            out['exif'] = True
        elif typ in (b'tEXt', b'iTXt', b'zTXt'):
            kw = b[o + 8:o + 8 + min(ln, 79)].split(b'\x00')[0]
            out['text_chunks'].append(kw.decode('latin1'))
        elif typ == b'IEND':
            break
        o += 12 + ln
    return out


def webp_metadata(b):
    """Walk RIFF/WEBP chunks; EXIF / XMP chunks are 'EXIF' / 'XMP '."""
    out = {'exif': False, 'xmp': False}
    o = 12
    while o + 8 <= len(b):
        typ, ln = struct.unpack('<4sI', b[o:o + 8])
        if typ == b'EXIF':
            out['exif'] = True
        elif typ == b'XMP ':
            out['xmp'] = True
        o += 8 + ln + (ln & 1)
    return out


# ----------------------------------------------------------------------------------------------
# Manifest
# ----------------------------------------------------------------------------------------------
DEFAULT_MANIFEST = None  # optional CSV (relpath,sha256,...); hashes are also in the case's evidence_files table


def load_manifest(path=None):
    path = path or DEFAULT_MANIFEST
    m = {}
    if path and os.path.isfile(path):
        with open(path, encoding='utf-8', newline='') as f:
            for r in csv.DictReader(f):
                m[r['relpath'].replace('\\', '/')] = r
    return m


def _walk_files(root, rel_dir):
    base = os.path.join(root, *rel_dir.split('/'))
    for dp, dn, fn in os.walk(base):
        for f in fn:
            full = os.path.join(dp, f)
            yield os.path.relpath(full, root).replace('\\', '/'), full


# ----------------------------------------------------------------------------------------------
# External key grammar  "<feature>.<variant>-<identifier>"
# ----------------------------------------------------------------------------------------------
UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.I)
HEX32_RE = re.compile(r'^[0-9a-f]{32}$', re.I)


def parse_external_key(ek):
    """Returns dict(feature, variant, ident). Grammar observed: '<feature>.<variant>-<ident>' where
    variant is usually == feature (e.g. 'chat_snap.chat_snap-<mediaId>'), sometimes a sub-variant
    ('discover_story_streaming_snap.discover_story_streaming_snap_ff-...', 'bitmoji_lens_glb_asset.glb-...').
    Keys without a feature: bare UUID (TEMPUNASSIGNED) or bare 32-hex (ONDEMAND / VALDIMODULESARCHIVE)."""
    if ek is None:
        return {'feature': None, 'variant': None, 'ident': None}
    if UUID_RE.match(ek):
        return {'feature': '<uuid>', 'variant': None, 'ident': ek}
    if HEX32_RE.match(ek):
        return {'feature': '<hex32>', 'variant': None, 'ident': ek}
    if '.' in ek:
        feat, rest = ek.split('.', 1)
        if '://' not in feat and '/' not in feat:
            if rest.startswith(feat + '-'):
                return {'feature': feat, 'variant': feat, 'ident': rest[len(feat) + 1:]}
            if '-' in rest:
                var, ident = rest.split('-', 1)
                return {'feature': feat, 'variant': var, 'ident': ident}
            return {'feature': feat, 'variant': rest, 'ident': ''}
    return {'feature': None, 'variant': None, 'ident': ek}


CHAT_FEATURES = {'chat_snap', 'chat_media', 'snap', 'chat_media_thumbnail', 'chat_wallpaper_media'}


def classify_claim_entity(ctx, pk):
    """Map a parsed external key to (linked_kind, linked_id)."""
    feat, var, ident = pk['feature'], pk['variant'], pk['ident'] or ''
    if feat in CHAT_FEATURES:
        mid = ident
        m = re.match(r'^([A-Za-z0-9_-]{21})(?:\.\d+)?$', ident)
        if m:
            mid = m.group(1)
        return 'chat_media', mid
    if feat == 'story_snap':
        return 'friend_story_snap', ident[:-6] if ident.endswith('_media') else ident
    if feat == 'story_thumb':
        m = re.search(r'friend_story_thumb/([0-9a-f-]{36})/([A-Z_]+)/(\d+)', ident)
        return 'friend_story_thumbnail', (m.group(1) if m else ident)
    if feat == 'discover_story_streaming_snap':
        return 'discover_spotlight_snap', ident
    if feat in ('spotlight_thumb', 'discover_feed_thumbnail'):
        return 'discover_spotlight_thumbnail', ident
    if feat == 'notification_thumbnails':
        return 'notification_thumbnail', ident
    if feat in ('lens_content_archive', 'lens_remote_assets_archive', 'lens_icon', 'explorer_lens_preview',
                'lens_remote_assets_media_blob', 'lens_content', 'lens_remote_assets'):
        return 'lens', ident
    if feat and (feat.startswith('bitmoji') or feat in ('customoji', 'non_user_bitmoji')):
        return 'bitmoji', ident
    if feat in ('external_sticker', 'snap_sticker', 'bitmoji_tag', 'snap_sticker_tag', 'emoji_tag',
                'ct_platform_item', 'shopping_stickers_model', 'custom_stickers'):
        return 'sticker', ident
    if feat == 'music_track_file':
        return 'music', ident
    if feat == 'bloops_fullscreen':
        return 'bloops', ident
    if feat == 'memories_mashup_nonbackup_assets':
        return 'memories_capture_session', ident.split('~')[0]
    if feat == 'memories_on_demand':
        return 'memories_asset', ident
    if feat == 'static-map-for-profile':
        return 'map_static_image', ident
    if feat in ('url-preview-response',):
        return 'url_preview', ident
    if feat == 'communities':
        return 'community', ident
    if feat in ('composer_encrypted_file', 'deprecated_global_scoped_image_cache', 'glideUrl'):
        return 'ui_image_asset', ident
    if feat == 'unattributed-url':
        return 'unattributed_url', ident
    if feat == '<uuid>':
        return 'local_uuid(unresolved)', ident
    if feat == '<hex32>':
        return 'on_demand_or_module', ident
    if feat in ('PerceptionMl', 'khand_medium'):
        return 'on_demand_asset', ident
    return (feat or 'other'), ident


# ----------------------------------------------------------------------------------------------
# cache_controller.db
# ----------------------------------------------------------------------------------------------
CC_REL = 'databases/native_content_manager/cache_controller.db'


def _decode_url_request(m):
    """CONTENT_RETRIEVAL_METADATA fields 5 / 6 (UrlRequestContent-like)."""
    return {
        'url': _s(pb_first(m, (1,))),
        'content_key': _s(pb_first(m, (4,))),
        'local_uri': _s(pb_first(m, (6, 2))),
        'context_name': _s(pb_first(m, (15, 2))),
        'media_type': _s(pb_first(m, (15, 3))),
    }


def decode_crm(blob):
    """snapchat.content.ContentRetrievalMetadata. String field names recovered from libclient.so:
    encryption_key(1), encryption_iv(2), content_id(8), sha256_hash_hex. Other fields DATA-ONLY."""
    m = pb_decode(blob) if blob else None
    if not m:
        return {}
    k = pb_first(m, (1,))
    iv = pb_first(m, (2,))
    primary = pb_msgs(m, (5,))
    fallbacks = pb_msgs(m, (6,))
    req = primary[0] if primary else (fallbacks[0] if fallbacks else None)
    d = {
        'encryption_key_b64': _s(k).strip() if k else None,
        'encryption_iv_b64': _s(iv).strip() if iv else None,
        'content_id': _s(pb_first(m, (8,))),
        'resolved_ts_ms': pb_first(m, (10,)),
        'field3': pb_first(m, (3,)),
        'field13': pb_first(m, (13,)),
        'field16': pb_first(m, (16,)),
        'field17': pb_first(m, (17,)),
        'n_urls': len(primary) + len(fallbacks),
        'bolt_media_ids': sorted(set(_s(x) for x in pb_get(m, (7, 1, 2, 2)) + pb_get(m, (7, 1, 3, 3, 2)) if x)),
        'variant_selection': _s(pb_first(m, (19, 21))),
    }
    if req:
        r = _decode_url_request(req)
        d.update({'url': r['url'], 'url_content_key': r['content_key'], 'local_uri': r['local_uri'],
                  'url_context_name': r['context_name'], 'url_media_type': r['media_type']})
    return d


def decode_children(blob):
    m = pb_decode(blob) if blob else None
    out = []
    for c in pb_msgs(m, (1,)):
        name = _s(pb_first(c, (1,)))
        size = pb_first(c, (2, 1))
        start = pb_first(c, (2, 2, 1))
        out.append({'suffix': name, 'size': size, 'range_start': start})
    return out


def decode_lifecycle(blob):
    """snapchat.content.ContentLifecycle (DATA-ONLY field meanings; state enum from libclient.so):
    1.2 content length, 1.3 state, 1.4 state timestamp (== DELETED_TIMESTAMP_MILLIS when EVICTED)."""
    m = pb_decode(blob) if blob else None
    if not m:
        return {}
    st = pb_first(m, (1, 3))
    return {'lifecycle_state': _enum(LIFECYCLE_STATE, st) if st is not None else None,
            'lifecycle_ts_ms': pb_first(m, (1, 4)), 'lifecycle_length': pb_first(m, (1, 2)),
            'lifecycle_f5': pb_first(m, (5,)), 'lifecycle_f6_1': pb_first(m, (6, 1)),
            'lifecycle_f7_1': pb_first(m, (7, 1))}


def decode_ccm(blob):
    """snapchat.content.ContentClaimMetadata (DATA-ONLY): 3 = claim ts ms, 4.1.3 = ContentAttribution,
    4.1.1.1 / 4.1.1.2 = lens archive numeric id / sha256 (LENS_CONTENT), 5 = flag."""
    m = pb_decode(blob) if blob else None
    if not m:
        return {}
    sha = pb_first(m, (4, 1, 1, 2))
    return {'ccm_ts_ms': pb_first(m, (3,)), 'ccm_attribution': pb_first(m, (4, 1, 3)),
            'ccm_lens_numeric_id': pb_first(m, (4, 1, 1, 1)),
            'ccm_sha256': sha.hex() if isinstance(sha, (bytes, bytearray)) else None,
            'ccm_flag5': pb_first(m, (5,))}


def extract_cache_file_metadata(root):
    out = []
    with TempDB(root, CC_REL) as c:
        if c is None or not _has_table(c, 'CACHE_FILE_METADATA'):
            return out
        for r in c.execute('select rowid,USER_ID,CACHE_KEY,STORAGE_TYPE,TYPE,FILE_SIZE_BYTES,TOTAL_DISK_USED_BYTES,'
                           'KNOWN_CONTENT_LENGTH_BYTES,LAST_READ_TIMESTAMP_MILLIS,DELETED_TIMESTAMP_MILLIS,CHILDREN,'
                           'CONTENT_RETRIEVAL_METADATA,SHARD_INDEX,CONTENT_LIFECYCLE from CACHE_FILE_METADATA'):
            d = {'user_id': r[1], 'cache_key': r[2], 'storage_type': r[3], 'type': r[4],
                 'type_name': _enum(CACHE_FILE_TYPE, r[4]), 'file_size': r[5], 'total_disk_used': r[6],
                 'known_content_length': r[7], 'last_read_ms': r[8], 'deleted_ms': r[9] or 0,
                 'children': decode_children(r[10]), 'shard_index': r[12],
                 '_source': '%s:CACHE_FILE_METADATA:%d' % (CC_REL, r[0])}
            d.update(decode_crm(r[11]))
            d.update(decode_lifecycle(r[13]))
            out.append(d)
    return out


def extract_cache_file_claims(root):
    out = []
    with TempDB(root, CC_REL) as c:
        if c is None or not _has_table(c, 'CACHE_FILE_CLAIM'):
            return out
        for r in c.execute('select rowid,USER_ID,CACHE_KEY,MEDIA_CONTEXT_TYPE,EXTERNAL_KEY,IS_AUTHORITATIVE,'
                           'EXPIRATION_TIMESTAMP_MILLIS,DELETED_TIMESTAMP_MILLIS,CONTENT_CLAIM_METADATA,'
                           'CONTENT_ATTRIBUTION,CREATION_TIMESTAMP_MILLIS from CACHE_FILE_CLAIM'):
            pk = parse_external_key(r[4])
            kind, lid = classify_claim_entity(r[3], pk)
            d = {'user_id': r[1], 'cache_key': r[2], 'media_context_type': r[3],
                 'media_context_name': _enum(MEDIA_CONTEXT_TYPE, r[3]), 'external_key': r[4],
                 'ek_feature': pk['feature'], 'ek_variant': pk['variant'], 'ek_ident': pk['ident'],
                 'linked_kind': kind, 'linked_id': lid, 'is_authoritative': r[5],
                 'expiration_ms': r[6], 'deleted_ms': r[7] or 0, 'content_attribution': r[9],
                 'content_attribution_name': _enum(CONTENT_ATTRIBUTION, r[9] or 0), 'creation_ms': r[10],
                 '_source': '%s:CACHE_FILE_CLAIM:%d' % (CC_REL, r[0])}
            d.update(decode_ccm(r[8]))
            out.append(d)
    return out


def extract_cache_tombstones(root):
    out = []
    with TempDB(root, CC_REL) as c:
        if c is None or not _has_table(c, 'CACHE_FILE_SAMPLED_TOMBSTONE'):
            return out
        claims = collections.defaultdict(list)
        for u, k, ek in c.execute('select USER_ID,CACHE_KEY,EXTERNAL_KEY from CACHE_FILE_CLAIM'):
            claims[(u, k)].append(ek)
        for r in c.execute('select rowid,USER_ID,CACHE_KEY,MEDIA_CONTEXT_TYPE,IS_SHARED,DELETION_REASON,'
                           'BYTES_DELETED,DELETED_TIMESTAMP_MILLIS,FETCH_PRIORITY,FETCH_PRIORITY_V2 '
                           'from CACHE_FILE_SAMPLED_TOMBSTONE'):
            out.append({'user_id': r[1], 'cache_key': r[2], 'media_context_type': r[3],
                        'media_context_name': _enum(MEDIA_CONTEXT_TYPE, r[3]), 'is_shared': r[4],
                        'deletion_reason': r[5], 'deletion_reason_name': _enum(DELETION_REASON, r[5]),
                        'bytes_deleted': r[6], 'deleted_ms': r[7], 'fetch_priority': r[8],
                        'fetch_priority_v2': r[9], 'surviving_claim_external_keys': claims.get((r[1], r[2]), []),
                        '_source': '%s:CACHE_FILE_SAMPLED_TOMBSTONE:%d' % (CC_REL, r[0])})
    return out


def extract_cache_misc(root):
    """CACHE_KEY_VIRTUALIZATION, TASK_RUN_LOGS, PLAYBACK_RESOLUTION_STATS, MEDIA_CONTEXT_TYPE_CACHE_POLICIES."""
    out = []
    with TempDB(root, CC_REL) as c:
        if c is None:
            return out
        if _has_table(c, 'CACHE_KEY_VIRTUALIZATION'):
            for r in c.execute('select rowid,USER_ID,VIRTUAL_CACHE_KEY,CACHE_KEY from CACHE_KEY_VIRTUALIZATION'):
                out.append({'table': 'CACHE_KEY_VIRTUALIZATION', 'user_id': r[1], 'virtual_cache_key': r[2],
                            'cache_key': r[3], '_source': '%s:CACHE_KEY_VIRTUALIZATION:%d' % (CC_REL, r[0])})
        if _has_table(c, 'TASK_RUN_LOGS'):
            for r in c.execute('select rowid,TASK_NAME,LAST_RUN_MILLIS from TASK_RUN_LOGS'):
                out.append({'table': 'TASK_RUN_LOGS', 'task_name': r[1], 'last_run_ms': r[2],
                            '_source': '%s:TASK_RUN_LOGS:%d' % (CC_REL, r[0])})
        if _has_table(c, 'PLAYBACK_RESOLUTION_STATS'):
            for r in c.execute('select rowid,* from PLAYBACK_RESOLUTION_STATS'):
                out.append({'table': 'PLAYBACK_RESOLUTION_STATS', 'user_id': r[1], 'resolution_bucket': r[2],
                            'decayed_play_duration_ms': r[3], 'decayed_media_duration_ms': r[4],
                            'decayed_play_count': r[5], 'last_updated_ms': r[6],
                            '_source': '%s:PLAYBACK_RESOLUTION_STATS:%d' % (CC_REL, r[0])})
        if _has_table(c, 'MEDIA_CONTEXT_TYPE_CACHE_POLICIES'):
            for r in c.execute('select rowid,* from MEDIA_CONTEXT_TYPE_CACHE_POLICIES'):
                out.append({'table': 'MEDIA_CONTEXT_TYPE_CACHE_POLICIES', 'media_context_type': r[1],
                            'media_context_name': _enum(MEDIA_CONTEXT_TYPE, r[1]), 'ttl_override_s': r[2],
                            'refresh_ttl_s': r[3], '_source': '%s:MEDIA_CONTEXT_TYPE_CACHE_POLICIES:%d' % (CC_REL, r[0])})
    return out


# ----------------------------------------------------------------------------------------------
# Linkage sources: arroyo.db, main.db, media_packages
# ----------------------------------------------------------------------------------------------
MEDIA_ID_RE = re.compile(rb'^[A-Za-z0-9_-]{21}$')


def build_arroyo_media_index(root):
    """media id (21 chars) -> list of messages. Walks every length-delimited value in message_content
    (the canonical location is path 4.5.1.3.2.2)."""
    idx = collections.defaultdict(list)
    rel = 'databases/arroyo.db'
    with TempDB(root, rel) as a:
        if a is None or not _has_table(a, 'conversation_message'):
            return idx
        for r in a.execute('select rowid,client_conversation_id,client_message_id,server_message_id,sender_id,'
                           'creation_timestamp,content_type,message_content from conversation_message'):
            m = pb_decode(r[7])
            if not m:
                continue
            seen = set()
            stack = [(m, ())]
            while stack:
                msg, path = stack.pop()
                for e in msg:
                    p = path + (e[0],)
                    raw = e[3] if e[1] == 'm' else (e[2] if e[1] == 'b' else None)
                    if raw is not None and MEDIA_ID_RE.match(raw):
                        mid = raw.decode()
                        if mid not in seen:
                            seen.add(mid)
                            idx[mid].append({'client_conversation_id': r[1], 'client_message_id': r[2],
                                             'server_message_id': r[3], 'sender_id': r[4],
                                             'creation_timestamp_ms': r[5], 'content_type': r[6],
                                             'pb_path': '.'.join(map(str, p)),
                                             '_source': '%s:conversation_message:%d' % (rel, r[0])})
                    if e[1] == 'm':
                        stack.append((e[2], p))
    return idx


def build_story_snap_index(root):
    idx = {}
    rel = 'databases/main.db'
    with TempDB(root, rel) as c:
        if c is None or not _has_table(c, 'Snap'):
            return idx
        has_story = _has_table(c, 'Story')
        q = ('select s.rowid,s.snapId,s.mediaId,s.timestamp,s.snapType,s.storyRowId,%s from Snap s %s' %
             (('st.storyId,st.userId,st.kind' if has_story else 'null,null,null'),
              ('left join Story st on st._id=s.storyRowId' if has_story else '')))
        for r in c.execute(q):
            d = {'snap_id': r[1], 'snap_timestamp_ms': r[3], 'snap_type': r[4], 'story_row_id': r[5],
                 'story_id': r[6], 'story_user_id': r[7], 'story_kind': r[8],
                 '_source': '%s:Snap:%d' % (rel, r[0])}
            for k in (r[1], r[2]):
                if k:
                    idx[k] = d
    return idx


def extract_media_packages(root):
    out = []
    rel = 'databases/media_packages'
    with TempDB(root, rel) as c:
        if c is None or not _has_table(c, 'media_package'):
            return out
        for r in c.execute('select rowid,_id,session_id,state,created_timestamp,release_callsite,data from media_package'):
            try:
                j = json.loads(r[6]) if r[6] else {}
            except (ValueError, TypeError):
                j = {}
            md = j.get('media', {}) if isinstance(j, dict) else {}
            out.append({'session_id': r[2], 'state': r[3], 'created_ms': r[4], 'release_callsite': r[5],
                        'content_id': j.get('content_id'), 'edits_id': j.get('edits_id'),
                        'media_id': j.get('mediaId'), 'media_type': md.get('media_type'),
                        'capture_session_id': md.get('capture_session_id'),
                        'capture_timestamp_ms': md.get('capture_timestamp'),
                        'width': md.get('width'), 'height': md.get('height'),
                        'video_duration_ms': md.get('video_duration_ms'),
                        'media_file_size_bytes': md.get('media_file_size_bytes'),
                        'is_front_facing': md.get('is_front_facing'), 'is_gen_ai': md.get('isGenAi'),
                        'lens_id': (md.get('lens_metadata') or {}).get('lens_id'),
                        'n_assets': len(j.get('assets') or []),
                        '_source': '%s:media_package:%d' % (rel, r[0])})
        for t in ('media_package_file_lookup', 'media_package_shared_files'):
            if _has_table(c, t):
                for r in c.execute('select rowid,* from %s' % t):
                    out.append({'table': t, 'row': [str(x) for x in r[1:]], '_source': '%s:%s:%d' % (rel, t, r[0])})
    return out


# ----------------------------------------------------------------------------------------------
# journal.db (Java file_manager disk cache)  -> files/file_manager/<feature>/<key>.<index>
# ----------------------------------------------------------------------------------------------
def extract_journal(root):
    out = []
    rel = 'databases/journal.db'
    with TempDB(root, rel) as c:
        if c is None or not _has_table(c, 'journal_entry'):
            return out
        for r in c.execute('select e.rowid,j.path,j.size,j.locked_size,e.key,e.sequence_number,e.value_count,e.status,'
                           'e.last_update_time,e.last_read_time,e.lock_count,e.total_size,e.value_sizes,e.expiration,'
                           'e.last_consumed_time,e.metadata from journal_entry e join journal j on j._id=e.journal_id'):
            try:
                vs = r[12] or b''
                sizes = [struct.unpack('>q', vs[i:i + 8])[0] for i in range(0, len(vs) - 7, 8)]
                vcount = r[6] if isinstance(r[6], int) and not isinstance(r[6], bool) else 0
                nfiles = max(0, min(vcount, max(len(sizes), 64), 4096))
                dpath = r[1]
                m = re.search(r'/com\.snapchat\.android/(.*)$', dpath or '')
                reldir = m.group(1) if m else dpath
                key = r[4]
                out.append({'journal_dir': reldir, 'key': key, 'key_id': key.split('.', 1)[0],
                            'key_variant': key.split('.', 1)[1] if '.' in key else None,
                            'sequence_number': r[5], 'value_count': r[6], 'status': r[7],
                            'last_update_ms': r[8], 'last_read_ms': r[9], 'lock_count': r[10], 'total_size': r[11],
                            'value_sizes': sizes, 'expiration_ms': r[13], 'last_consumed_ms': r[14],
                            'has_metadata': r[15] is not None,
                            'files': ['%s/%s.%d' % (reldir, key, i) for i in range(nfiles)],
                            '_source': '%s:journal_entry:%d' % (rel, r[0])})
            except (TypeError, AttributeError, ValueError, IndexError, struct.error):
                continue  # one malformed row must not abort the extractor
    return out


# ----------------------------------------------------------------------------------------------
# upload DB + upload_ files
# ----------------------------------------------------------------------------------------------
def extract_uploads(root, link_arroyo=True):
    out = []
    rel = 'databases/upload'
    with TempDB(root, rel) as c:
        if c is not None:
            if _has_table(c, 'UploadState'):
                for r in c.execute('select rowid,asset_type,media_context_type,media_type,request_id,upload_url,'
                                   'create_timestamp,headers,status_code,upload_location_cache_key from UploadState'):
                    rid = r[4] or ''
                    m = re.match(r'^([0-9a-f-]{36})-(\d+)-([A-Z_]+)$', rid)
                    try:
                        hdr = json.loads(r[7]) if r[7] else {}
                    except ValueError:
                        hdr = {}
                    obj = re.sub(r'^https?://[^/]+/([^?]*).*$', r'\1', r[5] or '')
                    last = obj.rsplit('/', 1)[-1]
                    out.append({'table': 'UploadState', 'asset_type': r[1],
                                'upload_media_id': last if re.match(r'^[A-Za-z0-9_-]{21}$', last) else None,
                                'asset_type_name': _enum(UPLOAD_ASSET_TYPE, r[1]),
                                'media_context_type': r[2], 'media_context_name': _enum(MEDIA_CONTEXT_TYPE, r[2]),
                                'media_type': r[3], 'media_type_name': _enum(MEDIA_TYPE, r[3]),
                                'request_id': rid, 'request_uuid': m.group(1) if m else None,
                                'request_index': int(m.group(2)) if m else None,
                                'upload_url_host': re.sub(r'^https?://([^/]+)/.*$', r'\1', r[5] or ''),
                                'upload_object': re.sub(r'^https?://[^/]+/([^?]*).*$', r'\1', r[5] or ''),
                                'create_ts_s': r[6], 'http_status': r[8], 'server_date': hdr.get('date'),
                                'etag': hdr.get('etag'), 'location_cache_key': r[9],
                                '_source': '%s:UploadState:%d' % (rel, r[0])})
            if _has_table(c, 'UploadLocation'):
                for r in c.execute('select rowid,upload_url,cache_key,expiry_in_seconds,attribution,proto_bytes from UploadLocation'):
                    m = pb_decode(r[5])
                    out.append({'table': 'UploadLocation', 'cache_key': r[2], 'expiry_s': r[3],
                                'attribution': r[4],
                                'upload_object': re.sub(r'^https?://[^/]+/([^?]*).*$', r'\1', r[1] or ''),
                                'download_url': _s(pb_first(m, (5, 2))),
                                'bolt_media_id': _s(pb_first(m, (5, 3, 2, 2))),
                                '_source': '%s:UploadLocation:%d' % (rel, r[0])})
            if _has_table(c, 'UploadLocationCacheConfig'):
                for r in c.execute('select rowid,* from UploadLocationCacheConfig'):
                    out.append({'table': 'UploadLocationCacheConfig', 'cache_key': r[1], 'bucket_id': r[2],
                                'storage_tier': r[3], 'upload_method': r[4], 'low_watermark': r[5],
                                '_source': '%s:UploadLocationCacheConfig:%d' % (rel, r[0])})
    if link_arroyo:
        idx = build_arroyo_media_index(root)
        for u in out:
            msgs = idx.get(u.get('upload_media_id') or '', [])
            if msgs:
                m = msgs[0]
                u.update({'arroyo_message': '%s:%s' % (m['client_conversation_id'], m['client_message_id']),
                          'arroyo_sender_id': m['sender_id'], 'arroyo_creation_ms': m['creation_timestamp_ms'],
                          'arroyo_source': m['_source']})
    up = 'files/native_content_manager/com.snap.file_manager_4_upload_'
    for relp, full in _walk_files(root, up):
        b = open(full, 'rb').read()
        d = {'table': 'upload_file', 'relpath': relp, 'size': len(b), '_source': relp}
        if relp.endswith('upload_locations_policy'):
            m = pb_decode(b)
            d['decider_id'] = _s(pb_first(m, (1, 1)))
            d['decider_version'] = _s(pb_first(m, (1, 2)))
            d['policy_ts'] = pb_first(m, (1, 3, 1))
        else:
            d['text'] = b.decode('latin1')[:128]
        out.append(d)
    return out


def extract_network_mapping(root):
    rel = 'files/native_content_manager/com.snap.file_manager_4_config_/cached_network_mapping.bin'
    p = os.path.join(root, *rel.split('/'))
    if not os.path.isfile(p):
        return []
    m = pb_decode(open(p, 'rb').read())
    out = []
    for i, e in enumerate(pb_msgs(m, (1,))):
        for j, t in enumerate(pb_msgs(e, (1,))):
            out.append({'template': _s(pb_first(t, (3,))), 'storage_provider': pb_first(t, (1,)),
                        'cdn_provider': pb_first(t, (2,)), '_source': '%s:entry[%d][%d]' % (rel, i, j)})
    return out


# ----------------------------------------------------------------------------------------------
# ExoPlayer SimpleCache (files/streaming)
# ----------------------------------------------------------------------------------------------
def _read_utf(b, o):
    ln = struct.unpack_from('>H', b, o)[0]
    return b[o + 2:o + 2 + ln].decode('utf-8', 'replace'), o + 2 + ln


def parse_exo_index(b):
    """ExoPlayer CachedContentIndex (legacy .exi). version, flags, count, [id, key(UTF), metadata].

    Hardened: lengths/counts are bounds-checked and the offset must strictly increase, so a crafted
    index cannot loop ~2^31 times or move backwards. Malformed input raises ValueError/struct.error."""
    o = 0
    n_b = len(b)
    ver, = struct.unpack_from('>i', b, o)
    o += 4
    flags = 0
    if ver >= 1:
        flags, = struct.unpack_from('>i', b, o)
        o += 4
    if flags & 1:
        return ver, flags, None
    cnt, = struct.unpack_from('>i', b, o)
    o += 4
    # every item needs at least 6 bytes (id + UTF length), so cnt can never legitimately exceed this
    if cnt < 0 or cnt > n_b // 6 + 1:
        raise ValueError('implausible exo index entry count')
    items = []
    for _ in range(cnt):
        start = o
        cid, = struct.unpack_from('>i', b, o)
        o += 4
        key, o = _read_utf(b, o)
        meta = {}
        if ver < 2:
            meta['exo_len'], = struct.unpack_from('>q', b, o)
            o += 8
        else:
            n, = struct.unpack_from('>i', b, o)
            o += 4
            if n < 0 or n > (n_b - o) // 6 + 1:
                raise ValueError('implausible exo metadata count')
            for _ in range(n):
                before = o
                name, o = _read_utf(b, o)
                vs, = struct.unpack_from('>i', b, o)
                o += 4
                if vs < 0 or o + vs > n_b:
                    raise ValueError('bad exo metadata length')
                v = b[o:o + vs]
                o += vs
                if o <= before:
                    raise ValueError('exo index offset did not advance')
                meta[name] = struct.unpack('>q', v)[0] if name == 'exo_len' and vs == 8 else v.decode('utf-8', 'replace')
        if o <= start or o > n_b:
            raise ValueError('exo index offset did not advance')
        items.append((start, cid, key, meta))
    return ver, flags, items


def extract_streaming_cache(root, manifest=None):
    out = []
    base = 'files/streaming'
    idxp = os.path.join(root, 'files', 'streaming', 'cached_content_index.exi')
    keys = {}
    if os.path.isfile(idxp):
        try:
            ver, flags, items = parse_exo_index(open(idxp, 'rb').read())
            for start, cid, key, meta in items or []:
                keys[cid] = (key, meta)
                out.append({'kind': 'exo_index_entry', 'content_id': cid, 'key': key,
                            'exo_len': meta.get('exo_len'), 'exo_redir': meta.get('exo_redir'),
                            '_source': '%s/cached_content_index.exi:%d' % (base, start)})
        except Exception:
            pass
    for relp, full in _walk_files(root, base):
        m = re.match(r'.*/(\d+)\.(\d+)\.(\d+)\.v3\.exo$', relp)
        if not m:
            continue
        cid, pos, ts = int(m.group(1)), int(m.group(2)), int(m.group(3))
        k = keys.get(cid, (None, {}))
        out.append({'kind': 'exo_span', 'relpath': relp, 'content_id': cid, 'position': pos,
                    'last_touch_ms': ts, 'size': os.path.getsize(full), 'key': k[0],
                    'exo_len': k[1].get('exo_len'), '_source': relp})
    return out


# ----------------------------------------------------------------------------------------------
# Bloops
# ----------------------------------------------------------------------------------------------
def extract_bloops(root):
    out = []
    rel = 'databases/feature'
    with TempDB(root, rel) as c:
        if c is not None and _has_table(c, 'FriendBloopsDataStorage'):
            for r in c.execute('select rowid,userId,username,formatVersion,sdkVersion,rawImageUrl,processedImageUrl,'
                               'gender,hairStyle,creationTimestamp from FriendBloopsDataStorage'):
                out.append({'kind': 'FriendBloopsDataStorage', 'user_id': r[1], 'username': r[2],
                            'format_version': r[3], 'sdk_version': r[4], 'raw_image_url': r[5],
                            'processed_image_url': r[6], 'gender': r[7], 'hair_style': r[8], 'creation_ms': r[9],
                            '_source': '%s:FriendBloopsDataStorage:%d' % (rel, r[0])})
    folders = collections.Counter()
    for relp, full in _walk_files(root, 'files/bloops'):
        parts = relp.split('/')
        if 'fullscreen_images_cache' in parts:
            i = parts.index('fullscreen_images_cache')
            folders['/'.join(parts[i + 1:-1]) or '<root>'] += 1
    for f, n in sorted(folders.items()):
        m = re.search(r'(\d+\.\d+)-.*?scenario_id-?([0-9-]+)', f)
        out.append({'kind': 'fullscreen_frame_folder', 'folder': f, 'n_files': n,
                    'format_version': m.group(1) if m else None, 'scenario_token': m.group(2) if m else None,
                    '_source': 'files/bloops/fullscreen_images_cache/' + f})
    return out


# ----------------------------------------------------------------------------------------------
# Media table
# ----------------------------------------------------------------------------------------------
NCM_DIR = 'files/native_content_manager'
NCM_NAME_RE = re.compile(r'^([0-9a-f]{32})(?:_(PREFETCH|(\d+)-(\d+)|z([0-9a-f]{32})))?$')


def _owner_from_tree(root):
    d = os.path.join(root, 'files', 'native_content_manager')
    if os.path.isdir(d):
        for n in os.listdir(d):
            m = re.match(r'com\.snap\.file_manager_3_SCContent_([0-9a-f-]{36})$', n)
            if m:
                return m.group(1)
    return None


def build_media_table(root, manifest_path=None, with_embedded_metadata=True, compute_missing_hashes=False):
    """One row per on-disk file in native_content_manager SCContent stores, files/file_manager, files/bloops,
    files/streaming; plus one row per cache-metadata entry whose file no longer exists (present=False)."""
    manifest = load_manifest(manifest_path)
    owner = _owner_from_tree(root)
    meta = {(m['user_id'], m['cache_key']): m for m in extract_cache_file_metadata(root)}
    claims = collections.defaultdict(list)
    for cl in extract_cache_file_claims(root):
        claims[(cl['user_id'], cl['cache_key'])].append(cl)
    arroyo = build_arroyo_media_index(root)
    stories = build_story_snap_index(root)
    mps = [m for m in extract_media_packages(root) if 'table' not in m]
    mp_by = collections.defaultdict(list)
    for m in mps:
        for k in ('media_id', 'edits_id', 'content_id', 'session_id', 'capture_session_id'):
            if m.get(k):
                mp_by[m[k]].append((k, m))
    journal = {}
    for j in extract_journal(root):
        for f in j['files']:
            journal[f] = j
    zip_entries = {}  # (uid, ck) -> {sha256(entry)[:32]: entry_name}

    def resolve_links(cls, uid):
        links = []
        for cl in cls:
            kind, lid = cl['linked_kind'], cl['linked_id']
            if kind == 'chat_media':
                for msg in arroyo.get(lid, []):
                    own = uid or owner
                    links.append({'kind': 'arroyo_message', 'id': '%s:%s' % (msg['client_conversation_id'], msg['client_message_id']),
                                  'media_id': lid, 'sender_id': msg['sender_id'],
                                  'direction': ('sent' if own and msg['sender_id'] == own else 'received'),
                                  'creation_ms': msg['creation_timestamp_ms'], 'pb_path': msg['pb_path'],
                                  '_source': msg['_source']})
            elif kind == 'friend_story_snap' and lid in stories:
                s = stories[lid]
                links.append({'kind': 'main.Snap', 'id': lid, 'creation_ms': s['snap_timestamp_ms'],
                              'story_id': s['story_id'], 'story_user_id': s['story_user_id'], '_source': s['_source']})
            elif kind == 'memories_capture_session':
                for k, m in mp_by.get(lid, []):
                    links.append({'kind': 'media_package', 'id': m['session_id'], 'match': k,
                                  'creation_ms': m['created_ms'], '_source': m['_source']})
        return links

    rows = []
    seen_meta = set()
    # ---- native content manager stores
    for relp, full in sorted(_walk_files(root, NCM_DIR)):
        parts = relp.split('/')
        if len(parts) < 4 or 'SCContent' not in parts[2]:
            continue
        store = parts[2]
        uid = store.split('SCContent_', 1)[1]
        name = parts[-1]
        mm = NCM_NAME_RE.match(name)
        size = os.path.getsize(full)
        head = read_head(full)
        dtype = detect_type(head, size)
        row = {'relpath': relp, 'store': 'ncm:' + ('user' if uid else 'global'), 'size': size,
               'detected_type': dtype, 'present': True, '_source': relp}
        if not mm:
            row.update({'cache_key': None, 'fragment': 'unrecognised-name'})
            rows.append(row)
            continue
        ck = mm.group(1)
        sfx = mm.group(2)
        frag = 'whole'
        if sfx == 'PREFETCH':
            frag = 'prefetch(head bytes)'
        elif mm.group(3):
            frag = 'byte_range'
            row['range_start'], row['range_end'] = int(mm.group(3)), int(mm.group(4))
        elif mm.group(5):
            frag = 'zip_entry'
            row['zip_entry_hash'] = mm.group(5)
        md = meta.get((uid, ck))
        if md and md['type'] == 3 and frag == 'whole':
            frag = 'zip_entry_list'
            pm = pb_decode(open(full, 'rb').read())
            names = [_s(x) for x in pb_get(pm, (1,))]
            row['zip_entries'] = names
            zip_entries[(uid, ck)] = {hashlib.sha256(n.encode()).hexdigest()[:32]: n for n in names if n}
        elif md and md['type'] == 2 and frag == 'whole':
            frag = 'chunk_parent'
        row['fragment'] = frag
        row['is_fragment'] = frag not in ('whole',)
        row['cache_key'] = ck
        row['user_id'] = uid
        rows.append(row)
        seen_meta.add((uid, ck))
    # resolve zip entry names (needs all parents)
    for row in rows:
        if row.get('fragment') == 'zip_entry':
            row['zip_entry_name'] = zip_entries.get((row['user_id'], row['cache_key']), {}).get(row['zip_entry_hash'])
    # ---- attach metadata + claims
    for row in rows:
        if not row.get('cache_key'):
            continue
        key = (row['user_id'], row['cache_key'])
        md = meta.get(key)
        cls = claims.get(key, [])
        _attach(row, md, cls, resolve_links(cls, row['user_id']))
    # ---- metadata rows without a file (deleted / evicted)
    for key, md in meta.items():
        if key in seen_meta:
            continue
        cls = claims.get(key, [])
        row = {'relpath': None, 'store': 'ncm:' + ('user' if key[0] else 'global'), 'size': None,
               'detected_type': None, 'present': False, 'cache_key': key[1], 'user_id': key[0],
               'fragment': None, 'is_fragment': False, '_source': md['_source']}
        _attach(row, md, cls, resolve_links(cls, key[0]))
        rows.append(row)

    # ---- Java file_manager (journal.db)
    for relp, full in sorted(_walk_files(root, 'files/file_manager')):
        size = os.path.getsize(full)
        dtype = detect_type(read_head(full), size)
        parts = relp.split('/')
        row = {'relpath': relp, 'store': 'file_manager:' + parts[2], 'size': size, 'detected_type': dtype,
               'present': True, 'is_fragment': relp.endswith('.tmp'),
               'fragment': 'tmp(incomplete write)' if relp.endswith('.tmp') else 'whole', '_source': relp}
        j = journal.get(relp)
        if j:
            row.update({'cache_key': j['key'], 'last_read_ms': j['last_read_ms'],
                        'claim_created_ms': j['last_update_ms'], 'expiration_ms': j['expiration_ms'],
                        'journal_source': j['_source']})
            kid = j['key_id']
            links = [{'kind': 'media_package', 'id': m['session_id'], 'match': k, 'creation_ms': m['created_ms'],
                      'capture_ts_ms': m['capture_timestamp_ms'], '_source': m['_source']}
                     for k, m in mp_by.get(kid, [])]
            row['links'] = links
            row['linked_kind'] = 'media_package' if links else ('file_manager:' + parts[2])
            row['linked_id'] = links[0]['id'] if links else kid
        else:
            row['linked_kind'] = 'file_manager:' + parts[2]
        rows.append(row)
    # ---- bloops
    for relp, full in sorted(_walk_files(root, 'files/bloops')):
        size = os.path.getsize(full)
        rows.append({'relpath': relp, 'store': 'bloops', 'size': size,
                     'detected_type': detect_type(read_head(full), size), 'present': True, 'is_fragment': False,
                     'fragment': 'animation_frame' if re.search(r'/\d+\.jpg$', relp) else 'whole',
                     'linked_kind': 'bloops', '_source': relp})
    # ---- exoplayer
    for s in extract_streaming_cache(root):
        if s['kind'] != 'exo_span':
            continue
        full = os.path.join(root, *s['relpath'].split('/'))
        pk = parse_external_key(s['key']) if s['key'] else {'feature': None, 'ident': None}
        rows.append({'relpath': s['relpath'], 'store': 'exoplayer', 'size': s['size'],
                     'detected_type': detect_type(read_head(full), s['size']), 'present': True,
                     'is_fragment': True, 'fragment': 'byte_range', 'range_start': s['position'],
                     'range_end': s['position'] + s['size'], 'external_keys': [s['key']] if s['key'] else [],
                     'linked_kind': pk['feature'], 'linked_id': pk['ident'], 'last_read_ms': s['last_touch_ms'],
                     '_source': s['_source']})

    # ---- hashes + embedded metadata
    for row in rows:
        if row.get('relpath'):
            mf = manifest.get(row['relpath'])
            row['sha256'] = mf['sha256'] if mf else None
            full = os.path.join(root, *row['relpath'].split('/'))
            if row['sha256'] is None and compute_missing_hashes:
                h = hashlib.sha256()
                with open(full, 'rb') as f:
                    for chunk in iter(lambda: f.read(1 << 20), b''):
                        h.update(chunk)
                row['sha256'] = h.hexdigest()
            if with_embedded_metadata and row['detected_type'] in ('jpeg', 'mp4', 'png', 'webp', 'bloops-bin(jpeg@16)'):
                try:
                    row['embedded'] = embedded_metadata(full, row['detected_type'])
                except Exception as ex:  # never fail the whole table
                    row['embedded'] = {'error': str(ex)}
    return rows


def _attach(row, md, cls, links):
    if md:
        row.update({'metadata_type': md['type_name'], 'last_read_ms': md['last_read_ms'],
                    'metadata_deleted_ms': md['deleted_ms'], 'resolved_ts_ms': md.get('resolved_ts_ms'),
                    'content_id': md.get('content_id'), 'download_url': md.get('url'),
                    'has_media_key': bool(md.get('encryption_key_b64')),
                    'encryption_key_b64': md.get('encryption_key_b64'),
                    'encryption_iv_b64': md.get('encryption_iv_b64'),
                    'known_content_length': md.get('known_content_length'),
                    'lifecycle_state': md.get('lifecycle_state'), 'metadata_source': md['_source']})
    row['context_types'] = sorted(set(c['media_context_name'] for c in cls))
    row['external_keys'] = [c['external_key'] for c in cls]
    row['content_attributions'] = sorted(set(c['content_attribution_name'] for c in cls))
    row['claim_created_ms'] = min((c['creation_ms'] for c in cls if c['creation_ms']), default=None)
    row['claim_deleted_ms'] = max((c['deleted_ms'] for c in cls), default=0)
    row['claim_expiration_ms'] = max((c['expiration_ms'] or 0 for c in cls), default=None)
    row['claim_sources'] = [c['_source'] for c in cls]
    kinds = [(c['linked_kind'], c['linked_id']) for c in cls]
    # prefer the most specific entity (chat > story > others)
    order = ['chat_media', 'friend_story_snap', 'memories_capture_session', 'discover_spotlight_snap',
             'friend_story_thumbnail', 'notification_thumbnail', 'lens', 'bitmoji', 'sticker']
    kinds.sort(key=lambda kv: order.index(kv[0]) if kv[0] in order else 99)
    row['linked_kind'], row['linked_id'] = kinds[0] if kinds else ('unclaimed', None)
    row['links'] = links


# ----------------------------------------------------------------------------------------------
# Convenience: flat media table for CSV export
# ----------------------------------------------------------------------------------------------
MEDIA_COLUMNS = ['relpath', 'present', 'store', 'sha256', 'size', 'detected_type', 'cache_key', 'fragment',
                 'is_fragment', 'range_start', 'range_end', 'zip_entry_name', 'context_types', 'external_keys',
                 'content_attributions', 'linked_kind', 'linked_id', 'link_message', 'link_sender_id',
                 'link_direction', 'link_creation_ms', 'claim_created_ms', 'resolved_ts_ms', 'last_read_ms',
                 'claim_deleted_ms', 'metadata_deleted_ms', 'has_media_key', 'exif', 'exif_datetime_original',
                 'gps', 'mp4_creation_utc_s', 'mp4_location_atom', '_source']


def flatten_media_row(r):
    o = {k: r.get(k) for k in MEDIA_COLUMNS}
    for k in ('context_types', 'external_keys', 'content_attributions'):
        o[k] = ';'.join(r.get(k) or [])
    lk = (r.get('links') or [None])[0]
    if lk:
        o['link_message'] = lk.get('id')
        o['link_sender_id'] = lk.get('sender_id')
        o['link_direction'] = lk.get('direction')
        o['link_creation_ms'] = lk.get('creation_ms')
    em = r.get('embedded') or {}
    o['exif'] = em.get('exif')
    o['exif_datetime_original'] = em.get('exif_datetime_original')
    o['gps'] = em.get('gps')
    o['mp4_creation_utc_s'] = em.get('mvhd_creation_utc_s')
    o['mp4_location_atom'] = em.get('location_atom')
    return o


def _csv_cell(v):
    """Neutralise spreadsheet formulas in evidence strings (=, +, -, @, tab, CR first)."""
    if isinstance(v, str) and v[:1] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + v
    return v


def write_media_csv(rows, path):
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=MEDIA_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({k: _csv_cell(v) for k, v in flatten_media_row(r).items()})


def summarize_media_table(rows):
    """Counts used in the findings report."""
    s = collections.OrderedDict()
    present = [r for r in rows if r.get('present')]
    s['files_present'] = len(present)
    s['metadata_rows_without_file'] = sum(1 for r in rows if not r.get('present'))
    s['by_store'] = dict(collections.Counter(r['store'].split(':')[0] + (':' + r['store'].split(':')[1] if r['store'].startswith('ncm') else '') for r in present))
    s['by_type'] = dict(collections.Counter(r['detected_type'] for r in present))
    s['fragments'] = dict(collections.Counter(r.get('fragment') for r in present))
    ncm = [r for r in present if r['store'].startswith('ncm')]
    s['ncm_by_linked_kind'] = dict(collections.Counter(r.get('linked_kind') for r in ncm))
    logical = [r for r in ncm if r.get('fragment') in ('whole', 'chunk_parent', 'zip_entry_list')]
    chat = [r for r in logical if r.get('linked_kind') == 'chat_media']

    def direction(r):
        d = sorted(set(l.get('direction') for l in r.get('links', []) if l.get('kind') == 'arroyo_message'))
        return '/'.join(d) or 'no_arroyo_message'
    s['ncm_chat_items_by_direction'] = dict(collections.Counter(direction(r) for r in chat))
    gone = [r for r in rows if not r.get('present')]
    s['deleted_metadata_by_linked_kind'] = dict(collections.Counter(r.get('linked_kind') for r in gone))
    s['deleted_chat_by_direction'] = dict(collections.Counter(direction(r) for r in gone if r.get('linked_kind') == 'chat_media'))
    ex = collections.Counter()
    for r in present:
        em = r.get('embedded') or {}
        if em.get('exif'):
            ex['exif:' + r['store']] += 1
        if em.get('gps'):
            ex['gps:' + r['store']] += 1
        if em.get('exif_datetime_original'):
            ex['datetime_original:' + r['store']] += 1
        if (em.get('mvhd_creation_utc_s') or 0) > 0:
            ex['mp4_creation_time:' + r['store']] += 1
        if em.get('location_atom'):
            ex['mp4_location:' + r['store']] += 1
    s['embedded_metadata'] = dict(ex)
    return s


EXTRACTORS = {
    'cache_file_metadata': extract_cache_file_metadata,
    'cache_file_claims': extract_cache_file_claims,
    'cache_tombstones': extract_cache_tombstones,
    'cache_misc': extract_cache_misc,
    'journal': extract_journal,
    'media_packages': extract_media_packages,
    'uploads': extract_uploads,
    'network_mapping': extract_network_mapping,
    'streaming_cache': extract_streaming_cache,
    'bloops': extract_bloops,
    'media_table': build_media_table,
}


def _short(d):
    o = {}
    for k, v in d.items():
        if isinstance(v, str) and len(v) > 90:
            v = v[:90] + '...'
        elif isinstance(v, list) and len(v) > 3:
            v = v[:3] + ['...(%d)' % len(v)]
        elif k in ('encryption_key_b64', 'encryption_iv_b64') and v:
            v = '<redacted %d chars>' % len(v)
        o[k] = v
    return o


if __name__ == '__main__':
    root = sys.argv[1] if len(sys.argv) > 1 else sys.exit('usage: python -m snapinsight.parsers.ext.<module> <com.snapchat.android folder>')
    csv_out = sys.argv[2] if len(sys.argv) > 2 else None
    for name, fn in EXTRACTORS.items():
        rows = fn(root)
        print('=' * 20, name, len(rows))
        for r in rows[:2]:
            print('  ', json.dumps(_short(r), default=str)[:900])
        if name == 'media_table':
            print('  summary:', json.dumps(summarize_media_table(rows), indent=1))
            if csv_out:
                write_media_csv(rows, csv_out)
                print('  media table written to', csv_out)
