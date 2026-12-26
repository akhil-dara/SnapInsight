"""Export package: a self-contained folder (or ZIP) of HTML pages that opens in any browser from disk.

    <name>/index.html            case and evidence banner, time-zone statement, filters, summary, contents
    <name>/chats/<n>_<slug>.html one page per conversation: bubbles as the owner saw them, who opened, saved and saw each
                                 message, recovered records marked with where they were found, and a forensic record
                                 (identifiers, both times, the exact source location, file hashes) under every message
    <name>/people.html           the people in the exported conversations, with pictures and relationship
    <name>/calls.html            the call log (live and recovered)
    <name>/media.html            every exported media item, who it came from and every conversation it was sent to
    <name>/integrity.html        how the export was made and how to check it
    <name>/media/...             copies of the media files (named by their SHA-256), never links into the evidence
    <name>/assets/               one style sheet and one small script (search inside a chat, picture viewer)
    <name>/MANIFEST.sha256       SHA-256 of every file in the package, in the format `sha256sum -c` reads
    <name>/manifest.json         the same, with the export settings and the case it came from
    <name>/README.txt            what this is and how to verify it

The evidence is only read.  The run is written to the case's custody log, with the hash of MANIFEST.sha256.
"""
from __future__ import annotations

import bisect
import contextlib
import datetime as dt
import hashlib
import html
import json
import os
import re
import shutil
import zipfile
from typing import Any, Callable, Dict, Iterable, List, Optional

from . import __version__
from .evidence import sniff

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
IMG = {"jpeg": ".jpg", "jpg": ".jpg", "png": ".png", "webp": ".webp", "gif": ".gif", "heic": ".heic"}
SAFE_EXT = {"jpeg": ".jpg", "png": ".png", "webp": ".webp", "gif": ".gif", "heic": ".heic", "mp4": ".mp4",
            "mp3": ".mp3", "ogg": ".ogg", "amr": ".amr", "webm": ".webm"}
VID = {"mp4": ".mp4"}


def esc(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def slug(s: str, n: int = 40) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", s or "").strip("_")
    return (s[:n] or "conversation").lower()


class Clock:
    """All times in one zone, always with the offset that was in force written next to them; UTC beside it in the record."""

    def __init__(self, zone=0, label: str = "UTC"):
        self.rules = [(0, int(zone or 0))] if not isinstance(zone, (list, tuple)) else sorted(zone)
        self.starts = [t for t, _m in self.rules]
        self.label = label
        self.used = set()

    def offset(self, ms) -> int:
        """Minutes east of UTC at that moment."""
        return self.rules[max(0, bisect.bisect_right(self.starts, ms) - 1)][1]

    @staticmethod
    def written(minutes: int) -> str:
        return "UTC" if not minutes else f"UTC{'+' if minutes > 0 else '-'}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"

    @property
    def suffix(self) -> str:
        """The offset in force, or each of them in a zone whose clocks changed over the messages exported."""
        used = self.used or {self.rules[-1][1]}
        return " and ".join(self.written(m) for m in sorted(used))

    def _d(self, ms):
        off = self.offset(ms)
        self.used.add(off)
        return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc) + dt.timedelta(minutes=off)

    def ok(self, ms) -> bool:
        return isinstance(ms, (int, float)) and 946684800000 <= ms <= 4102444800000

    def full(self, ms) -> str:
        if not self.ok(ms):
            return "—"
        d = self._d(ms)
        return f"{d.day:02d} {MONTHS[d.month - 1]} {d.year}, {d:%H:%M:%S} {self.written(self.offset(ms))}"

    def time(self, ms) -> str:
        return self._d(ms).strftime("%H:%M") if self.ok(ms) else ""

    def day(self, ms) -> str:
        if not self.ok(ms):
            return "Undated"
        d = self._d(ms)
        return f"{d:%A}, {d.day} {MONTHS[d.month - 1]} {d.year}"

    def date(self, ms) -> str:
        if not self.ok(ms):
            return "—"
        d = self._d(ms)
        return f"{d.day:02d} {MONTHS[d.month - 1]} {d.year}"

    @staticmethod
    def utc(ms) -> str:
        if not (isinstance(ms, (int, float)) and ms > 1e11):
            return ""
        return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def dur(sec) -> str:
    sec = int(round(sec or 0))
    if sec < 60:
        return f"{sec} s"
    if sec < 3600:
        return f"{round(sec / 60)} min"
    if sec < 86400:
        h, m = divmod(round(sec / 60), 60)
        return f"{h} h" + (f" {m} min" if m else "")
    d, rest = divmod(sec, 86400)
    return f"{d} day{'s' if d != 1 else ''}" + (f" {round(rest / 3600)} h" if rest >= 3600 else "")


def playback_text(m) -> str:
    """How a snap plays, in the words of the chat view: a photo's timer or its no-limit mark, a video's length and
    whether it repeats.  Empty where the record gives no reading."""
    p = (m.get("details") or {}).get("playback") if m.get("kind") == "snap" else None
    if not p:
        return ""
    if p.get("kind") == "video":
        length = f"{p['ms'] / 1000:.1f}".rstrip("0").rstrip(".") + " s" if p.get("ms") else ""
        how = "loops" if p.get("no_limit") else "plays once" if p.get("label") == "Plays once" else ""
        return ", ".join(x for x in (length, how) if x)
    if p.get("seconds"):
        return f"{p['seconds']} s timer"
    return "no time limit" if p.get("no_limit") else ""


KIND = {"text": "Chat", "snap": "Snap", "media": "Photo / video", "share": "Share", "sticker": "Sticker", "status": "Status",
        "notification_item": "Team Snapchat notification", "story_reply": "Story reply", "creative_tool_item": "Creative tool item",
        "voice_note": "Voice note", "ad": "Sponsored", "map_reaction": "Map reaction"}
ORIGIN = {"wal-frame": "write-ahead log", "freelist": "freelist page", "freeblock": "free space in a live page",
          "freeblock-partial": "free space, partly overwritten", "main-file": "older page image in the database file", "live": "live table"}


