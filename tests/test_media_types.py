"""What each media item of a message is (photo, video, video without sound, voice note, GIF), and the link between a
sent snap and the Memory it was saved as (the two carry the same capture time to the millisecond).

Field meanings: the media type is field 8 of a media reference, numbered like the app's MediaReferenceType enum
(com/snapchat/client/messaging/MediaReferenceType: UNASSIGNED, OVERLAY, IMAGE, VIDEO, ASSET_BUNDLE, AUDIO,
ANIMATED_IMAGE, FONT, WEB_VIEW_CONTENT); 9 is a video without a sound track (DATA). The snap's capture time is
4.4.11.17.6 and its video length in ms 4.4.11.5.1.1.15 (DATA)."""
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
_spec = importlib.util.spec_from_file_location("demo_case", os.path.join(os.path.dirname(HERE), "tools", "demo_case.py"))
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)
fv, fl = demo.fv, demo.fl

from snapinsight.parsers import messaging  # noqa: E402

MID = demo.media_id("voice")
MID2 = demo.media_id("photo")
T_CAPTURE = 1_727_100_000_123


def ref(mid, code):
    item = fl(2, f"https://cf-st.sc-cdn.net/o/{mid}?bo=x".encode()) + fl(3, fl(2, fl(2, mid.encode())))
    if code is not None:
        item += fv(8, code)
    return fl(5, fl(1, item))


def message(content_type, payload, refs=b""):
    return fv(1, 77) + fl(4, fv(2, content_type) + fl(4, payload) + refs) + fl(6, fv(1, 1_727_100_060_000))


def snap_payload(capture=None, video_ms=None):
    k = fl(1, fl(1, fl(19, fl(1, b"\x01" * 32) + fl(2, b"\x02" * 16))))
    if video_ms is not None:
        k += fl(5, fl(1, fl(1, fv(15, video_ms))))
    if capture is not None:
        k += fl(17, fv(6, capture))
    return fl(11, k)


class MediaTypes(unittest.TestCase):
    def test_chat_media_that_is_audio_is_a_voice_note(self):
        dec = messaging.decode_message(message(2, fl(3, fl(3, b"")), ref(MID, 5)), None)
        self.assertEqual(dec["kind"], "voice_note")
        self.assertEqual(dec["media"][0]["media_type"], "audio")
        self.assertEqual(dec["summary"], "Voice note")

    def test_chat_media_photo_and_video(self):
        dec = messaging.decode_message(message(2, fl(3, fl(3, b"")), ref(MID2, 2) + ref(MID, 3)), None)
        self.assertEqual(dec["kind"], "media")
        self.assertEqual([m["media_type"] for m in dec["media"]], ["image", "video"])
        self.assertEqual(dec["summary"], "Photo and video")

    def test_snap_video_without_sound(self):
        dec = messaging.decode_message(message(0, snap_payload(), ref(MID, 9)), None)
        self.assertEqual(dec["kind"], "snap")
        self.assertEqual(dec["media"][0]["media_type"], "video_no_sound")

    def test_an_unknown_type_number_is_kept_as_a_number(self):
        dec = messaging.decode_message(message(2, fl(3, fl(3, b"")), ref(MID, 42)), None)
        self.assertEqual(dec["media"][0]["media_type"], "type 42")
        self.assertEqual(dec["kind"], "media")

    def test_a_reference_without_a_type_has_none(self):
        dec = messaging.decode_message(message(2, fl(3, fl(3, b"")), ref(MID, None)), None)
        self.assertIsNone(dec["media"][0]["media_type"])

    def test_snap_capture_time_and_video_length(self):
        dec = messaging.decode_message(message(0, snap_payload(T_CAPTURE, 12_345), ref(MID, 3)), None)
        self.assertEqual(dec["captured_ts"], T_CAPTURE)
        self.assertEqual(dec["details"]["video_ms"], 12_345)

    def test_an_impossible_capture_time_is_ignored(self):
        dec = messaging.decode_message(message(0, snap_payload(5, None), ref(MID, 2)), None)
        self.assertIsNone(dec.get("captured_ts"))


