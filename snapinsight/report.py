"""Self-contained offline HTML report (one file, no external resources)."""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import os
import sqlite3
from typing import Optional

from . import __version__, enums, recovered_groups

CSS = """
:root{--paper:#f5f6f8;--ink:#1a1c21;--ink2:#474c57;--rule:#d8dce3;--accent:#1d3d8f;--tape:#b83c12;--tapes:#fbe9df;--me:#e3e9f6}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:14px/1.5 "Segoe UI",system-ui,sans-serif;font-variant-numeric:tabular-nums}
.wrap{max-width:1100px;margin:0 auto;padding:36px 32px 80px}h1{font-size:26px;margin:0 0 4px;letter-spacing:-.015em}h2{font-size:18px;margin:36px 0 10px;border-bottom:2px solid var(--ink);padding-bottom:4px}
h3{font-size:15px;margin:22px 0 6px}.muted{color:var(--ink2)}.mono{font-family:Consolas,"Cascadia Mono",monospace;font-size:.9em;overflow-wrap:anywhere}
table{border-collapse:collapse;width:100%;font-size:13px;background:#fff;margin:6px 0 14px}th,td{border:1px solid var(--rule);padding:5px 8px;text-align:left;vertical-align:top}th{background:#eceef2}
.kv{display:grid;grid-template-columns:max-content 1fr;gap:3px 16px;background:#fff;border:1px solid var(--rule);padding:12px 14px}.kv dt{color:var(--ink2)}.kv dd{margin:0;overflow-wrap:anywhere}
.m{border:1px solid var(--rule);background:#fff;border-radius:10px;padding:5px 9px;margin:4px 0;max-width:78%;page-break-inside:avoid}.me{margin-left:auto;background:var(--me)}
.rec{background:var(--tapes);border:1.5px dashed var(--tape)}.t{font-size:11.5px;color:var(--ink2)}.stamp{font:700 10px Consolas,monospace;color:var(--tape);border:1.5px solid var(--tape);padding:0 4px;border-radius:3px}
.sys{text-align:center;font-size:12.5px;color:var(--ink2);margin:6px 0}.toc a{color:var(--accent)}.note{border-left:3px solid var(--rule);padding:2px 10px;color:var(--ink2);font-size:13px}
@media print{.wrap{max-width:none;padding:0}h2{page-break-before:always}}
"""


SERVICE_LABEL = "Snapchat's own account"


def esc(v) -> str:
    return html.escape("" if v is None else str(v))


def ts(ms) -> str:
    if isinstance(ms, bool) or not isinstance(ms, (int, float)) or not 1e11 <= ms < 1e14:
        return ""                      # text, NaN, infinity and impossible dates from the evidence print blank
    try:
        return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (ValueError, OverflowError, OSError):
        return ""