# --------------------------------------------------------------------------------------------------- package
class Package:
    def __init__(self, api, out_dir: str, clock: Clock, include_media: bool, progress: Callable[[str], None]):
        self.api, self.out, self.clock, self.include_media, self.say = api, out_dir, clock, include_media, progress
        self.media_dir = os.path.join(out_dir, "media")
        self.copied: Dict[str, Dict[str, Any]] = {}          # source path -> {"rel", "sha256", "size"}
        self.media_index: List[Dict[str, Any]] = []
        self.bytes_media = 0
        self.root = api.root or ""

    # ---- media ----------------------------------------------------------------------------------------
    def copy(self, src: Optional[str], kind_hint: str = "", sub: str = "") -> Optional[Dict[str, Any]]:
        """Copy one file into the package once, named by its SHA-256 (the source is only read)."""
        if not src or not self.include_media or not os.path.isfile(src):
            return None
        if src in self.copied:
            return self.copied[src]
        hsh = hashlib.sha256()
        with open(src, "rb") as fh:
            for ch in iter(lambda: fh.read(1 << 20), b""):
                hsh.update(ch)
        digest = hsh.hexdigest()
        with open(src, "rb") as fh:          # the extension comes from the file's own bytes, never from its name:
            kind = sniff(fh.read(64))        # an evidence file named *.html must not open as a page in the package
        ext = SAFE_EXT.get(kind, ".bin")
        rel = "media/" + (sub + "/" if sub else "") + digest[:16] + ext
        dst = os.path.join(self.out, *rel.split("/"))
        if not os.path.exists(dst):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
        info = {"rel": rel, "sha256": digest, "size": os.path.getsize(dst)}
        self.copied[src] = info
        self.bytes_media += info["size"]
        return info

    def evidence_file(self, rel: Optional[str]) -> Optional[str]:
        if not rel or not self.root:
            return None
        base = os.path.realpath(self.root)
        full = os.path.realpath(os.path.join(self.root, *rel.split("/")))       # links are resolved before the check
        return full if full.startswith(base + os.sep) and os.path.isfile(full) else None

    def remote_file(self, rel: Optional[str]) -> Optional[str]:
        return self.api.remote.safe_file(rel) if rel else None

    def media_html(self, md: Dict[str, Any], up: str, message: Dict[str, Any], conv_name: str, note: str = "") -> str:
        """One media item of a message: the cached file, else the copy recovered from the server, else a placeholder."""
        src, kind, origin = None, None, None
        if md.get("file_relpath"):
            src, kind, origin = self.evidence_file(md["file_relpath"]), md.get("file_type"), "on the device"
        r = md.get("remote") or {}
        overlay = None
        if not src and r.get("status") == "recovered":
            mem = r.get("members") or []
            if isinstance(mem, str):
                try:
                    mem = json.loads(mem)
                except ValueError:
                    mem = []
            m = next((x for x in mem if x.get("role") == "media"), None)
            ov = next((x for x in mem if x.get("role") == "overlay" and x.get("type") in ("png", "jpeg", "webp")), None)
            src = self.remote_file(m["path"] if m else r.get("path"))
            kind = (m or {}).get("type") or r.get("type")
            origin = "recovered from Snapchat's servers"
            if ov:
                overlay = self.copy(self.remote_file(ov["path"]), ov.get("type"))
        got = self.copy(src, kind or "") if src else None
        mid = md.get("media_id") or ""
        if not got:
            why = ("not exported (media was left out of this export)" if src and not self.include_media else
                   "no longer on Snapchat's servers" if r.get("status") == "not on server" else
                   "not on the device" + (" · media ID " + mid if mid else ""))
            return f'<div class="mph" title="{esc(mid)}"><span>{esc(why)}</span></div>'
        self.media_index.append({"rel": got["rel"], "sha256": got["sha256"], "size": got["size"], "kind": kind, "origin": origin,
                                 "media_id": mid, "conversation": conv_name, "message_id": message.get("id"),
                                 "sender": (message.get("sender") or {}).get("name"), "ts": message.get("created_ts"),
                                 "page": None, "anchor": f"m{message.get('id')}"})
        path = up + got["rel"]
        cap = f'<figcaption>{esc(origin)}{(" · " + esc(note)) if note else ""}</figcaption>'
        if kind in VID or got["rel"].endswith(".mp4"):
            return f'<figure class="med vid"><video controls preload="metadata" src="{esc(path)}"></video>{cap}</figure>'
        ov = f'<img class="ov" src="{esc(up + overlay["rel"])}" alt="">' if overlay else ""
        return (f'<figure class="med"><a class="zoom" href="{esc(path)}"><img loading="lazy" src="{esc(path)}" alt="Media of message {esc(message.get("id"))}">{ov}</a>{cap}</figure>')