class RefreshExistingCase(unittest.TestCase):
    """A case made by an earlier version gets media types, voice notes and capture times without a new import."""

    def test_refresh_fills_the_new_fields(self):
        tmp = tempfile.mkdtemp()
        try:
            from snapinsight.case import Case
            c = Case(os.path.join(tmp, "case.snapinsight.db"))
            voice = message(2, fl(3, fl(3, b"")), ref(MID, 5))
            snap = message(0, snap_payload(T_CAPTURE, 8_000), ref(MID2, 3))
            for i, (raw, kind) in enumerate(((voice, "media"), (snap, "snap"))):
                cur = c.db.execute("insert into messages(conv_id, client_message_id, kind, raw, details) values('c', ?, ?, ?, '{}')", (i, kind, raw))
                c.db.execute("insert into message_media(message_id, idx, media_id) values(?, 0, ?)", (cur.lastrowid, MID))
            c.db.commit()
            messaging.refresh(c.db)
            rows = c.db.execute("select m.kind, mm.media_type, m.captured_ts, m.details from messages m join message_media mm on mm.message_id=m.id order by m.client_message_id").fetchall()
            self.assertEqual(rows[0][:3], ("voice_note", "audio", None))
            self.assertEqual(rows[1][:3], ("snap", "video", T_CAPTURE))
            self.assertEqual(json.loads(rows[1][3])["video_ms"], 8_000)
            c.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class SavedToMemories(unittest.TestCase):
    """A sent snap and a Memory with the same capture time are the same capture; parts of one recording are told apart
    by their length."""

    @classmethod
    def setUpClass(cls):
        from test_e2e import build_tree
        from snapinsight import ingest
        from snapinsight.case import Case
        cls.tmp = tempfile.mkdtemp()
        ev = build_tree(cls.tmp)
        cls.case_path = ingest.run(ev, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None)
        c = Case(cls.case_path)
        c.add_artifact("memories", "Memories", "Content", [
            {"snap_id": "mem-a", "media_type": 1, "duration": 10.0, "snap_capture_time": T_CAPTURE, "latitude": 40.7, "longitude": -74.0, "_source": "databases/memories.db:memories_snap:rowid=1"},
            {"snap_id": "mem-b", "media_type": 1, "duration": 4.2, "snap_capture_time": T_CAPTURE, "_source": "databases/memories.db:memories_snap:rowid=2"},
            {"snap_id": "mem-c", "media_type": 0, "duration": 0, "snap_capture_time": T_CAPTURE + 60_000, "_source": "databases/memories.db:memories_snap:rowid=3"}])
        cls.mid = c.db.execute("select id from messages where kind='snap' order by id limit 1").fetchone()[0]
        c.db.execute("update messages set captured_ts=?, details=json_set(coalesce(details,'{}'), '$.video_ms', 4200) where id=?", (T_CAPTURE, cls.mid))
        c.db.commit()
        c.close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def api(self):
        from snapinsight.server.app import Api
        return Api(self.case_path)

    def test_the_message_names_the_memory_with_the_same_capture(self):
        r = self.api().message({"id": self.mid})
        mems = r["memories"]
        self.assertEqual([m["snap_id"] for m in mems], ["mem-b", "mem-a"], "the part with the same length first")
        self.assertTrue(mems[0]["same_length"])
        self.assertFalse(mems[1]["same_length"])
        self.assertIn("memories.db", mems[0]["source"])

    def test_each_memory_lists_the_chats_it_was_sent_to(self):
        sends = self.api().memory_sends({})
        got = sends["by_capture"][str(T_CAPTURE)]
        self.assertEqual([s["message_id"] for s in got], [self.mid])
        self.assertNotIn(str(T_CAPTURE + 60_000), sends["by_capture"])


class ChatSettings(unittest.TestCase):
    """Pinned, cleared, muted and locked chats, now and in earlier copies of the chat's feed record."""

    @classmethod
    def setUpClass(cls):
        from test_e2e import build_tree
        from snapinsight import ingest
        cls.tmp = tempfile.mkdtemp()
        cls.case_path = ingest.run(build_tree(cls.tmp), os.path.join(cls.tmp, "case"), {}, logger=lambda m: None)
        db = sqlite3.connect(cls.case_path)
        cls.cid = db.execute("select conv_id from conversations limit 1").fetchone()[0]
        db.execute("update conversations set pinned_ts=?, extra=? where conv_id=?",
                   (1_727_000_000_000, json.dumps({"feed": {"clear_conversation_timestamp_ms": 1_726_000_000_000, "chat_notification_preference": 1,
                                                            "is_locked": 1}}), cls.cid))
        db.execute("insert into recovered(db,tbl,status,origin,location,confidence,rowid_,preview,data) values(?,?,?,?,?,?,?,?,?)",
                   ("databases/arroyo.db", "feed_entry", "superseded", "wal-stale", "WAL frame 9 (page 4, stale generation) cell@0x10", "high", 3, "",
                    json.dumps({"client_conversation_id": cls.cid, "pinned_timestamp_ms": 1, "display_timestamp": 1_725_000_000_000})))
        db.commit()
        db.close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_the_chat_says_what_its_feed_record_holds(self):
        from snapinsight.server.app import Api
        st = Api(self.case_path).messages({"conv": self.cid})["conversation"]["feed_state"]
        self.assertEqual(st["pinned"], {"value": 1_727_000_000_000, "is_time": True})
        self.assertEqual(st["cleared_ts"], 1_726_000_000_000)
        self.assertEqual(st["chat_notifications"], "SILENT")
        self.assertTrue(st["locked"])
        self.assertEqual(len(st["history"]), 1)
        h = st["history"][0]
        self.assertEqual((h["what"], h["value"], h["status"]), ("pinned", 1, "superseded"))
        self.assertIn("WAL frame 9", h["source"])

    def test_the_chat_list_marks_pinned_chats(self):
        from snapinsight.server.app import Api
        row = [c for c in Api(self.case_path).conversations({"filter": "all"})["conversations"] if c["conv_id"] == self.cid][0]
        self.assertTrue(row["pinned"])