def leaf(path) -> str:
    """The last component of a path from any system: reports name the evidence folder, never where it sat on a disk."""
    return str(path or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _utc(v) -> str:
    return str(v).replace("T", " ")[:19] + " UTC" if v else ""


def _acquisition(con, q, meta, case_path):
    """The case header, the acquisition facts and the verification state, as HTML lines (all from the case file)."""
    from .case import anchor_status_of, import_history_of, CUSTODY_ANCHOR
    from .evidence import coverage
    try:
        arch = json.loads(meta.get("evidence_source") or "null")
    except ValueError:
        arch = None
    hist = import_history_of(con)
    rows = []
    if meta.get("case_number"):
        rows.append(("Case number", esc(meta["case_number"]), False))
    if meta.get("examiner"):
        rows.append(("Examiner", esc(meta["examiner"]), False))
    rows.append(("Evidence folder", esc(leaf(meta.get("evidence_root"))), True))
    if arch:
        rows.append(("Source archive", esc(leaf(arch.get("archive"))), True))
        rows.append(("Archive SHA-256", esc(arch.get("sha256") or "not computed (not chosen at intake)"), True))
        rows.append(("Taken from the archive", f"<span class='mono'>{esc(arch.get('app_folder_in_archive'))}</span> · "
                     f"{int(arch.get('files_extracted') or 0):,} files, extracted into the case folder (the archive was only read)", False))
    rows.append(("Folder seal (SHA-256)", esc(meta.get("evidence_seal_sha256")), True))
    rows.append(("Files", esc(f"{int(meta['evidence_file_count']):,}") if str(meta.get("evidence_file_count") or "").isdigit() else "", True))
    rows.append(("Bytes", esc(f"{int(meta['evidence_total_bytes']):,}") if str(meta.get("evidence_total_bytes") or "").isdigit() else "", True))
    first, last = _utc(hist["first_ingested_utc"]), _utc(hist["last_processed_utc"])
    rows.append(("First ingested", esc(first + (f" · SnapInsight {hist['first_ingest_version']}" if hist["first_ingest_version"] else "")), True))
    rows.append(("Last processed", esc(last + (f" · SnapInsight {hist['last_processed_version']}" if hist["last_processed_version"] else "")
                                        + (f" · processed {hist['times_processed']} times" if hist["times_processed"] > 1 else "")), True))
    ver = q("select ts, detail from custody where action='verify' order by seq desc limit 1")
    anchor = anchor_status_of(con, os.path.join(os.path.dirname(os.path.abspath(case_path)), CUSTODY_ANCHOR))
    if ver:
        try:
            d = json.loads(ver[0]["detail"] or "{}")
        except ValueError:
            d = {}
        result = ("evidence identical to intake" if d.get("ok") else
                  "MISMATCH: evidence or case record differed from intake") if "ok" in d else "result not recorded"
        rows.append(("Verification", esc(f"{_utc(ver[0]['ts'])}: {result}"), False))
    else:
        rows.append(("Verification", "not run since intake (python snapinsight.py verify &lt;case&gt;)", False))
    rows.append(("Custody anchor", esc(f"{anchor['state']}: {anchor['sentence']}"), False))
    out = ["<dl class='kv'>"]
    for label, val, mono in rows:
        out.append(f"<dt>{label}</dt><dd{' class=mono' if mono else ''}>{val}</dd>")
    out.append("</dl>")
    cov = coverage(con)
    if cov:
        out.append("<h3>Coverage</h3><p class='note'>A file counts as parsed when a stage opened it for reading; "
                   "the rest were hashed and kept but not interpreted."
                   + ("" if any(c["parsed"] for c in cov) else
                      " No file is marked here because this case was processed before coverage was recorded; re-running the stages (--stages) fills it in.")
                   + "</p>"
                   "<table><tr><th>Category</th><th>Files</th><th>Parsed</th><th>Parsed by</th></tr>" +
                   "".join(f"<tr><td>{esc(c['category'])}</td><td>{c['files']:,}</td><td>{c['parsed']:,}</td>"
                           f"<td>{esc(', '.join(f'{k} ({v:,})' for k, v in sorted(c['stages'].items())))}</td></tr>" for c in cov) + "</table>")
    return out


def _saved_snaps(q, meta):
    """Memories and the My Eyes Only vault: what was found and where it stands.  No hash, key or passcode is printed,
    nor where in the list of candidates a passcode was found: the order of candidates is public, so that would give it away."""
    has = lambda t: bool(q("select 1 from sqlite_master where type='table' and name=?", (t,)))
    out = ["<h2 id='meo'>0. Memories and My Eyes Only</h2>"]
    if not has("a_memories"):
        return out + ["<p>No Memories database was read in this case.</p>"]
    m = q("""select count(*) n, sum(has_location in (1,'1')) located, sum(is_favorite in (1,'1')) fav,
                    sum(is_private in (1,'1') and has_deleted not in (1,'1')) private from a_memories""")[0]
    out.append(f"<table><tr><th>Item</th><th>Count</th></tr><tr><td>Saved snaps (Memories)</td><td>{m['n'] or 0:,}</td></tr>"
               f"<tr><td>With stored coordinates</td><td>{m['located'] or 0:,}</td></tr><tr><td>Marked as favourite</td><td>{m['fav'] or 0:,}</td></tr>"
               f"<tr><td>In My Eyes Only</td><td>{m['private'] or 0:,}</td></tr>")
    if has("memory_files"):
        f = q("select count(*) n, sum(snap_id is not null) linked from memory_files where role='media'")[0]
        out.append(f"<tr><td>Media files cached on the phone</td><td>{f['n'] or 0:,}, of which {f['linked'] or 0:,} tied to one record "
                   "by stored size, kind and picture size (an inference)</td></tr>")
    out.append("</table>")
    try:
        v = json.loads(meta.get("vault") or "{}")
    except ValueError:
        v = {}
    recs = q("select id, state, cost, copies, source, hashed_passcode, master_key, passcode, search from vault_records order by id") if has("vault_records") else []
    if not recs:
        return out + ["<h3>My Eyes Only</h3><p>Not set up on this phone: no vault record was found, in the database or in space it no longer uses.</p>"]
    out.append("<h3>My Eyes Only</h3><p class='note'>The vault's passcode guards the screen in the app. The master key is stored beside the passcode "
               "hash and is not wrapped by it, so the items are decrypted without the passcode. The passcode, the hash and the keys are kept "
               "in the case and shown in the program on request; they are not printed in this report.</p>"
               "<table><tr><th>Record</th><th>Where it stands</th><th>Passcode hash</th><th>Master key</th><th>Passcode</th></tr>")
    for r in recs:
        try:
            done = json.loads(r["search"] or "{}")
        except ValueError:
            done = {}
        if r["passcode"]:
            kind = "a four-digit passcode" if len(r["passcode"]) == 4 and r["passcode"].isdigit() else "a passphrase"
            pc = (f"Confirmed: {kind} given to the examiner fits the stored hash" if done.get("method") == "given to the examiner and checked"
                  else f"Found by trying {esc(done.get('method') or 'candidates')}: {kind}")
        elif done.get("outcome") == "not found":
            pc = f"Not found among {done.get('of') or 0:,} candidates ({esc(done.get('method') or 'search')})"
        elif done.get("outcome") == "stopped":
            pc = "Search stopped before it finished"
        else:
            pc = "Not searched"
        fp = hashlib.sha256(str(r["hashed_passcode"]).encode("utf-8")).hexdigest()[:12] if r["hashed_passcode"] else ""
        out.append(f"<tr><td>{r['id']} · {'in use' if r['state'] == 'live' else esc(r['state'])}</td><td class='mono'>{esc(r['source'])}"
                   + (f" (+{r['copies'] - 1} more)" if (r["copies"] or 1) > 1 else "") + "</td>"
                   f"<td>{'bcrypt, cost ' + str(r['cost']) + ', fingerprint ' + fp if fp else 'not recovered'}</td>"
                   f"<td>{'stored on the phone' if r['master_key'] else 'not recovered'}</td><td>{pc}</td></tr>")
    out.append("</table>")
    if v.get("wrapped"):
        out.append(f"<p>Item keys: {v.get('unwrapped', 0):,} of {v['wrapped']:,} unwrapped with the master key"
                   + (f"; {v.get('agree', 0):,} equal the copy the app kept in the clear" if v.get("agree") else "")
                   + (f"; <b>{v['differ']:,} differ</b>" if v.get("differ") else "") + ".</p>")
    return out


def write_report(case_path: str, out: Optional[str] = None, transcripts: bool = True) -> str:
    con = sqlite3.connect(f"file:{case_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    q = lambda s, a=(): [dict(r) for r in con.execute(s, a)]
    meta = {r["key"]: r["value"] for r in q("select key, value from meta")}
    owner = meta.get("owner_user_id")
    users = {r["user_id"]: r for r in q("select user_id, username, display_name from users")}
    name = lambda u: (users.get(u, {}).get("display_name") or users.get(u, {}).get("username") or (u or "?")[:8]) if u else "?"
    P = []
    w = P.append
    w(f"<!doctype html><html lang='en'><meta charset='utf-8'><title>SnapInsight report</title><style>{CSS}</style><div class='wrap'>")
    w(f"<h1>Snapchat for Android — forensic report</h1><div class='muted'>Generated {esc(dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC'))} by SnapInsight {esc(__version__)}</div>")
    w("<div class='toc'><h2>Contents</h2><ol><li><a href='#ev'>Evidence & integrity</a></li><li><a href='#acct'>Account owner</a></li>"
      "<li><a href='#sum'>Summary</a></li><li><a href='#conv'>Conversations</a></li><li><a href='#ppl'>People, relationships and groups</a></li><li><a href='#calls'>Calls</a></li><li><a href='#traces'>Deleted content and traces</a></li><li><a href='#meo'>Memories and My Eyes Only</a></li><li><a href='#srv'>Media recovered from Snapchat's servers</a></li><li><a href='#rec'>Recovered data</a></li>"
      "<li><a href='#art'>Artifact inventory</a></li><li><a href='#meth'>Method & interpretation basis</a></li>"
      + ("<li><a href='#tr'>Transcripts</a></li>" if transcripts else "") + "<li><a href='#cust'>Chain of custody</a></li></ol></div>")
    w("<h2 id='ev'>1. Evidence & integrity</h2>")
    for line in _acquisition(con, q, meta, case_path):
        w(line)
    w("<p class='note'>The seal is SHA-256 over the sorted list of “relative path ⇥ file SHA-256” lines for every file. "
      "Every file was hashed before parsing; databases were read only from private temporary copies, so the evidence was never written to.</p>")
    w("<h2 id='acct'>2. Account owner</h2><table><tr><th>Field</th><th>Value</th><th>Source</th></tr>")
    try:
        for r in q("select key, value, source from a_account_summary"):
            v = r["value"]
            if isinstance(v, int) or (isinstance(v, str) and v.isdigit() and len(v) == 13 and r["key"].endswith("_ms")):
                v = f"{v}  ({ts(int(v))})"
            w(f"<tr><td>{esc(r['key'])}</td><td class='mono'>{esc(v)}</td><td class='mono'>{esc(r['source'])}</td></tr>")
    except sqlite3.Error:
        pass
    w("</table>")
    s = q("""select count(*) n, sum(recovery_status='live') live, sum(recovery_status='deleted') del, sum(kind='snap') snaps,
             sum(kind='text') texts, min(created_ts) a, max(created_ts) b from messages""")[0]
    w("<h2 id='sum'>3. Summary</h2><table><tr><th>Item</th><th>Count</th></tr>")
    rec_rows, rec_groups = recovered_groups.arrange(q("select db, tbl, status, count(*) n from recovered group by 1,2,3"))
    for label, v in (("Messages in live database", s["live"]), ("Messages recovered from deleted space", s["del"]), ("Snaps", s["snaps"]),
                     ("Chat texts", s["texts"]), ("Conversations", q("select count(*) n from conversations")[0]["n"]),
                     ("Known users", q("select count(*) n from users")[0]["n"]), ("Media files indexed", q("select count(*) n from media_files")[0]["n"]),
                     ("Messages with media cached on device", q("select count(distinct message_id) n from message_media where file_relpath is not null")[0]["n"]),
                     *[(f"Rows recovered in other databases: {g['title'].lower()}", g["rows"]) for g in rec_groups]):
        w(f"<tr><td>{label}</td><td>{v or 0:,}</td></tr>")
    w(f"</table><p>Messages span {esc(ts(s['a']))} to {esc(ts(s['b']))}.</p>")
    # Snapchat's own two accounts sit in every friends table as friend links nobody made: counted on their own line.
    svc = list(enums.SERVICE_ACCOUNTS)
    in_svc = "user_id in (%s)" % ",".join("?" * len(svc))
    rel = q(f"""select case when {in_svc} then 'Snapchat''s own account' else friend_status end friend_status, count(*) n
                from users group by 1 order by 2 desc""", svc)
    w("<h3>Relationships</h3><table><tr><th>Relationship</th><th>Users</th></tr>" +
      "".join(f"<tr><td>{esc(r['friend_status'])}</td><td>{r['n']:,}</td></tr>" for r in rel) + "</table>")
    ann = os.path.join(os.path.dirname(os.path.abspath(case_path)), "annotations.db")
    if os.path.exists(ann):
        a = sqlite3.connect(f"file:{ann}?mode=ro", uri=True)
        tags = a.execute("select target_type, target_id, label, note, updated_utc from tags order by updated_utc").fetchall()
        a.close()
        if tags:
            w("<h3>Examiner-tagged items</h3><table><tr><th>Label</th><th>Message time</th><th>Sender</th><th>Content</th><th>Note</th><th>Source</th></tr>")
            for tt, tid, label, note, upd in tags:
                m = q("select sender_id, created_ts, text, summary, kind, source from messages where id=?", (int(tid),)) if tt == "message" else []
                m = m[0] if m else {}
                w(f"<tr><td>{esc(label)}</td><td>{ts(m.get('created_ts'))}</td><td>{esc(name(m.get('sender_id')))}</td>"
                  f"<td>{esc(m.get('text') or m.get('summary') or m.get('kind'))}</td><td>{esc(note)}</td><td class='mono'>{esc(m.get('source'))}</td></tr>")
            w("</table>")
    convs = q("""select conv_id, title, kind, participants, message_count, recovered_count, first_msg_ts, last_msg_ts, streak_count, last_expired_streak
                 from conversations where message_count>0 or recovered_count>0 order by message_count+recovered_count desc""")
    for c in convs:
        parts = json.loads(c["participants"] or "[]")
        c["display"] = c["title"] or ", ".join(name(u) for u in parts if u != owner) or c["conv_id"][:8]
    w("<h2 id='conv'>4. Conversations</h2><table><tr><th>Conversation</th><th>Type</th><th>Live</th><th>Recovered</th><th>First</th><th>Last</th><th>ID</th></tr>")
    for c in convs:
        w(f"<tr><td><a href='#c-{esc(c['conv_id'])}'>{esc(c['display'])}</a></td><td>{esc(c['kind'])}</td><td>{c['message_count']}</td>"
          f"<td>{c['recovered_count']}</td><td>{ts(c['first_msg_ts'])}</td><td>{ts(c['last_msg_ts'])}</td><td class='mono'>{esc(c['conv_id'])}</td></tr>")
    w("</table>")
    # ---- people, relationships, groups
    has = lambda t: bool(con.execute("select 1 from sqlite_master where name=?", (t,)).fetchone())
    ucols = {r[1] for r in con.execute("pragma table_info(users)")}
    w("<h2 id='ppl'>0. People, relationships and groups</h2><p class='note'>Users with a recorded relationship to the account owner "
      "(suggested and merely known users are left out; the tool lists them all). Mutual means both sides added each other. "
      "Snapchat's own accounts (Team Snapchat, My AI) are in every friends list with no added time on either side: nobody added anybody. "
      "Markers are values the app stored itself, such as “3+ mutual friends” as the reason someone was suggested. "
      "The phone does not store which friends are mutual. A birthday is month and day only: Snapchat stores no year for other users.</p>")
    marks = {}
    if has("user_facts"):
        for r in q("""select user_id, raw from user_facts where field in ('addSource','suggestionReason','friendmojiCategories')"""):
            marks.setdefault(r["user_id"], []).append(r["raw"])
    pics = {r["user_id"]: r["n"] for r in q("select user_id, count(*) n from user_pictures where on_disk=1 group by 1")} if has("user_pictures") else {}
    av = "avatar_relpath" if "avatar_relpath" in ucols else "null as avatar_relpath"
    ppl = q(f"""select user_id, username, display_name, friend_status, birthday, added_ts, added_me_ts, streak_len, best_friend, {av}, source
                from users where friend_status not in ('Suggested','Known user (no friend link)')
                order by is_owner desc, ({in_svc}) asc, (friend_status='Friend (mutual)') desc, coalesce(added_ts, added_me_ts, 0) desc""", svc)
    w("<table><tr><th>Name</th><th>Username</th><th>Relationship</th><th>Birthday</th><th>Owner added them</th><th>They added owner</th>"
      "<th>Markers stored by the app</th><th>Pictures on device</th><th>User ID / source</th></tr>")
    for u in ppl:
        w(f"<tr><td>{esc(u['display_name'] or '')}{' (best friend)' if u['best_friend'] else ''}</td><td>{esc(u['username'] or '')}</td>"
          f"<td>{esc(SERVICE_LABEL if u['user_id'] in enums.SERVICE_ACCOUNTS else u['friend_status'] or '')}</td><td>{esc(u['birthday'] or '')}</td><td>{ts(u['added_ts']) if u['added_ts'] else ''}</td>"
          f"<td>{ts(u['added_me_ts']) if u['added_me_ts'] else ''}</td><td>{esc('; '.join(marks.get(u['user_id'], [])))}</td>"
          f"<td>{pics.get(u['user_id'], '')}{('<div class=mono>' + esc(u['avatar_relpath']) + '</div>') if u['avatar_relpath'] else ''}</td>"
          f"<td class='mono'>{esc(u['user_id'])}<br>{esc(u['source'] or '')}</td></tr>")
    w("</table>")
    groups = [c for c in convs if c["kind"] == "Group" or len(json.loads(c["participants"] or "[]")) > 2]
    w("<h3>Group chats</h3>")
    if groups:
        w("<table><tr><th>Group</th><th>Members in the conversation record</th><th>Live</th><th>Recovered</th><th>ID</th></tr>")
        for g in groups:
            w(f"<tr><td><a href='#c-{esc(g['conv_id'])}'>{esc(g['display'])}</a></td><td>{esc(', '.join(name(u) for u in json.loads(g['participants'] or '[]')))}</td>"
              f"<td>{g['message_count']}</td><td>{g['recovered_count']}</td><td class='mono'>{esc(g['conv_id'])}</td></tr>")
        w("</table>")
    else:
        w("<p>No group chat is stored on this device.</p>")
    # ---- calls
    w("<h2 id='calls'>0. Calls</h2>")
    call_rows = q("select * from calls order by start_ts") if has("calls") else []
    if call_rows:
        w("<p class='note'>From the app's call log (CallLog.db). The app deletes entries after a retention period; entries marked RECOVERED "
          "were rebuilt from the log's write-ahead file. Direction and outcome are decoded from the entry's payload; "
          "audio/video rests on the order of the app's own enum.</p>"
          "<table><tr><th>Started</th><th>With</th><th>Direction</th><th>Type</th><th>Outcome</th><th>Seconds</th><th>State</th><th>Source</th></tr>")
        for c in call_rows:
            outcome = "answered" if c["result"] == "answered" else ("not answered" if c["direction"] == "outgoing" else "missed")
            w(f"<tr><td>{ts(c['start_ts'])}</td><td>{esc(name(c['peer_id']) if c['peer_id'] else 'conversation not on device')}</td><td>{esc(c['direction'])}</td>"
              f"<td>{esc(c['media'])}</td><td>{outcome}</td><td>{'' if c['duration_s'] is None else c['duration_s']}</td>"
              f"<td>{'<span class=stamp>RECOVERED</span>' if c['status'] != 'live' else 'live'}</td><td class='mono'>{esc(c['source'])}</td></tr>")
        w("</table>")
    else:
        w("<p>No call record was found, live or recovered.</p>")
    # ---- deleted content and traces
    w("<h2 id='traces'>0. Deleted content and traces</h2><p class='note'>Absence of a message is never proof that it did not exist. "
      "These are the marks that removed content left elsewhere in the evidence.</p>")
    gaps = q("""select conv_id, min(server_message_id) lo, max(server_message_id) hi, count(distinct server_message_id) have
                from messages where server_message_id>0 group by 1 having count(*)>1""")
    gaps = sorted(({**g, "missing": g["hi"] - g["lo"] + 1 - g["have"]} for g in gaps), key=lambda g: -g["missing"])
    gaps = [g for g in gaps if g["missing"] > 0]
    one = lambda sql, a=(): (con.execute(sql, a).fetchone() or [0])[0] or 0
    n_rec = one("select count(*) from messages where recovery_status<>'live'")
    n_dangling = one("""select count(*) from messages m where quoted_server_id>0 and not exists(
                        select 1 from messages x where x.conv_id=m.conv_id and x.server_message_id=m.quoted_server_id)""")
    n_calls_rec = sum(1 for c in call_rows if c["status"] != "live")
    n_ref_only = one("select count(*) from message_media where file_relpath is null")
    n_other = one("select count(*) from recovered")
    n_acct = next((g["rows"] for g in rec_groups if g["id"] == "account"), 0)
    n_missing = sum(g["missing"] for g in gaps)
    w("<table><tr><th>Trace</th><th>Count</th></tr>"
      f"<tr><td>Messages recovered from deleted database space</td><td>{n_rec:,}</td></tr>"
      f"<tr><td>Message numbers no longer stored (conversations number their messages in order; a jump marks messages that are gone)</td><td>{n_missing:,} across {len(gaps):,} conversations</td></tr>"
      f"<tr><td>Replies to a message that is not stored</td><td>{n_dangling:,}</td></tr>"
      f"<tr><td>Calls recovered from the call log</td><td>{n_calls_rec:,}</td></tr>"
      f"<tr><td>Media referenced by a message but not cached on the device</td><td>{n_ref_only:,}</td></tr>"
      f"<tr><td>Account-data rows recovered in other databases</td><td>{n_acct:,}</td></tr>"
      f"<tr><td>All rows recovered in other databases (with app state and downloaded content)</td><td>{n_other:,}</td></tr></table>")
    if gaps:
        convname = {c["conv_id"]: c["display"] for c in convs}
        w("<h3>Conversations with the most missing message numbers</h3><table><tr><th>Conversation</th><th>Stored</th><th>Numbers seen</th><th>Not stored</th></tr>" +
          "".join(f"<tr><td>{esc(convname.get(g['conv_id'], g['conv_id'][:8]))}</td><td>{g['have']:,}</td><td class='mono'>{g['lo']}–{g['hi']}</td><td>{g['missing']:,}</td></tr>" for g in gaps[:25]) + "</table>")
    for line in _saved_snaps(q, meta):
        w(line)
    # ---- media recovered from Snapchat's servers (only if the examiner ran that step)
    w("<h2 id='srv'>0. Media recovered from Snapchat's servers</h2>")
    rpath = os.path.join(os.path.dirname(os.path.abspath(case_path)), "remote.db")
    if os.path.exists(rpath):
        rc = sqlite3.connect(f"file:{rpath}?mode=ro", uri=True)
        rc.row_factory = sqlite3.Row
        rrows = [dict(r) for r in rc.execute("select * from remote_media order by fetched_utc")]
        rc.close()
        got = [r for r in rrows if r["status"] == "recovered"]
        # the same store holds message media and the stored objects of saved snaps; say which each one is
        saved = {r["object_id"]: r["is_private"] for r in q("select object_id, is_private from memory_media")} \
            if q("select 1 from sqlite_master where type='table' and name='memory_media'") else {}
        what = lambda mid: ("My Eyes Only" if saved[mid] else "Memories") if mid in saved else "Message media"
        w(f"<p class='note'>The examiner chose to contact Snapchat's content servers. {len(rrows):,} items were requested by plain download "
          f"(no account or token, no receipt); {len(got):,} were recovered and decrypted with the key stored in the evidence for each item. "
          "Files are in the case folder under remote_media. Each run is in the custody log.</p>"
          "<table><tr><th>Media ID</th><th>Of</th><th>Type</th><th>Bytes</th><th>SHA-256 (decrypted)</th><th>Server stored it</th><th>Fetched (UTC)</th><th>Address</th></tr>")
        for r in got:
            w(f"<tr><td class='mono'>{esc(r['media_id'])}</td><td>{what(r['media_id'])}</td><td>{esc(r['type'])}</td><td>{r['plain_size']:,}</td><td class='mono'>{esc(r['plain_sha256'])}</td>"
              f"<td>{esc(r['server_last_modified'])}</td><td>{esc(r['fetched_utc'])}</td><td>{esc(r['address_source'])}</td></tr>")
        w("</table>")
    else:
        w("<p>Not used in this case: the tool did not contact any server.</p>")
    w("<h2 id='rec'>5. Recovered data</h2><p class='note'>Recovered rows were rebuilt from SQLite space that no longer belongs to the live tables: "
      "earlier WAL frames (including frames from earlier WAL generations), freelist pages and free blocks. "
      "<b>deleted</b> = the row's key no longer exists in the live table; <b>superseded</b> = an older version of a row that still exists.</p>")
    w("<table><tr><th>Where found</th><th>Status</th><th>Message kind</th><th>Count</th></tr>" +
      "".join(f"<tr><td>{esc(r['origin'])}</td><td>{esc(r['recovery_status'])}</td><td>{esc(r['kind'])}</td><td>{r['n']:,}</td></tr>"
              for r in q("select origin, recovery_status, kind, count(*) n from messages where recovery_status<>'live' group by 1,2,3 order by 4 desc")) + "</table>")
    w("<h3>Recovered chat texts</h3><table><tr><th>Time</th><th>Conversation</th><th>Sender</th><th>Text</th><th>Location in evidence</th></tr>")
    cmap = {c["conv_id"]: c["display"] for c in convs}
    for r in q("select conv_id, sender_id, created_ts, text, source from messages where recovery_status<>'live' and text is not null order by created_ts"):
        w(f"<tr><td>{ts(r['created_ts'])}</td><td>{esc(cmap.get(r['conv_id'], r['conv_id'][:8]))}</td><td>{esc(name(r['sender_id']))}</td>"
          f"<td>{esc(r['text'])}</td><td class='mono'>{esc(r['source'])}</td></tr>")
    w("</table><h3>Other databases</h3><p class='note'>Tables are grouped by what they hold, account data first. Most recovered rows "
      "on a phone are content the app downloaded to offer and its own bookkeeping; they are counted here and say little about the person.</p>")
    for g in rec_groups:
        w(f"<h4>{esc(g['title'])}: {g['rows']:,} rows in {g['tables']:,} tables</h4><p class='muted'>{esc(g['note'])}</p>"
          "<table><tr><th>Database</th><th>Table</th><th>Status</th><th>Rows</th></tr>" +
          "".join(f"<tr><td class='mono'>{esc(r['db'])}</td><td>{esc(r['tbl'])}</td><td>{esc(r['status'])}</td><td>{r['n']:,}</td></tr>"
                  for r in rec_rows if r["group"] == g["id"]) + "</table>")
    w("<h2 id='art'>6. Artifact inventory</h2><table><tr><th>Artifact</th><th>Category</th><th>Rows</th><th>Basis</th><th>Source</th></tr>" +
      "".join(f"<tr><td>{esc(a['title'])}</td><td>{esc(a['category'])}</td><td>{a['rows']:,}</td><td>{esc(a['basis'])}</td><td class='mono'>{esc(a['source'])}</td></tr>"
              for a in q("select * from artifact_catalog order by category, title")) + "</table>")
    w("<h2 id='meth'>7. Method & interpretation basis</h2><p>Every decoded field carries one of five bases:</p><table>"
      "<tr><th>APK</th><td>Read from the decompiled Snapchat 14.36.1.0 app (unobfuscated djinni class).</td></tr>"
      "<tr><th>DATA</th><td>Established by comparison: the value agrees with an independent record of the same fact in Snapchat's own data (for example a column the database itself documents), or its content is unambiguous.</td></tr>"
      "<tr><th>PRIOR</th><td>Published by earlier research; not established independently.</td></tr>"
      "<tr><th>INFER</th><td>Best interpretation; treat with caution.</td></tr>"
      "<tr><th>SCHEMA</th><td>The meaning is the app's own database column name; nothing beyond the name is claimed.</td></tr></table>"
      "<p>Message <code>read_timestamp</code> is the time the message was first read by <i>any</i> participant, not necessarily the account owner.</p>")
    from .crosscheck import results_of
    compared = results_of(lambda k: json.loads(meta[k]) if k in meta else None)
    w("<h3>Decoding checked against Snapchat</h3>")
    if compared:
        w("<p>Snapchat keeps each message as one encoded block and, next to it, columns its own code filled from that block. SnapInsight decodes the "
          "block itself; the table compares its reading with Snapchat's, record by record, on the evidence of this case.</p>"
          "<table><tr><th>Question</th><th>Snapchat's own record of it</th><th>Compared</th><th>Agree</th><th>Differ</th></tr>")
        for g in compared:
            for c in g["checks"]:
                differ = f"{c['differ']:,}" + (f"<br><span class='mono'>{esc('; '.join(c['rows'][:10]))}</span>" if c["differ"] else "")
                w(f"<tr><td>{esc(g['title'])}: {esc(c['what'])}</td><td><span class='mono'>{esc(c['column'])}</span>" +
                  (f"<br><span class='muted'>{esc(c['meaning'])}</span>" if c["meaning"] else "") +
                  f"</td><td>{c['agree'] + c['differ']:,}" + (f"<br><span class='muted'>{c['only_column']:,} more stand only in the column</span>" if c["only_column"] else "") +
                  f"</td><td>{c['agree']:,}</td><td>{differ}</td></tr>")
        w("</table>")
    else:
        w("<p>This case was processed by a version that did not make this comparison yet.</p>")
    if transcripts:
        w("<h2 id='tr'>8. Transcripts</h2><p class='note'>Recovered messages are shown with a dashed outline and a RECOVERED stamp. Times are UTC.</p>")
        for c in convs:
            w(f"<h3 id='c-{esc(c['conv_id'])}'>{esc(c['display'])} <span class='muted mono'>{esc(c['conv_id'])}</span></h3>")
            for m in q("""select sender_id, created_ts, kind, text, summary, recovery_status, is_saved, media_count, source
                          from messages where conv_id=? order by created_ts""", (c["conv_id"],)):
                rec = m["recovery_status"] != "live"
                body = m["text"] or m["summary"] or (f"[{m['kind']}" + (f", {m['media_count']} media" if m["media_count"] else "") + "]")
                if m["kind"] in ("status", "notification_item"):
                    w(f"<div class='sys'>{esc(name(m['sender_id']))}: {esc(body)} · {ts(m['created_ts'])}{' <span class=stamp>RECOVERED</span>' if rec else ''}</div>")
                    continue
                cls = "m" + (" me" if m["sender_id"] == owner else "") + (" rec" if rec else "")
                w(f"<div class='{cls}'><div class='t'><b>{esc(name(m['sender_id']))}</b> · {ts(m['created_ts'])}"
                  f"{' · saved' if m['is_saved'] else ''}{' <span class=stamp>RECOVERED</span>' if rec else ''}</div>{esc(body)}</div>")
    w("<h2 id='cust'>9. Chain of custody</h2><table><tr><th>#</th><th>UTC</th><th>Action</th><th>Detail</th><th>Hash</th></tr>" +
      "".join(f"<tr><td>{r['seq']}</td><td class='mono'>{esc(r['ts'])}</td><td>{esc(r['action'])}</td><td class='mono'>{esc(r['detail'])}</td><td class='mono'>{esc(r['hash'][:16])}…</td></tr>"
              for r in q("select * from custody order by seq")) + "</table></div></html>")
    out = out or os.path.join(os.path.dirname(os.path.abspath(case_path)), "SnapInsight_report.html")
    with open(out, "w", encoding="utf-8") as fh:
        html = "".join(P)
        n = [0]

        def renum(m):  # number the sections in the order they appear
            n[0] += 1
            return f"{m.group(1)}{n[0]}. "
        import re
        fh.write(re.sub(r"(<h2 id='[a-z]+'>)\d+\. ", renum, html))
    con.close()
    return out


def person_report(case_path: str, uid: str) -> str:
    """One person as a self-contained HTML document (pictures embedded when they are on the device)."""
    import base64
    con = sqlite3.connect(f"file:{case_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    q = lambda s, a=(): [dict(r) for r in con.execute(s, a)]
    has = lambda t: bool(con.execute("select 1 from sqlite_master where name=?", (t,)).fetchone())
    meta = {r["key"]: r["value"] for r in q("select key, value from meta")}
    owner, root = meta.get("owner_user_id"), meta.get("evidence_root")
    users = {r["user_id"]: r for r in q("select user_id, username, display_name from users")}
    name = lambda u: (users.get(u, {}).get("display_name") or users.get(u, {}).get("username") or (u or "?")[:8]) if u else "?"
    u = (q("select * from users where user_id=?", (uid,)) or [{"user_id": uid}])[0]
    P = []
    w = P.append
    title = u.get("display_name") or u.get("username") or uid
    w(f"<!doctype html><html lang='en'><meta charset='utf-8'><title>{esc(title)} — SnapInsight person report</title><style>{CSS}"
      ".pics{display:flex;gap:10px;flex-wrap:wrap}.pics figure{margin:0;width:140px}.pics img{width:140px;height:140px;object-fit:cover;border:1px solid var(--rule);border-radius:8px;background:#fff}"
      ".pics figcaption{font-size:11.5px;color:var(--ink2)}</style><div class='wrap'>")
    w(f"<h1>{esc(title)}</h1><div class='muted'>Person report · generated {esc(dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC'))} by SnapInsight {esc(__version__)} "
      f"· evidence seal {esc((meta.get('evidence_seal_sha256') or '')[:16])}…</div>")
    w("<h2>Identity</h2><dl class='kv'>" + "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in (
        ("User ID", uid), ("Username", u.get("username")), ("Display name", u.get("display_name")), ("Relationship to the owner", u.get("friend_status")),
        ("Birthday (no year is stored)", u.get("birthday")), ("Owner added them", ts(u.get("added_ts"))), ("They added the owner", ts(u.get("added_me_ts"))),
        ("Source record", u.get("source"))) if v) + "</dl>")
    pics = q("select * from user_pictures where user_id=? order by on_disk desc, created_ts desc", (uid,)) if has("user_pictures") else []
    if pics:
        w("<h2>Pictures</h2><div class='pics'>")
        for pc in pics:
            if not (pc["on_disk"] and root and pc["relpath"]):
                continue
            full = os.path.join(root, *pc["relpath"].split("/"))
            try:
                if os.path.getsize(full) <= 600_000:
                    with open(full, "rb") as fh:
                        data = base64.b64encode(fh.read()).decode()
                    mime = {"jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif"}.get(pc["file_type"], "image/webp")
                    w(f"<figure><img alt='{esc(pc['kind'])}' src='data:{mime};base64,{data}'><figcaption>{esc(pc['kind'])}<br>cached {ts(pc['created_ts'])}<br><span class='mono'>{esc((pc['sha256'] or '')[:16])}…</span></figcaption></figure>")
            except OSError:
                pass
        w("</div><table><tr><th>Kind</th><th>On device</th><th>File</th><th>SHA-256</th><th>Why it is this person</th><th>Source</th></tr>" +
          "".join(f"<tr><td>{esc(pc['kind'])}</td><td>{'yes' if pc['on_disk'] else 'no (file gone)'}</td><td class='mono'>{esc(pc['relpath'])}</td><td class='mono'>{esc(pc['sha256'])}</td>"
                  f"<td>{esc(pc['link_basis'])}</td><td class='mono'>{esc(pc['source'])}</td></tr>" for pc in pics) + "</table>")
    convs = [c for c in q("select conv_id, title, kind, participants, message_count, recovered_count, first_msg_ts, last_msg_ts, source from conversations")
             if uid in json.loads(c["participants"] or "[]")]
    w("<h2>Conversations</h2>" + ("<table><tr><th>Conversation</th><th>Type</th><th>Live</th><th>Recovered</th><th>First</th><th>Latest</th><th>ID</th></tr>" +
      "".join(f"<tr><td>{esc(c['title'] or ', '.join(name(x) for x in json.loads(c['participants'] or '[]') if x != owner))}</td><td>{esc(c['kind'])}</td><td>{c['message_count']}</td>"
              f"<td>{c['recovered_count']}</td><td>{ts(c['first_msg_ts'])}</td><td>{ts(c['last_msg_ts'])}</td><td class='mono'>{esc(c['conv_id'])}</td></tr>" for c in convs) + "</table>"
      if convs else "<p>No conversation with this user is stored on the device.</p>"))
    calls = q("select * from calls where peer_id=? order by start_ts", (uid,)) if has("calls") else []
    if calls:
        w("<h2>Calls</h2><table><tr><th>Started</th><th>Direction</th><th>Type</th><th>Outcome</th><th>Seconds</th><th>State</th><th>Source</th></tr>" +
          "".join(f"<tr><td>{ts(c['start_ts'])}</td><td>{esc(c['direction'])}</td><td>{esc(c['media'])}</td><td>{esc(c['result'])}</td><td>{'' if c['duration_s'] is None else c['duration_s']}</td>"
                  f"<td>{'<span class=stamp>RECOVERED</span>' if c['status'] != 'live' else 'live'}</td><td class='mono'>{esc(c['source'])}</td></tr>" for c in calls) + "</table>")
    places = q("select ts, lat, lon, kind, source from locations where label like ? order by ts", (f"%{uid}%",))
    if places:
        w("<h2>Places attached to their snaps</h2><p class='note'>Where the snap was captured, not where the account owner was.</p><table><tr><th>Time</th><th>Latitude, longitude</th><th>Kind</th><th>Source</th></tr>" +
          "".join(f"<tr><td>{ts(p['ts'])}</td><td class='mono'>{p['lat']:.6f}, {p['lon']:.6f}</td><td>{esc(p['kind'])}</td><td class='mono'>{esc(p['source'])}</td></tr>" for p in places) + "</table>")
    facts = q("select grp, field, label, raw, display, basis, note, source from user_facts where user_id=? order by id", (uid,)) if has("user_facts") else []
    if facts:
        w("<h2>Every stored field</h2><table><tr><th>Group</th><th>Field</th><th>Value</th><th>Stored as</th><th>Basis</th><th>Source</th></tr>" +
          "".join(f"<tr><td>{esc(f['grp'])}</td><td>{esc(f['label'])}</td><td>{esc(f['display'])}</td><td class='mono'>{esc(f['raw'] if f['raw'] != f['display'] else '')}</td>"
                  f"<td>{esc(f['basis'])}</td><td class='mono'>{esc(f['source'])}</td></tr>" for f in facts) + "</table>")
    direct = [c["conv_id"] for c in convs if len(json.loads(c["participants"] or "[]")) <= 2]
    if direct:
        w("<h2>Messages in their direct conversation</h2><p class='note'>Recovered messages have a dashed outline and a RECOVERED stamp. Times are UTC.</p>")
        for m in q(f"""select sender_id, created_ts, kind, text, summary, is_saved, media_count, recovery_status, source from messages
                       where conv_id in ({','.join('?' * len(direct))}) order by created_ts, client_message_id""", direct):
            rec = m["recovery_status"] != "live"
            body = m["text"] or m["summary"] or (f"[{m['kind']}" + (f", {m['media_count']} media" if m["media_count"] else "") + "]")
            cls = "m" + (" me" if m["sender_id"] == owner else "") + (" rec" if rec else "")
            w(f"<div class='{cls}'><div class='t'><b>{esc(name(m['sender_id']))}</b> · {ts(m['created_ts'])}{' · saved' if m['is_saved'] else ''}"
              f"{' <span class=stamp>RECOVERED</span>' if rec else ''}</div>{esc(body)}<div class='t mono'>{esc(m['source'])}</div></div>")
    w("</div></html>")
    con.close()
    return "".join(P)