# --------------------------------------------------------------------------------------------------- pages
def page(title: str, body: str, up: str = "", subtitle: str = "", head_extra: str = "") -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)} — SnapInsight export</title><link rel="stylesheet" href="{up}assets/style.css">{head_extra}</head>
<body><header class="top"><a class="brand" href="{up}index.html">SnapInsight export</a><span class="crumb">{esc(subtitle or title)}</span>
<nav><a href="{up}index.html">Contents</a><a href="{up}people.html">People</a><a href="{up}calls.html">Calls</a><a href="{up}media.html">Media</a><a href="{up}integrity.html">Integrity</a></nav></header>
<main>{body}</main><script src="{up}assets/app.js"></script></body></html>"""


def bundle_fold(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for m in rows:
        p = out[-1] if out else None
        head = (p.get("_parts") or [p])[0] if p else None
        same = (head and (m.get("bundle_size") or 0) > 1 and head.get("bundle_size") == m.get("bundle_size") and head.get("sender_id") == m.get("sender_id")
                and ((head.get("bundle_key") and m.get("bundle_key") and head["bundle_key"] == m["bundle_key"])
                     or (not (head.get("bundle_key") and m.get("bundle_key")) and abs((m.get("created_ts") or 0) - (head.get("created_ts") or 0)) < 15000))
                and not any(x.get("bundle_index") == m.get("bundle_index") for x in (p.get("_parts") or [p])))
        if same:
            parts = sorted((p.get("_parts") or [p]) + [m], key=lambda x: x.get("bundle_index") or 0)
            merged = dict(parts[0])
            merged["_parts"] = parts
            merged["media"] = [md for x in parts for md in (x.get("media") or [])]
            merged["is_saved"] = 1 if any(x.get("is_saved") for x in parts) else 0
            out[-1] = merged
        else:
            out.append(m)
    return out


def names(ws) -> str:
    n = [("the owner" if w.get("owner") else (w.get("name") or "unknown")) for w in ws or []]
    return ", ".join(n[:6]) + (f" and {len(n) - 6} more" if len(n) > 6 else "")


def message_html(pkg: Package, m: Dict[str, Any], owner: str, is_group: bool, conv_name: str) -> str:
    c, up = pkg.clock, "../"
    me = m.get("sender_id") == owner
    rec = m.get("recovery_status") != "live" or any(x.get("recovery_status") != "live" for x in m.get("_parts") or [])
    who = m.get("sender") or {}
    if m.get("kind") in ("status", "notification_item"):
        text = m.get("summary") or KIND.get(m.get("kind"), "Status")
        return (f'<div class="sys{" rec" if rec else ""}" id="m{m["id"]}"><span>{esc(("" if m.get("kind") == "notification_item" else (who.get("name") or "") + ": ") + text)}'
                f' · {esc(c.time(m.get("created_ts")))}</span>{" <b class=stamp>RECOVERED</b>" if rec else ""}{record_html(pkg, m)}</div>')
    out = [f'<div class="row{" me" if me else ""}" id="m{m["id"]}"><div class="bubble{" rec" if rec else ""}">']
    if is_group and not me:
        out.append(f'<div class="who">{esc(who.get("name") or "Unknown")}</div>')
    if m.get("quoted"):
        q = m["quoted"]
        out.append(f'<a class="quote" href="#m{esc(q.get("id"))}"><b>{esc(q.get("sender"))}</b> {esc(q.get("text"))}</a>')
    elif m.get("quoted_server_id"):
        out.append(f'<div class="quote">Reply to message #{esc(m["quoted_server_id"])} (not stored on the device)</div>')
    if m.get("kind") != "text":
        bs = m.get("bundle_size") or 0
        extra = " · " + playback_text(m) if playback_text(m) else ""
        if bs > 1:
            n = len(m.get("_parts") or [m])
            extra += f" · one recording in {bs} parts" + (f" · {n} stored for this chat" if n < bs else "")
        out.append(f'<div class="kind">{esc(KIND.get(m.get("kind"), m.get("kind")))}{esc(extra)}</div>')
    sh = (m.get("details") or {}).get("share") or {}
    if sh:
        nm = lambda w: esc((w or {}).get("name") or "unknown user")
        by = sh.get("author_who") or sh.get("poster_who")
        line = {"story_reply": f"Replied to a story by {nm(by)}", "story_snap": f"A snap from a story by {nm(by)}",
                "profile": f"Shared a profile: {nm(sh.get('user_who'))}",
                "map": "Shared from Snap Map" + (f" · {sh['lat']:.4f}, {sh['lon']:.4f}" if sh.get("lat") is not None else ""),
                "business": "Content from a public account. The phone keeps no copy of what it was."}.get(sh.get("type"), esc(sh.get("label") or "Shared item"))
        out.append(f'<div class="sharecard">{line}</div>')
    if m.get("text"):
        lab = '<span class="cap">Caption on the snap</span>' if m.get("kind") == "snap" else ""
        out.append(f'<div class="txt">{lab}{esc(m["text"])}</div>')
    elif m.get("summary") and m.get("kind") != "snap" and not sh:
        out.append(f'<div class="sub">{esc(m["summary"])}</div>')
    det = m.get("details") or {}
    chips = [f'<span class="chip">⌖ {esc(p.get("name"))}</span>' for p in det.get("place_stickers") or []]
    chips += [f'<span class="chip">Lens: {esc(l.get("name"))}</span>' for l in (det.get("lenses") or [])[:1] if l.get("name")]
    if chips:
        out.append('<div class="chips">' + "".join(chips) + "</div>")
    media = m.get("media") or []
    if media:
        out.append('<div class="meds">' + "".join(pkg.media_html(md, up, m, conv_name) for md in media) + "</div>")
    for pe in m.get("parts_elsewhere") or []:
        tiles = "".join(pkg.media_html(md, up, m, conv_name, note=f"part {pe['bundle_index'] + 1}, from another chat") for md in pe.get("media") or [])
        out.append(f'<div class="else">Part {pe["bundle_index"] + 1} of this recording has no record in this chat; it is the same recording '
                   f'sent at the same moment to {pe.get("conversations")} other chat(s), shown from one of those records.</div><div class="meds">{tiles}</div>')
    if m.get("reactions"):
        out.append('<div class="reacts">' + "".join(f'<span>{esc(r.get("emoji") or r.get("glyph") or r.get("label") or ("Bitmoji reaction, type " + str(r.get("intention"))))} {esc(((r.get("who") or {}).get("name") or "").split(" ")[0])}</span>' for r in m["reactions"]) + "</div>")
    for u in (m.get("details") or {}).get("links") or []:
        out.append(f'<div class="lnk">🔗 <span class="mono">{esc(u)}</span></div>')
    foot = []
    if rec:
        foot.append('<b class="stamp">RECOVERED</b>')
    foot.append(f'<span>sent {esc(c.time(m.get("created_ts")))}</span>')
    o = m.get("opened")
    if o:
        lag = f", {dur(o['lag_s'])} later" if (o.get("lag_s") or 0) >= 60 else ""
        by = {"owner": "opened", "them": "they opened"}.get(o.get("by"), "first opened")
        foot.append(f'<span class="op">· {by} {esc(c.time(o["ts"]) if c.day(o["ts"]) == c.day(m.get("created_ts")) else c.full(o["ts"]))}{lag}</span>')
    elif m.get("kind") in ("snap", "media") and m.get("recovery_status") == "live":
        foot.append(f'<span class="unop">· {"no open recorded" if me else "not opened"}</span>')
    out.append('<div class="foot">' + "".join(foot) + "</div>")
    ppl = []
    if (m.get("sent_to") or 0) > 1:
        ppl.append(f"Sent to <b>{m['sent_to']} conversations</b> at once")
    if m.get("saved_by_who"):
        ppl.append(f"Saved by <b>{esc(names(m['saved_by_who']))}</b>")
    elif m.get("is_saved"):
        ppl.append("Saved in chat (who saved it is not recorded)")
    if m.get("replayed_who"):
        ppl.append(f"Replayed by <b>{esc(names(m['replayed_who']))}</b>")
    seen = [w for w in m.get("seen_by_who") or [] if w.get("id") != m.get("sender_id")]
    if seen and is_group:
        ppl.append(f"Seen by <b>{esc(names(seen))}</b>")
    if ppl:
        out.append('<div class="ppl">' + "<br>".join(ppl) + "</div>")
    out.append(record_html(pkg, m))
    out.append("</div></div>")
    return "".join(out)


def record_html(pkg: Package, m: Dict[str, Any]) -> str:
    """The forensic record under each message: identifiers, both clocks, the exact source, media keys and hashes."""
    c = pkg.clock
    rows = []

    def row(k, v, mono=False):
        if v in (None, "", []):
            return
        rows.append(f'<dt>{esc(k)}</dt><dd{" class=mono" if mono else ""}>{esc(v)}</dd>')
    parts = m.get("_parts") or [m]
    for i, x in enumerate(parts):
        pre = f"Part {(x.get('bundle_index') or 0) + 1}: " if len(parts) > 1 else ""
        row(pre + "Created", f"{c.full(x.get('created_ts'))}  ({Clock.utc(x.get('created_ts'))}; stored as {x.get('created_ts')})")
        if (x.get("read_ts") or 0) > 0:
            row(pre + "First read", f"{c.full(x['read_ts'])}  ({Clock.utc(x['read_ts'])}; stored as {x['read_ts']})")
        row(pre + "Message numbers", f"server {x.get('server_message_id')} · client {x.get('client_message_id')} · record {x.get('id')}", True)
        row(pre + "State", f"{x.get('recovery_status')}" + (f" · found in {ORIGIN.get(x.get('origin'), x.get('origin'))} · confidence {x.get('confidence')}" if x.get("recovery_status") != "live" else ""))
        row(pre + "Source", x.get("source"), True)
    for md in m.get("media") or []:
        bits = [f"media ID {md.get('media_id')}"] if md.get("media_id") else []
        if md.get("file_relpath"):
            bits.append("cached file " + md["file_relpath"])
        info = pkg.copied.get(pkg.evidence_file(md.get("file_relpath")) or "")
        if info:
            bits.append("SHA-256 " + info["sha256"])
        if bits:
            row("Media", " · ".join(bits), True)
    row("Saved by (field 6.6)", names(m.get("saved_by_who")))
    row("Seen by (field 6.4)", names(m.get("seen_by_who")))
    return f'<details class="rec-d"><summary>record</summary><dl>{"".join(rows)}</dl></details>'


def conversation_page(pkg: Package, conv: Dict[str, Any], rows: List[Dict[str, Any]], owner: str, filters: str) -> str:
    c = pkg.clock
    is_group = conv.get("kind") == "Group" or len(conv.get("participants") or []) > 2
    name = conv.get("display") or "Conversation"
    parts = ", ".join((p.get("name") or "") + (f" (@{p['username']})" if p.get("username") else "") for p in conv.get("participants") or [] if not p.get("owner"))
    op = conv.get("opens") or {}
    rec = sum(1 for r in rows if r.get("recovery_status") != "live")
    body = [f'<section class="chathead"><h1>{esc(name)}</h1><p class="meta">{esc(conv.get("kind") or "")} · {esc(parts)} · '
            f'{len(rows)} messages in this export ({rec} recovered) · conversation {esc(conv.get("conv_id"))}</p>']
    facts = []
    if op.get("recv_snaps"):
        facts.append(f"The owner opened {op.get('recv_snaps_open', 0)} of {op['recv_snaps']} snaps received here"
                     + (f", usually {dur(op['recv_snaps_median_s'])} after they arrived" if op.get("recv_snaps_median_s") is not None else "")
                     + (f"; {op['recv_snaps_pending_live']} were never opened" if op.get("recv_snaps_pending_live") else "") + ".")
    if op.get("sent_snaps"):
        facts.append(f"The other side opened {op.get('sent_snaps_open', 0)} of {op['sent_snaps']} snaps the owner sent"
                     + (f", usually {dur(op['sent_snaps_median_s'])} after" if op.get("sent_snaps_median_s") is not None else "") + ".")
    if conv.get("streak_count"):
        facts.append(f"Streak at acquisition: {conv['streak_count']} days.")
    ret = conv.get("retention") or {}
    if ret.get("durations_s"):
        facts.append("Retention setting: " + " / ".join(dur(s) for s in ret["durations_s"]) + ".")
    if facts:
        body.append('<p class="facts">' + " ".join(esc(f) for f in facts) + "</p>")
    acc = conv.get("account") or {}
    if acc.get("removed") or acc.get("links"):
        lines = []
        if acc.get("removed"):
            lines.append("This account was removed from the owner's friends, or deleted. The phone does not say which. (PRIOR)")
        for ln in acc.get("links") or []:
            other = ln["new_who"] if acc.get("removed") else ln["old_who"]
            lines.append(f"Probably the same person {'now uses' if acc.get('removed') else 'as'} {other.get('name')} (@{other.get('username') or '?'}), "
                         f"{ln['strength']} match (INFER): " + "; ".join(ln["evidence"]) + ".")
        body.append('<div class="acct">' + "".join(f"<p>{esc(x)}</p>" for x in lines) + "</div>")
    body.append(f'<p class="tz">Times are shown in {esc(c.label)} ({esc(c.suffix)}). Each message’s record gives the UTC time and the exact source. {esc(filters)}</p>'
                '<div class="search"><input type="search" placeholder="Find in this conversation" aria-label="Find in this conversation"><span class="hits"></span>'
                '<button data-dir="-1" aria-label="Previous match">↑</button><button data-dir="1" aria-label="Next match">↓</button>'
                '<label><input type="checkbox" class="onlyrec"> Recovered only</label><label><input type="checkbox" class="showrec"> Open every record</label></div></section>')
    body.append('<section class="msgs">')
    last = None
    for m in bundle_fold(rows):
        d = c.day(m.get("created_ts"))
        if d != last:
            body.append(f'<div class="day"><span>{esc(d)}</span></div>')
            last = d
        body.append(message_html(pkg, m, owner, is_group, name))
    if not rows:
        body.append('<p class="empty">No message of this conversation falls within the export filters.</p>')
    body.append("</section>")
    return page(name, "".join(body), "../", "Conversation")


# --------------------------------------------------------------------------------------------------- build
def build(case_path: str, out_parent: str, conversations: Optional[Iterable[str]] = None, date_from: Optional[int] = None,
          date_to: Optional[int] = None, include_media: bool = True, include_recovered: bool = True, make_zip: bool = False,
          zone=0, tz_label: str = "UTC", examiner: str = "", progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    from .server.app import Api
    say = progress or (lambda s: None)
    api = Api(case_path)
    try:
        return _build(api, case_path, out_parent, conversations, date_from, date_to, include_media, include_recovered, make_zip,
                      zone, tz_label, examiner, say)
    finally:
        try:
            api.prov.close()
        except Exception:
            pass


def _build(api, case_path, out_parent, conversations, date_from, date_to, include_media, include_recovered, make_zip,
           zone, tz_label, examiner, say) -> Dict[str, Any]:
    clock = Clock(zone, tz_label)
    stamp = dt.datetime.now(dt.timezone.utc)
    name = "SnapInsight_export_" + stamp.strftime("%Y%m%d_%H%M%S")
    out = os.path.join(out_parent, name)
    os.makedirs(os.path.join(out, "chats"))
    os.makedirs(os.path.join(out, "assets"))
    pkg = Package(api, out, clock, include_media, say)
    ov = api.overview({})
    owner = api.owner
    all_convs = api.conversations({"filter": "all"})["conversations"]
    wanted = set(conversations or [])
    convs = [c for c in all_convs if (c["conv_id"] in wanted) if wanted] or ([] if wanted else [c for c in all_convs if c.get("message_count") or c.get("recovered_count")])
    filt = []
    if date_from or date_to:
        filt.append(f"Only messages from {clock.full(date_from) if date_from else 'the start'} to {clock.full(date_to) if date_to else 'the end'}.")
    if not include_recovered:
        filt.append("Recovered records are left out.")
    if not include_media:
        filt.append("Media files are not included.")
    filters = " ".join(filt)
    toc = []
    total_msgs = total_rec = 0
    for i, conv in enumerate(convs, 1):
        say(f"Conversation {i} of {len(convs)}: {conv.get('display')}")
        data = api.messages({"conv": conv["conv_id"]})
        rows = [r for r in data["messages"]
                if (not date_from or (r.get("created_ts") or 0) >= date_from) and (not date_to or (r.get("created_ts") or 0) <= date_to)
                and (include_recovered or r.get("recovery_status") == "live")]
        c = dict(data.get("conversation") or conv)
        c.setdefault("display", conv.get("display"))
        fname = f"chats/{i:03d}_{slug(conv.get('display') or conv['conv_id'])}.html"
        before = len(pkg.media_index)
        html_text = conversation_page(pkg, c, rows, owner, filters)
        for mi in pkg.media_index[before:]:
            mi["page"] = fname
        with open(os.path.join(out, *fname.split("/")), "w", encoding="utf-8") as fh:
            fh.write(html_text)
        rec = sum(1 for r in rows if r.get("recovery_status") != "live")
        total_msgs += len(rows)
        total_rec += rec
        toc.append({"file": fname, "name": conv.get("display"), "kind": conv.get("kind"), "n": len(rows), "rec": rec,
                    "media": sum(len(r.get("media") or []) for r in rows), "first": min((r["created_ts"] for r in rows if r.get("created_ts")), default=None),
                    "last": max((r["created_ts"] for r in rows if r.get("created_ts")), default=None), "unopened": conv.get("unopened") or 0,
                    "conv_id": conv["conv_id"]})
    say("People, calls and media pages")
    people_ids = set()
    for t in toc:
        for p in next((c for c in all_convs if c["conv_id"] == t["conv_id"]), {}).get("participants") or []:
            if p.get("id"):
                people_ids.add(p["id"])
    _write(out, "people.html", people_page(api, pkg, people_ids, owner))
    _write(out, "calls.html", calls_page(api, pkg, set(t["conv_id"] for t in toc), date_from, date_to))
    _write(out, "media.html", media_page(api, pkg))
    _write(out, "assets/style.css", STYLE)
    _write(out, "assets/app.js", SCRIPT)
    meta = ov.get("meta") or {}
    # Names, not paths: the package is shared, and the examiner's folders and user name stay on the examiner's machine.
    ev_path = (ov.get("archive") or {}).get("archive") or meta.get("evidence_root") or ""
    from .case import Case
    with contextlib.closing(Case(case_path)) as c:
        entries, head = c.custody_head()
    info = {"tool": "SnapInsight", "version": __version__, "exported_utc": stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "case": os.path.basename(os.path.dirname(os.path.abspath(case_path))),
            "evidence": os.path.basename(ev_path.rstrip("\\/")) or None, "evidence_seal_sha256": meta.get("evidence_seal_sha256"),
            "custody": {"entries": entries, "head_sha256": head,
                        "note": "the case's custody log as it stood when this package was written (the export entry follows it)"},
            "owner": ov.get("owner"), "timezone": {"label": tz_label, "written_as": clock.suffix},
            "filters": {"conversations": len(toc), "from": Clock.utc(date_from) if date_from else None, "to": Clock.utc(date_to) if date_to else None,
                        "include_media": include_media, "include_recovered": include_recovered}, "examiner": examiner,
            "counts": {"messages": total_msgs, "recovered": total_rec, "media_files": len(pkg.copied), "media_bytes": pkg.bytes_media}}
    _write(out, "index.html", index_page(pkg, toc, info, ov, filters))
    _write(out, "integrity.html", integrity_page(info))
    _write(out, "README.txt", README.format(**{"when": info["exported_utc"], "version": __version__, "seal": info["evidence_seal_sha256"] or "",
                                              "evidence": info["evidence"] or "", "tz": clock.suffix, "n": len(toc), "msgs": total_msgs, "rec": total_rec,
                                              "files": len(pkg.copied)}))
    say("Hashing every file")
    lines, files = [], []
    for dp, _, fn in os.walk(out):
        for f in sorted(fn):
            full = os.path.join(dp, f)
            rel = os.path.relpath(full, out).replace("\\", "/")
            if rel in ("MANIFEST.sha256", "manifest.json"):
                continue
            hsh = hashlib.sha256()
            with open(full, "rb") as fh:
                for ch in iter(lambda: fh.read(1 << 20), b""):
                    hsh.update(ch)
            files.append({"path": rel, "sha256": hsh.hexdigest(), "size": os.path.getsize(full)})
    files.sort(key=lambda x: x["path"])
    lines = [f"{x['sha256']} *{x['path']}" for x in files]
    _write(out, "MANIFEST.sha256", "\n".join(lines) + "\n")
    info["files"] = files
    _write(out, "manifest.json", json.dumps(info, indent=1, ensure_ascii=False))
    with open(os.path.join(out, "MANIFEST.sha256"), "rb") as fh:
        manifest_sha = hashlib.sha256(fh.read()).hexdigest()
    result = {"path": out, "files": len(files) + 2, "bytes": sum(x["size"] for x in files), "manifest_sha256": manifest_sha,
              "conversations": len(toc), "messages": total_msgs, "media": len(pkg.copied)}
    if make_zip:
        say("Writing the ZIP file")
        zpath = out + ".zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for dp, _, fn in os.walk(out):
                for f in fn:
                    full = os.path.join(dp, f)
                    z.write(full, os.path.join(name, os.path.relpath(full, out)))
        with open(zpath, "rb") as fh:
            zh = hashlib.sha256()
            for ch in iter(lambda: fh.read(1 << 20), b""):
                zh.update(ch)
        result.update(zip=zpath, zip_sha256=zh.hexdigest(), zip_bytes=os.path.getsize(zpath))
    from .case import Case
    case = Case(case_path)
    case.custody("export-package", {k: v for k, v in result.items() if k != "files"} | {"filters": info["filters"], "timezone": info["timezone"]})
    case.commit()
    case.close()
    say("Done")
    return result


def _write(out, rel, text):
    full = os.path.join(out, *rel.split("/"))
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def avatar(pkg: Package, w: Dict[str, Any], up: str = "") -> str:
    rel = w.get("avatar")
    got = pkg.copy(pkg.evidence_file(rel), "", "avatars") if rel else None
    initials = "".join(x[0] for x in (w.get("name") or "?").split()[:2]).upper()
    return f'<img class="av" src="{esc(up + got["rel"])}" alt="">' if got else f'<span class="av ini">{esc(initials)}</span>'


def index_page(pkg: Package, toc, info, ov, filters) -> str:
    c = pkg.clock
    owner = ov.get("owner") or {}
    rows = "".join(f'<tr><td><a href="{esc(t["file"])}">{esc(t["name"])}</a><div class="faint">{esc(t["kind"] or "")}</div></td>'
                   f'<td class="num">{t["n"]}</td><td class="num">{t["rec"] or ""}</td><td class="num">{t["media"] or ""}</td><td class="num">{t["unopened"] or ""}</td>'
                   f'<td class="nw">{esc(c.date(t["first"]))}</td><td class="nw">{esc(c.date(t["last"]))}</td></tr>' for t in toc)
    k = info["counts"]
    return page("Contents", f"""
