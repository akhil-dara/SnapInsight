"""Calls (including entries recovered from the call log's WAL) and the analysis views, on synthetic data."""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_core import CONV, FRIEND, OWNER  # noqa: E402
from test_e2e import build_tree, tree_hash  # noqa: E402

from snapinsight import ingest, proto  # noqa: E402
from snapinsight.parsers import calls  # noqa: E402
from snapinsight.server.app import Api, dispatch  # noqa: E402


def vi(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def fld(num, wt, payload):
    return vi((num << 3) | wt) + (vi(len(payload)) + payload if wt == 2 else payload)


def call_payload(call_id, conv, start, end, direction, media, result):
    return (fld(1, 0, vi(start)) + fld(2, 0, vi(end)) + fld(3, 2, fld(1, 2, call_id.bytes)) + fld(4, 0, vi(direction))
            + fld(5, 0, vi(media)) + fld(6, 0, vi(result)) + fld(7, 2, fld(1, 2, conv.bytes)))


CALLS = [  # (id, start ms, seconds, direction, media, result, deleted before the copy was taken)
    (uuid.UUID(int=1), 1700000100000, 0, 1, 1, 2, True),      # incoming audio, missed, never joined
    (uuid.UUID(int=2), 1700000200000, 754, 2, 1, 1, True),    # outgoing audio, answered
    (uuid.UUID(int=3), 1700000300000, 21, 2, 2, 2, False),    # outgoing video, not answered, still in the live table
]


def add_call_log(evidence):
    d = os.path.join(evidence, "files", "valdi_cache", "sqlite", str(OWNER))
    os.makedirs(d)
    path = os.path.join(d, "CallLog.db")
    c = sqlite3.connect(path)
    c.execute("pragma journal_mode=wal")
    c.executescript("""create table CallLog(callId BLOB PRIMARY KEY NOT NULL, conversationId BLOB NOT NULL, startTime INTEGER NOT NULL,
                       viewed INTEGER NOT NULL DEFAULT 0, payload BLOB NOT NULL);
                       create table CallLogSyncToken(pk INTEGER PRIMARY KEY NOT NULL, syncToken BLOB NOT NULL, lastSyncTime INTEGER);""")
    c.execute("insert into CallLogSyncToken values(0, x'0102', 1700000999000)")
    for cid, start, secs, di, me, res, _gone in CALLS:
        c.execute("insert into CallLog values(?,?,?,?,?)", (cid.bytes, CONV.bytes, start, 1, call_payload(cid, CONV, start, start + secs * 1000, di, me, res)))
    c.commit()
    c.execute("pragma wal_checkpoint(TRUNCATE)")
    for cid, *_rest, gone in CALLS:
        if gone:
            c.execute("delete from CallLog where callId=?", (cid.bytes,))
    c.commit()
    # copy while the connection is open, the way an acquisition captures a database with its WAL
    snap = path + ".snap"
    for suf in ("", "-wal", "-shm"):
        if os.path.exists(path + suf):
            shutil.copyfile(path + suf, snap + suf)
    c.close()
    for suf in ("", "-wal", "-shm"):
        if os.path.exists(path + suf):
            os.remove(path + suf)
        if os.path.exists(snap + suf):
            os.rename(snap + suf, path + suf)


class Views(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.evidence = build_tree(cls.tmp)
        add_call_log(cls.evidence)
        cls.before = tree_hash(cls.evidence)
        cls.case_path = ingest.run(cls.evidence, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None)
        cls.db = sqlite3.connect(cls.case_path)
        cls.db.row_factory = sqlite3.Row
        cls.api = Api(cls.case_path)

    @classmethod
    def tearDownClass(cls):
        cls.api.prov.close()
        if cls.api._slim_keeper is not None:
            cls.api._slim_keeper.close()
        getattr(cls.api.local, "c", None) and cls.api.local.c.close()
        cls.db.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_call_payload_decoding(self):
        p = calls.decode_payload(call_payload(uuid.UUID(int=9), CONV, 1700000000000, 1700000060000, 1, 2, 1))
        self.assertEqual((p["direction"], p["media"], p["result"]), ("incoming", "video", "answered"))
        self.assertEqual((p["start_ts"], p["end_ts"], p["conv_id"]), (1700000000000, 1700000060000, str(CONV)))
        self.assertEqual(calls.decode_payload(None), {})
        self.assertEqual(calls.decode_payload(call_payload(uuid.UUID(int=9), CONV, 1, 2, 7, 1, 1))["direction"], "unknown (7)")

    def test_live_and_deleted_calls_are_both_reported(self):
        rows = {r["call_id"]: dict(r) for r in self.db.execute("select * from calls")}
        self.assertEqual(set(rows), {str(c[0]) for c in CALLS})
        for cid, start, secs, di, me, res, gone in CALLS:
            r = rows[str(cid)]
            self.assertEqual(r["status"], "deleted" if gone else "live", cid)
            self.assertEqual((r["start_ts"], r["duration_s"]), (start, secs))
            self.assertEqual((r["direction"], r["media"], r["result"]), (calls.DIRECTION[di], calls.MEDIA[me], calls.RESULT[res]))
            self.assertEqual((r["peer_id"], r["conv_id"], r["consistent"]), (str(FRIEND), str(CONV), 1))
        self.assertEqual(self.db.execute("select count(*) from events where kind='call'").fetchone()[0], 3)

    def test_deleted_call_traces_to_its_bytes(self):
        src = self.db.execute("select source from calls where status='deleted' limit 1").fetchone()[0]
        p = self.api.provenance({"src": src})
        self.assertEqual(p["kind"], "carved")
        with open(os.path.join(self.evidence, *p["byte_file"].split("/")), "rb") as fh:
            fh.seek(p["abs_offset"])
            self.assertIn(CONV.bytes, fh.read(200))

    def test_calls_api_and_person(self):
        d = self.api.calls({})
        self.assertEqual((d["totals"]["n"], d["totals"]["recovered"], d["totals"]["answered"]), (3, 2, 1))
        self.assertEqual(len(self.api.calls({"direction": "incoming"})["calls"]), 1)
        self.assertEqual(len(self.api.person({"id": str(FRIEND)})["calls"]), 3)
        self.assertEqual(d["sync"][0]["last_sync_ts"], 1700000999000)

    def test_lists_analytics_and_traces(self):
        rec = self.api.msglist({"view": "recovered"})
        self.assertEqual((rec["total"], rec["rows"][0]["text"]), (1, "this will be deleted"))
        self.assertEqual(self.api.msglist({"view": "all", "sender": str(FRIEND)})["total"], 2)
        self.assertEqual(self.api.msglist({"view": "texts", "q": "hello"})["total"], 1)
        self.assertEqual(self.api.msglist({"view": "no-such-view"})["view"], "saved")
        a = self.api.analytics({"tzmin": "330"})
        self.assertEqual((a["totals"]["n"], a["totals"]["rec"], sum(g["n"] for g in a["grid"])), (3, 1, 3))
        self.assertEqual(self.api.analytics({"uid": str(FRIEND)})["totals"]["n"], 3)
        t = self.api.traces({})
        self.assertEqual((t["recovered"]["total"], t["calls_recovered"]), (1, 2))
        self.assertEqual(t["numbering"]["pairs_out_of_order"], 0)
        o = self.api.overview({})
        self.assertEqual((o["extra"]["calls"], o["messages"]["deleted"]), (3, 1))

    def test_dispatch_never_serves_outside_the_case(self):
        for path, params in (("/file", {"rel": "../../secret"}), ("/remote", {"rel": "../case.snapinsight.db"}), ("/thumb", {"rel": "C:/Windows/win.ini"})):
            self.assertEqual(dispatch(self.api, "GET", path, params)[0], 404, path)
        self.assertEqual(dispatch(self.api, "POST", "/api/remote_fetch", {}, body=b"{}", token="wrong")[0], 403)
        code, _t, body, _h = dispatch(self.api, "POST", "/api/remote_fetch", {}, body=b'{"scope":"all"}', token=self.api.token)
        self.assertIn(b"must confirm", body)   # no acknowledgement, no network
        self.assertFalse(self.api._job.get("running"))

    def test_reports(self):
        from snapinsight.report import person_report, write_report
        out = write_report(self.case_path, os.path.join(self.tmp, "r.html"))
        with open(out, encoding="utf-8") as fh:
            html = fh.read()
        import re
        heads = re.findall(r"<h2 id='[a-z]+'>(\d+)\. ([^<]+)", html)
        self.assertEqual([int(n) for n, _ in heads], list(range(1, len(heads) + 1)), "sections are numbered in order")
        titles = [t for _, t in heads]
        for want in ("Calls", "Deleted content and traces", "Media recovered from Snapchat's servers", "Chain of custody"):
            self.assertIn(want, titles)
        self.assertIn("Not used in this case: the tool did not contact any server.", html)
        self.assertEqual(html.count("<span class=stamp>RECOVERED</span>") >= 3, True)   # 2 calls + 1 message
        person = person_report(self.case_path, str(FRIEND))
        for want in ("<h2>Identity</h2>", "<h2>Calls</h2>", "<h2>Conversations</h2>", "this will be deleted"):
            self.assertIn(want, person)
        code, ctype, body, extra = dispatch(self.api, "GET", "/person_report", {"id": str(FRIEND)})
        self.assertEqual((code, ctype.split(";")[0]), (200, "text/html"))
        self.assertIn("attachment", extra["Content-Disposition"])
        self.assertEqual(dispatch(self.api, "GET", "/person_report", {"id": "../../x"})[0], 404)

    def test_recovered_message_context(self):
        """A recovered message is set beside retention and comparable messages; no cause is asserted."""
        rec = self.api.q("select id from messages where recovery_status<>'live' limit 1")
        self.assertTrue(rec, "the fixture has a recovered message")
        m = self.api.message({"id": str(rec[0]["id"])})
        ctx = m["removal"]
        self.assertIn(ctx["verdict"], ("after_view", "expired", "saved", "unexplained"))
        self.assertEqual(set(ctx["same_class"]), {"live", "gone", "age"})
        self.assertIsInstance(m["also_in"], list)
        self.assertIsInstance(m["parts"], list)
        live = self.api.q("select id from messages where recovery_status='live' limit 1")
        self.assertNotIn("removal", self.api.message({"id": str(live[0]["id"])}))
        cal = self.api.calendar({"tzmin": "0"})
        self.assertTrue(cal["days"] and cal["first"] <= cal["last"])
        self.assertEqual(sum(v.get("messages", 0) for v in cal["days"].values()),
                         self.api.q("select count(*) n from messages where created_ts>946684800000")[0]["n"])

    def test_missing_part_is_correlated_across_conversations(self):
        """One recording sent to two chats as a bundle of two parts.  Chat B lost part 1 and its surviving part lost
        the bundle ID: the tool restores the ID from the media ID and shows part 1 from chat A's record."""
        import shutil
        import sqlite3
        work = os.path.join(self.tmp, "bundle_case")
        os.makedirs(work, exist_ok=True)
        db = os.path.join(work, "case.snapinsight.db")
        shutil.copy(self.case_path, db)
        c = sqlite3.connect(db)
        owner = c.execute("select value from meta where key='owner_user_id'").fetchone()[0]
        A, B, bundle = "aaaaaaaa-0000-4000-8000-000000000001", "bbbbbbbb-0000-4000-8000-000000000002", "cccccccc-0000-4000-8000-000000000003"
        rows = [(A, 501, 10, 0, bundle, "MEDIAPART0aaaaaaaaaaa", "live"), (A, 502, 11, 1, bundle, "MEDIAPART1bbbbbbbbbbb", "live"),
                (B, 503, 71, 1, None, "MEDIAPART1bbbbbbbbbbb", "deleted")]          # B: part 2 only, bundle ID lost, number 70 free
        for conv, cid, sid, idx, bid, mid, status in rows:
            cur = c.execute("""insert into messages(conv_id, client_message_id, server_message_id, sender_id, created_ts, kind, origin,
                               recovery_status, confidence, bundle_id, bundle_index, bundle_size, media_count, details, source)
                               values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (conv, cid, sid, owner, 1700000500000 + idx * 800, "snap", "live" if status == "live" else "freeblock-partial",
                             status, "high", bid, idx, 2, 1, "{}", "databases/arroyo.db:conversation_message:rowid=%d" % cid))
            c.execute("insert into message_media(message_id, idx, media_id, key_b64, iv_b64) values(?,?,?,?,?)", (cur.lastrowid, 0, mid, "a2V5", "aXY="))
            if conv == B:
                lone = cur.lastrowid
        c.commit()
        c.close()
        api = Api(db)
        try:
            m = api.message({"id": str(lone)})
            self.assertEqual(m["bundle_id_inferred"], bundle)
            self.assertEqual([p["bundle_index"] for p in m["parts"]], [1])
            pe = m["parts_elsewhere"]
            self.assertEqual([(x["bundle_index"], x["conversations"], x["media"][0]["media_id"]) for x in pe], [(0, 1, "MEDIAPART0aaaaaaaaaaa")])
            self.assertEqual((pe[0]["expected_number"], pe[0]["number_free"]), (70, True))
            self.assertEqual(m["bundle_order_stats"], (1, 1))
            chat = {r["id"]: r for r in api.messages({"conv": B})["messages"]}
            self.assertEqual(chat[lone]["bundle_key"], bundle)
            self.assertEqual(chat[lone]["parts_elsewhere"][0]["bundle_index"], 0)
            self.assertEqual(chat[lone]["sent_to"], 2)
            full = api.messages({"conv": A})["messages"]
            self.assertTrue(all("parts_elsewhere" not in r for r in full if r.get("bundle_key") == bundle))
        finally:
            api.prov.close()

    def test_export_package(self):
        """The HTML package: one page per conversation, media copied (not linked), every file in the manifest with a
        correct SHA-256, a custody entry, and nothing written into the evidence."""
        import hashlib
        import json as _json
        from snapinsight import export_package
        out = os.path.join(self.tmp, "exp")
        os.makedirs(out)
        res = export_package.build(self.case_path, out, tz_minutes=330, tz_label="test zone", make_zip=True)
        root = res["path"]
        for f in ("index.html", "people.html", "calls.html", "media.html", "integrity.html", "README.txt", "MANIFEST.sha256", "manifest.json", "assets/style.css", "assets/app.js"):
            self.assertTrue(os.path.isfile(os.path.join(root, f)), f)
        chats = os.listdir(os.path.join(root, "chats"))
        self.assertEqual(len(chats), res["conversations"])
        self.assertGreater(res["messages"], 0)
        lines = open(os.path.join(root, "MANIFEST.sha256"), encoding="utf-8").read().splitlines()
        self.assertEqual(len(lines), res["files"] - 2)
        for line in lines:
            digest, rel = line.split(" *", 1)
            with open(os.path.join(root, *rel.split("/")), "rb") as fh:
                self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), digest, rel)
        page = open(os.path.join(root, "chats", chats[0]), encoding="utf-8").read()
        self.assertIn("UTC+05:30", page)
        self.assertIn('class="rec-d"', page)                 # a forensic record under each message
        self.assertNotIn(os.path.abspath(self.evidence).replace(chr(92), '/'), page.replace(chr(92), '/'))             # media is never linked into the evidence
        self.assertTrue(os.path.isfile(res["zip"]))
        info = _json.load(open(os.path.join(root, "manifest.json"), encoding="utf-8"))
        self.assertEqual(info["timezone"]["written_as"], "UTC+05:30")
        c = sqlite3.connect(self.case_path)
        self.assertEqual(c.execute("select count(*) from custody where action='export-package'").fetchone()[0], 1)
        c.close()

    def test_new_account_of_a_removed_friend_is_suggested(self):
        """An account marked removed/deleted is linked to a later account with the same birthday and name stem;
        an unrelated account with the same birthday is not."""
        db = sqlite3.connect(self.case_path)
        rows = [("old-1", "samplename", "Sam Ple", 3, 1000, 5, 17), ("new-1", "samplename17", "Sam", 0, 10**12 + 5, 5, 17),
                ("decoy-1", "otherperson", "Other", 0, 10**12, 5, 17)]
        for uid, un, dn, lt, added, mo, dy in rows:
            db.execute("""insert into users(user_id, username, display_name, friend_link_type, added_ts, birthday, birthday_month, birthday_day)
                          values(?,?,?,?,?,?,?,?)""", (uid, un, dn, lt, added, "17 May", mo, dy))
        db.commit(); db.close()
        self.api._acl = None
        try:
            links = self.api.account_links()
            self.assertEqual([(x["old"], x["new"]) for x in links.get("old-1", [])], [("old-1", "new-1")])
            self.assertNotIn("decoy-1", links)
            self.assertEqual(links["old-1"][0]["basis"], "INFER")
            self.assertTrue(self.api._account_view("old-1")["removed"])
        finally:
            db = sqlite3.connect(self.case_path)
            db.execute("delete from users where user_id in ('old-1','new-1','decoy-1')"); db.commit(); db.close()
            self.api._acl = None

    def test_share_and_story_reply_decoding(self):
        """Shares name what they carry and never print media keys; story replies keep their text; links are listed."""
        from snapinsight.parsers import messaging
        def var(n):
            out = b""
            while True:
                b7 = n & 0x7F; n >>= 7
                out += bytes([b7 | (0x80 if n else 0)])
                if not n: return out
        def ld(num, payload): return var(num << 3 | 2) + var(len(payload)) + payload
        def vi(num, v): return var(num << 3) + var(v)
        import uuid as U
        author = U.UUID("11111111-2222-4333-8444-555555555555")
        story = ld(1, vi(1, 26) + ld(2, str(author).encode())) + ld(2, b"STORYSNAPID123")
        share24 = ld(24, ld(1, ld(1, author.bytes)) + ld(2, ld(5, ld(1, ld(1, ld(4, ld(1, b"S2V5S2V5S2V5S2V5S2V5S2V5S2V5S2V5S2V5S2V5S2U=")))))) + ld(3, story))
        msg = ld(4, vi(2, 3) + ld(4, ld(5, share24)))
        d = messaging.decode_message(msg, None)
        self.assertEqual(d["kind"], "share")
        self.assertEqual(d["details"]["share"]["type"], "story_snap")
        self.assertEqual(d["details"]["share"]["author"], str(author))
        self.assertNotIn("S2V5", d["summary"] or "")
        reply = ld(4, vi(2, 2) + ld(4, ld(7, ld(11, ld(1, "Nice one".encode())) + ld(19, story))))
        r = messaging.decode_message(reply, None)
        self.assertEqual((r["kind"], r["text"], r["details"]["share"]["poster"]), ("story_reply", "Nice one", str(author)))
        txt = ld(4, vi(2, 1) + ld(4, ld(2, ld(1, b"see https://example.org/a, ok"))))
        self.assertEqual(messaging.decode_message(txt, None)["details"]["links"], ["https://example.org/a"])

    def test_selfie_file_is_split_by_its_header(self):
        """A Cameos selfie file: 16-byte header (version, flags, offset, JPEG length), JPEG, landmarks, PNG mask."""
        import struct
        jpeg = b"\xff\xd8\xff\xe0" + b"j" * 200 + b"\xff\xd9"
        png = b"\x89PNG\r\n\x1a\n" + b"p" * 50 + b"IEND\xaeB`\x82"
        data = struct.pack("<IIII", 2, 0, 16, len(jpeg)) + jpeg + b"\x00" * 40 + png + b"tail"
        parts = Api._selfie_parts(data)
        self.assertEqual([(p["kind"], p["offset"], p["length"]) for p in parts], [("jpeg", 16, len(jpeg)), ("png", 16 + len(jpeg) + 40, len(png))])
        self.assertEqual(Api._selfie_parts(b"not a selfie file at all"), [])
        page = self.api.ai_bitmoji({})            # the synthetic case has no Cameos: the page still answers
        self.assertEqual((page["selfies"], page["cameos"]), ([], []))

    def test_evidence_untouched(self):
        self.assertEqual(tree_hash(self.evidence), self.before)


if __name__ == "__main__":
    unittest.main()