<section class="banner"><h1>Snapchat evidence export</h1>
<dl class="kv"><dt>Account owner</dt><dd>{avatar(pkg, owner)}{esc(owner.get('name'))}{(' (@' + esc(owner.get('username')) + ')') if owner.get('username') else ''}</dd>
<dt>Evidence</dt><dd class="mono">{esc(info['evidence'])}</dd><dt>Evidence seal (SHA-256)</dt><dd class="mono">{esc(info['evidence_seal_sha256'])}</dd>
<dt>Exported</dt><dd>{esc(info['exported_utc'])} by SnapInsight {esc(info['version'])}{(' · examiner ' + esc(info['examiner'])) if info['examiner'] else ''}</dd>
<dt>Times in this export</dt><dd>{esc(c.label)}, written as {esc(c.suffix)}; every message record also gives UTC.</dd>
<dt>Filters</dt><dd>{esc(filters) or 'None: every message of the listed conversations, live and recovered.'}</dd></dl>
<p class="note">This folder is a copy for reading. The evidence was only read. <a href="integrity.html">How to check that nothing in this folder has changed</a>.</p></section>
<section class="stats"><div><b>{len(toc)}</b><span>conversations</span></div><div><b>{k['messages']}</b><span>messages</span></div>
<div><b class="tape">{k['recovered']}</b><span>recovered</span></div><div><b>{k['media_files']}</b><span>media files</span></div></section>
<h2>Conversations</h2><div class="tw"><table class="t sortable"><thead><tr><th>Conversation</th><th class="num">Messages</th><th class="num">Recovered</th><th class="num">Media</th>
<th class="num">Not opened</th><th>First</th><th>Last</th></tr></thead><tbody>{rows}</tbody></table></div>""", "", "Contents")


def people_page(api, pkg: Package, ids, owner) -> str:
    rows = []
    for uid in sorted(ids, key=lambda u: (api.who(u).get("name") or "").lower()):
        w = api.who(uid)
        u = api.q("select username, display_name, friend_status, added_ts, added_me_ts, birthday, streak_len from users where user_id=?", (uid,))
        u = u[0] if u else {}
        rows.append(f'<tr><td class="pc">{avatar(pkg, w)}<div><b>{esc(w.get("name"))}</b><div class="faint">@{esc(u.get("username") or "")}</div></div></td>'
                    f'<td>{esc(u.get("friend_status") or "")}</td><td class="nw">{esc(pkg.clock.date(u.get("added_ts")))}</td><td class="nw">{esc(pkg.clock.date(u.get("added_me_ts")))}</td>'
                    f'<td>{esc(u.get("birthday") or "")}</td><td class="num">{esc(u.get("streak_len") or "")}</td><td class="mono small">{esc(uid)}</td></tr>')
    return page("People", '<h1>People in the exported conversations</h1><div class="tw"><table class="t sortable"><thead><tr><th>Person</th><th>Relationship</th>'
                '<th>Owner added them</th><th>They added the owner</th><th>Birthday</th><th class="num">Streak</th><th>User ID</th></tr></thead><tbody>'
                + "".join(rows) + "</tbody></table></div>", "", "People")


def calls_page(api, pkg: Package, conv_ids, date_from, date_to) -> str:
    d = api.calls({"from": date_from or "", "to": date_to or ""})
    c = pkg.clock
    rows = []
    for x in d.get("calls") or []:
        if x.get("conv_id") and conv_ids and x["conv_id"] not in conv_ids:
            continue
        p = x.get("peer") or {}
        res = "Answered" if x.get("result") == "answered" else ("Not answered" if x.get("direction") == "outgoing" else "Missed")
        rows.append(f'<tr><td class="nw">{esc(c.full(x.get("start_ts")))}</td><td>{esc(p.get("name") or "")}</td><td>{esc(x.get("direction"))}</td><td>{esc(x.get("media"))}</td>'
                    f'<td>{res}</td><td class="num">{esc(dur(x.get("duration_s") or 0))}</td><td>{"<b class=stamp>RECOVERED</b>" if x.get("status") != "live" else "live"}</td>'
                    f'<td class="mono small">{esc(x.get("source"))}</td></tr>')
    body = ('<h1>Calls</h1><p class="note">Calls with the people in the exported conversations. Recovered calls were deleted from the app\'s call log and rebuilt from '
            'earlier copies of its pages; the source column gives the exact location.</p>' if rows else '<h1>Calls</h1><p class="empty">No call in this export.</p>')
    if rows:
        body += ('<div class="tw"><table class="t sortable"><thead><tr><th>Started</th><th>With</th><th>Direction</th><th>Type</th><th>Outcome</th><th class="num">Duration</th>'
                 '<th>State</th><th>Source</th></tr></thead><tbody>' + "".join(rows) + "</tbody></table></div>")
    return page("Calls", body, "", "Calls")


def media_page(api, pkg: Package) -> str:
    c = pkg.clock
    seen, tiles = set(), []
    bc = api._broadcast()
    for m in pkg.media_index:
        if m["rel"] in seen:
            continue
        seen.add(m["rel"])
        shared = bc.get(m.get("media_id"), 1)
        vid = m["rel"].endswith(".mp4")
        inner = f'<video preload="metadata" src="{esc(m["rel"])}" controls></video>' if vid else f'<a class="zoom" href="{esc(m["rel"])}"><img loading="lazy" src="{esc(m["rel"])}" alt=""></a>'
        tiles.append(f'<figure class="tile">{inner}<figcaption><a href="{esc(m["page"])}#{esc(m["anchor"])}">{esc(m.get("conversation"))}</a><br>'
                     f'{esc(m.get("sender") or "")} · {esc(c.date(m.get("ts")))}<br><span class="faint">{esc(m.get("origin"))}'
                     f'{(" · sent to " + str(shared) + " chats") if shared > 1 else ""}</span><br><span class="mono small">SHA-256 {esc(m["sha256"][:16])}…</span></figcaption></figure>')
    body = f'<h1>Media in this export</h1><p class="note">{len(tiles)} files. Each links to the message it belongs to. “Sent to N chats” means the same media ID is in N conversations of the case.</p>'
    return page("Media", body + ('<div class="gallery">' + "".join(tiles) + "</div>" if tiles else '<p class="empty">No media file in this export.</p>'), "", "Media")


def integrity_page(info) -> str:
    return page("Integrity", f"""<h1>Integrity of this export</h1>
<p>Every file in this folder is listed with its SHA-256 in <span class="mono">MANIFEST.sha256</span> (and in <span class="mono">manifest.json</span>).
The export was recorded in the case's custody log together with the SHA-256 of that manifest.</p>
<h2>Check it</h2>
<p>On Windows, in PowerShell, from this folder:</p>
<pre>Get-Content MANIFEST.sha256 | ForEach-Object {{ $h, $p = $_ -split ' \\*', 2; if ((Get-FileHash -Algorithm SHA256 $p).Hash.ToLower() -ne $h) {{ "CHANGED: $p" }} }}</pre>
<p>On Linux or macOS: <span class="mono">sha256sum -c MANIFEST.sha256</span></p>
<h2>How it was made</h2>
<dl class="kv"><dt>Tool</dt><dd>SnapInsight {esc(info['version'])}</dd><dt>Exported</dt><dd>{esc(info['exported_utc'])}</dd>
<dt>Evidence seal</dt><dd class="mono">{esc(info['evidence_seal_sha256'])}</dd><dt>Media</dt><dd>Copied from the evidence (or from media recovered from Snapchat's servers into the case), never linked to it; each file is named by its own SHA-256.</dd>
<dt>Recovered records</dt><dd>Marked RECOVERED. Each record gives where it was found (write-ahead log, freelist page, free space) and the exact file location.</dd>
<dt>Opened / not opened</dt><dd>From the read time and the seen-by list stored in each message.</dd></dl>""", "", "Integrity")


README = """SnapInsight export package
==========================

Open index.html in any web browser. Nothing here needs the internet or the SnapInsight program.

Exported         {when} (UTC) by SnapInsight {version}
Evidence         {evidence}
Evidence seal    {seal}
Times shown in   {tz}; each message record also gives UTC
Contents         {n} conversations, {msgs} messages ({rec} recovered), {files} media files

Check that nothing has changed: every file is listed with its SHA-256 in MANIFEST.sha256.
  Linux / macOS:  sha256sum -c MANIFEST.sha256
  Windows:        see integrity.html for a PowerShell command
"""

STYLE = r"""
:root{--ink:#1a1c21;--ink2:#4a505c;--ink3:#6b7180;--paper:#f5f6f8;--panel:#fff;--rule:#dfe2e8;--accent:#1d3d8f;--acc-soft:#e8edf9;--tape:#b83c12;--tape-soft:#fbe9df;--me:#e8edf9;--them:#fff;--mono:"Cascadia Mono",Consolas,"SFMono-Regular",Menlo,monospace}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}body{margin:0;font:14px/1.5 "Segoe UI",system-ui,-apple-system,Roboto,Arial,sans-serif;color:var(--ink);background:var(--paper)}
a{color:var(--accent)}h1{font-size:22px;margin:0 0 6px;letter-spacing:-.01em}h2{font-size:16px;margin:26px 0 10px}
.top{position:sticky;top:0;z-index:5;display:flex;gap:16px;align-items:center;padding:10px 22px;background:var(--panel);border-bottom:1px solid var(--rule)}
.top .brand{font-weight:700;text-decoration:none;color:var(--ink)}.top .crumb{color:var(--ink3)}.top nav{margin-left:auto;display:flex;gap:14px}.top nav a{text-decoration:none;color:var(--ink2)}
main{max-width:1280px;margin:0 auto;padding:22px 26px 60px}
.banner{background:var(--panel);border:1px solid var(--rule);border-radius:10px;padding:18px 20px}
.kv{display:grid;grid-template-columns:fit-content(34%) minmax(0,1fr);gap:6px 18px;margin:10px 0 0}.kv dt{color:var(--ink2)}.kv dd{margin:0;overflow-wrap:anywhere}
.mono{font-family:var(--mono);font-size:.92em}.small{font-size:11.5px}.faint{color:var(--ink3);font-size:12.5px}.note{color:var(--ink2);font-size:13px}.empty{color:var(--ink3)}
.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:14px 0}.stats div{background:var(--panel);border:1px solid var(--rule);border-radius:10px;padding:12px 14px}
.stats b{display:block;font-size:22px;font-variant-numeric:tabular-nums}.stats b.tape{color:var(--tape)}.stats span{color:var(--ink2);font-size:12.5px}
.tw{overflow-x:auto;background:var(--panel);border:1px solid var(--rule);border-radius:10px}
table.t{border-collapse:collapse;width:100%;font-size:13px}table.t th{text-align:left;background:#eceef2;color:var(--ink2);font-weight:600;padding:8px 10px;position:sticky;top:0;cursor:pointer;white-space:nowrap}
table.t td{padding:7px 10px;border-top:1px solid var(--rule);vertical-align:top;overflow-wrap:break-word}table.t tr:nth-child(even) td{background:#fafbfc}.num{text-align:right;font-variant-numeric:tabular-nums}.nw{white-space:nowrap}
.av{width:28px;height:28px;border-radius:50%;object-fit:cover;vertical-align:middle;margin-right:8px;background:#e2e5eb;display:inline-grid;place-items:center;font-size:11px;font-weight:700;color:var(--ink2)}
.pc{display:flex;align-items:center}
.stamp{font:700 10.5px var(--mono);letter-spacing:.04em;color:var(--tape);border:1.5px solid var(--tape);padding:0 4px;border-radius:3px;display:inline-block;transform:rotate(-2deg)}
/* conversation */
.chathead{position:sticky;top:45px;z-index:4;background:var(--paper);padding:8px 0 10px;border-bottom:1px solid var(--rule)}.chathead .meta{margin:0;color:var(--ink2);font-size:13px}
.facts{margin:6px 0;font-size:13px}.tz{margin:4px 0;color:var(--ink3);font-size:12px}
.search{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:6px}.search input[type=search]{height:30px;border:1px solid #c9ced8;border-radius:7px;padding:0 10px;width:260px;font:inherit}
.search select{height:30px;border:1px solid #c9ced8;border-radius:7px;font:inherit;max-width:260px}.search button{height:28px;border:1px solid #c9ced8;background:var(--panel);border-radius:6px;cursor:pointer}.search label{font-size:12.5px;color:var(--ink2)}.hits{font-size:12px;color:var(--ink3);min-width:70px}
.msgs{padding:10px 0}.day{text-align:center;margin:18px 0 8px}.day span{background:#e2e5eb;color:var(--ink2);font-size:12px;padding:3px 10px;border-radius:999px}
.row{display:flex;margin:6px 0}.row.me{justify-content:flex-end}
.bubble{max-width:min(620px,78%);background:var(--them);border:1px solid var(--rule);border-radius:12px;padding:8px 11px;box-shadow:0 1px 1px rgba(0,0,0,.04)}
.row.me .bubble{background:var(--me);border-color:#c9d4ee}
.bubble.rec{background:repeating-linear-gradient(135deg,var(--tape-soft) 0 10px,#fff4ee 10px 20px);border:1px dashed var(--tape)}
.who{font-weight:700;font-size:12.5px;color:var(--accent);margin-bottom:2px}.kind{font-size:12px;color:var(--ink3);font-weight:600}
.txt{white-space:pre-wrap;overflow-wrap:anywhere;font-size:14.5px}.txt .cap{display:block;font-size:11px;color:var(--ink3)}.sub{color:var(--ink2)}
.quote{display:block;border-left:0;background:rgba(0,0,0,.05);border-radius:6px;padding:4px 8px;margin-bottom:5px;font-size:12.5px;color:var(--ink2);text-decoration:none}
.meds{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}.med{margin:0;position:relative;width:200px}.med img,.med video{width:200px;max-height:360px;object-fit:cover;border-radius:8px;display:block;background:#0e0f12}
.med .ov{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;pointer-events:none}.med figcaption{font-size:11px;color:var(--ink3);margin-top:2px}
.mph{width:200px;min-height:72px;display:grid;place-items:center;text-align:center;border:1px dashed #c9ced8;border-radius:8px;color:var(--ink3);font-size:11.5px;padding:8px}
.else{font-size:11.5px;color:var(--ink2);border-top:1px dashed #c9ced8;margin-top:6px;padding-top:5px}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin-top:4px}.chip{font-size:11.5px;background:#eef0f4;border-radius:999px;padding:1px 8px;color:var(--ink2)}
.reacts{display:flex;gap:6px;flex-wrap:wrap;margin-top:4px;font-size:12px}
.foot{display:flex;gap:8px;justify-content:flex-end;align-items:center;font-size:11.5px;color:var(--ink3);margin-top:3px;flex-wrap:wrap}.foot .unop{color:#7a2e8e;font-weight:600}
.ppl{font-size:11.5px;color:var(--ink2);border-top:1px solid rgba(0,0,0,.08);margin-top:4px;padding-top:4px}
.sys{text-align:center;margin:8px auto;font-size:12.5px;color:var(--ink2);max-width:640px}.sys.rec span{color:var(--tape)}
.acct{border:1px solid var(--rule);border-radius:8px;padding:6px 12px;margin:8px 0;font-size:13px}.acct p{margin:4px 0}.sharecard{font-size:12.5px;color:var(--ink2);margin:2px 0 6px}.lnk{font-size:12px;word-break:break-all;margin-top:4px}.rec-d{margin-top:4px;font-size:11.5px}.rec-d summary{cursor:pointer;color:var(--ink3);list-style:none;display:inline}.rec-d summary::before{content:"▸ "}.rec-d[open] summary::before{content:"▾ "}
.rec-d dl{display:grid;grid-template-columns:fit-content(36%) minmax(0,1fr);gap:2px 10px;margin:6px 0 0;padding:8px;background:rgba(255,255,255,.7);border-radius:6px;text-align:left}
.rec-d dt{color:var(--ink3)}.rec-d dd{margin:0;overflow-wrap:anywhere}.sys .rec-d{display:block}
mark{background:#ffe58a;padding:0}mark.cur{background:#ffb347}
.hide{display:none!important}
/* media page */
.gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px}.tile{margin:0;background:var(--panel);border:1px solid var(--rule);border-radius:10px;overflow:hidden}
.tile img,.tile video{width:100%;height:220px;object-fit:cover;display:block;background:#0e0f12}.tile figcaption{padding:8px 10px;font-size:12px}
pre{background:#0e0f12;color:#e8e9ec;padding:12px;border-radius:8px;overflow-x:auto;font-size:12px;white-space:pre-wrap}
/* picture viewer */
.lb{position:fixed;inset:0;background:rgba(10,11,14,.92);display:grid;place-items:center;z-index:50;cursor:zoom-out}.lb img{max-width:94vw;max-height:92vh}
@media print{.top,.search,.lb{display:none!important}.chathead{position:static}body{background:#fff}main{max-width:none;padding:0}.bubble{box-shadow:none;break-inside:avoid}
 .rec-d{display:block}.rec-d dl{display:grid!important}.row,.sys,tr{break-inside:avoid}a{color:inherit;text-decoration:none}@page{size:A4;margin:14mm 12mm}}
"""

SCRIPT = r"""
(function(){
  // search inside a conversation: highlight, count, step through matches
  var box=document.querySelector('.search');
  if(box){
    var input=box.querySelector('input[type=search]'),hits=box.querySelector('.hits'),marks=[],cur=-1;
    var clear=function(){marks.forEach(function(m){var t=document.createTextNode(m.textContent);m.parentNode.replaceChild(t,m);t.parentNode.normalize();});marks=[];cur=-1;hits.textContent='';};
    var go=function(d){if(!marks.length)return;if(cur>=0)marks[cur].classList.remove('cur');cur=(cur+d+marks.length)%marks.length;marks[cur].classList.add('cur');
      var r=marks[cur].closest('.row,.sys');if(r){var det=r.querySelector('details');}marks[cur].scrollIntoView({block:'center'});hits.textContent=(cur+1)+' of '+marks.length;};
    var run=function(){clear();var q=input.value.trim().toLowerCase();if(q.length<2)return;
      var w=document.createTreeWalker(document.querySelector('.msgs'),NodeFilter.SHOW_TEXT,{acceptNode:function(n){return n.parentNode.closest('details:not([open])')||n.parentNode.closest('.hide')?NodeFilter.FILTER_REJECT:NodeFilter.FILTER_ACCEPT;}});
      var nodes=[];while(w.nextNode())nodes.push(w.currentNode);
      nodes.forEach(function(n){var t=n.nodeValue,l=t.toLowerCase(),i=l.indexOf(q);if(i<0)return;var f=document.createDocumentFragment(),last=0;
        while(i>=0){f.appendChild(document.createTextNode(t.slice(last,i)));var m=document.createElement('mark');m.textContent=t.slice(i,i+q.length);f.appendChild(m);marks.push(m);last=i+q.length;i=l.indexOf(q,last);}
        f.appendChild(document.createTextNode(t.slice(last)));n.parentNode.replaceChild(f,n);});
      hits.textContent=marks.length?marks.length+' found':'not found';if(marks.length)go(1);};
    var t=0;input.addEventListener('input',function(){clearTimeout(t);t=setTimeout(run,250);});
    input.addEventListener('keydown',function(e){if(e.key==='Enter'){e.preventDefault();go(e.shiftKey?-1:1);}if(e.key==='Escape'){input.value='';clear();}});
    box.querySelectorAll('button[data-dir]').forEach(function(b){b.addEventListener('click',function(){go(+b.dataset.dir);});});
    var onlyrec=box.querySelector('.onlyrec');if(onlyrec)onlyrec.addEventListener('change',function(){document.querySelectorAll('.msgs .row, .msgs .sys').forEach(function(r){var rec=r.querySelector('.bubble.rec')||r.classList.contains('rec');r.classList.toggle('hide',onlyrec.checked&&!rec);});});
    var showrec=box.querySelector('.showrec');if(showrec)showrec.addEventListener('change',function(){document.querySelectorAll('.rec-d').forEach(function(d){d.open=showrec.checked;});});
  }
  // jump to a day
  var days=[].slice.call(document.querySelectorAll('.msgs .day'));
  if(box&&days.length>1){var sel=document.createElement('select');sel.setAttribute('aria-label','Jump to a day');var o0=document.createElement('option');o0.textContent='Jump to a day ('+days.length+')';sel.appendChild(o0);
    days.forEach(function(d,i){d.id='day'+i;var o=document.createElement('option');o.value='day'+i;o.textContent=d.innerText.trim();sel.appendChild(o);});
    sel.addEventListener('change',function(){var t=document.getElementById(sel.value);if(t)t.scrollIntoView({block:'start'});window.scrollBy(0,-150);sel.selectedIndex=0;});box.insertBefore(sel,box.children[1]);}
  // picture viewer
  document.addEventListener('click',function(e){var a=e.target.closest('a.zoom');if(!a)return;e.preventDefault();var lb=document.createElement('div');lb.className='lb';var im=document.createElement('img');im.src=a.getAttribute('href');lb.appendChild(im);lb.addEventListener('click',function(){lb.remove();});document.body.appendChild(lb);});
  document.addEventListener('keydown',function(e){if(e.key==='Escape'){var lb=document.querySelector('.lb');if(lb)lb.remove();}});
  // sortable tables
  document.querySelectorAll('table.sortable th').forEach(function(th,i){th.addEventListener('click',function(){var tb=th.closest('table').tBodies[0],rows=[].slice.call(tb.rows),dir=th.dataset.dir==='asc'?-1:1;th.dataset.dir=dir===1?'asc':'desc';
    rows.sort(function(a,b){var x=a.cells[i].innerText.trim(),y=b.cells[i].innerText.trim(),nx=parseFloat(x.replace(/,/g,'')),ny=parseFloat(y.replace(/,/g,''));return (!isNaN(nx)&&!isNaN(ny)?nx-ny:x.localeCompare(y))*dir;});rows.forEach(function(r){tb.appendChild(r);});});});
  // open the message a link points at
  if(location.hash){var t=document.querySelector(location.hash);if(t){t.scrollIntoView({block:'center'});t.style.outline='2px solid #1d3d8f';}}
})();
"""
