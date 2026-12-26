"""How long a snap shows: the timer of a photo, its no-limit mark, and how a video plays.

Field meanings (a snap's payload 4.4.11.5.2, the app's model: isInfiniteDuration, timerOrDurationSeconds):
  field 8   the playing time in whole seconds: a photo's timer, a video's length
  field 6   an empty record, present instead of field 8: no time limit (a photo stays open, a video repeats)
  field 11  the length in milliseconds, on a video with a finite playing time
  field 5   1 when the media has sound.  It is 1 on every video with sound and on nothing else; it says nothing
            about repeating.
Whether the snap is a photo or a video is the type of its media reference, never a guess from these fields: the
media record's own duration slot (5.1.1.15) holds 10000 on many photos.  Where the same capture was also saved to
Memories, field 8 equals that record's duration, and field 6 goes with its is_infinite_duration."""
import importlib.util
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
_spec = importlib.util.spec_from_file_location("demo_case", os.path.join(os.path.dirname(HERE), "tools", "demo_case.py"))
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)
fv, fl = demo.fv, demo.fl

from snapinsight import ingest  # noqa: E402
from snapinsight.parsers import messaging  # noqa: E402
from snapinsight.server.app import Api  # noqa: E402

CONV, ME, THEM = "5f0d3c1e-8a52-4b7e-9c11-2d6f7a8b9c10", "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d", "9f8e7d6c-5b4a-4c3d-8e2f-1a0b9c8d7e6f"
DAY = 86_400_000
T = 1_727_100_060_000


def snap(playback=b"", video_ms=None, has_playback=True, created=T, media="image"):
    """A snap message whose one media reference is of type ``media`` (None: a reference without a type)."""
    slot = fl(1, fl(1, fv(15, video_ms))) if video_ms else b""
    inner = fl(1, fl(1, fl(19, fl(1, b"\x01" * 32) + fl(2, b"\x02" * 16)))) + fl(5, slot + (fl(2, playback) if has_playback else b""))
    kind = {"image": 2, "video": 3, "video_no_sound": 9}.get(media)
    refs = fl(5, fl(1, fl(3, fl(2, fl(2, b"GplLkRB0WSoPnFvLfLiaQ"))) + (fv(8, kind) if kind is not None else b"")))
    return fv(1, 9) + fl(4, fv(2, 0) + fl(4, fl(11, inner)) + refs) + fl(6, fv(1, created))


NO_LIMIT = fl(6, b"")


class Timer(unittest.TestCase):
    def shown(self, blob):
        return messaging.decode_message(blob, None)["details"].get("playback")

    def test_a_photo_with_a_timer_says_how_many_seconds(self):
        for seconds in (1, 3, 5, 10):
            self.assertEqual(self.shown(snap(fv(5, 0) + fv(8, seconds))),
                             {"kind": "photo", "seconds": seconds, "no_limit": False, "label": f"{seconds} s"})

    def test_a_photo_with_the_no_limit_mark_has_no_time_limit(self):
        self.assertEqual(self.shown(snap(fv(5, 0) + NO_LIMIT)), {"kind": "photo", "seconds": None, "no_limit": True, "label": "No limit"})
        self.assertTrue(self.shown(snap(NO_LIMIT))["no_limit"], "older records hold the mark alone")

    def test_a_photo_with_neither_is_given_no_reading(self):
        got = self.shown(snap(fv(5, 0)))
        self.assertEqual((got["seconds"], got["no_limit"], got["label"]), (None, False, None))
        self.assertIsNone(self.shown(snap(fv(5, 0) + fv(8, 0)))["label"], "zero seconds is not a timer")

    def test_a_video_with_the_no_limit_mark_repeats(self):
        got = self.shown(snap(fv(5, 1) + NO_LIMIT, video_ms=7000, media="video"))
        self.assertEqual((got["kind"], got["no_limit"], got["ms"], got["label"]), ("video", True, 7000, "Loops"))

    def test_a_video_with_a_playing_time_plays_once(self):
        got = self.shown(snap(fv(5, 1) + fv(8, 7) + fv(11, 6500), media="video"))
        self.assertEqual((got["kind"], got["no_limit"], got["seconds"], got["ms"], got["label"]), ("video", False, 7, 6500, "Plays once"))

    def test_sound_is_not_read_as_repeating(self):
        """Field 5 is 1 on every video with sound.  A silent video with the no-limit mark repeats; one with sound and a
        playing time does not."""
        self.assertEqual(self.shown(snap(fv(5, 0) + NO_LIMIT, video_ms=3000, media="video_no_sound"))["label"], "Loops")
        self.assertEqual(self.shown(snap(fv(5, 1) + fv(8, 3) + fv(11, 3000), media="video"))["label"], "Plays once")

    def test_a_photo_is_never_read_as_a_video(self):
        """The media record's duration slot holds 10000 on many photos.  It is not a video length."""
        dec = messaging.decode_message(snap(NO_LIMIT, video_ms=10000), None)
        self.assertEqual(dec["details"]["playback"], {"kind": "photo", "seconds": None, "no_limit": True, "label": "No limit"})
        self.assertNotIn("video_ms", dec["details"])

    def test_a_video_keeps_its_length(self):
        dec = messaging.decode_message(snap(fv(5, 1) + NO_LIMIT, video_ms=10000, media="video"), None)
        self.assertEqual(dec["details"]["video_ms"], 10000)

    def test_a_setting_nobody_has_decoded_is_not_given_a_meaning(self):
        got = self.shown(snap(fv(5, 1) + fl(7, b""), video_ms=4000, media="video"))
        self.assertEqual((got["kind"], got["no_limit"], got["label"]), ("video", False, None))

    def test_without_a_media_type_only_the_stored_values_are_told(self):
        got = self.shown(snap(fv(8, 5), media=None))
        self.assertEqual((got["kind"], got["seconds"], got["label"]), (None, 5, "5 s"))

    def test_a_snap_that_carries_no_playback_record_says_nothing(self):
        self.assertIsNone(self.shown(snap(has_playback=False)))

    def test_values_no_snap_can_have_are_not_shown_as_a_timer(self):
        self.assertIsNone(self.shown(snap(fv(5, 0) + fv(8, 4000)))["label"])


class Reactions(unittest.TestCase):
    def test_the_built_in_reaction_of_type_1_is_the_heart(self):
        self.assertEqual(messaging.reaction_label({"intention": 1, "emoji": None}), "Heart")
        self.assertEqual(messaging.reaction_label({"intention": 6, "emoji": None}), "Bitmoji reaction, type 6")
        self.assertEqual(messaging.reaction_label({"intention": None, "emoji": "\U0001F60B"}), "\U0001F60B")
        self.assertEqual(messaging.reaction_label({"intention": None, "emoji": None}), "Reaction")

    def test_a_decoded_reaction_carries_its_label(self):
        who = fl(1, fl(1, bytes(range(16))))
        blob = fv(1, 9) + fl(4, fv(2, 1) + fl(4, fl(2, fl(1, b"hello")))) + fl(6, fv(1, 1_727_100_060_000) + fl(14, who + fl(2, fv(1, 1)) + fv(3, 5)))
        r = messaging.decode_message(blob, None)["reactions"][0]
        self.assertEqual((r["intention"], r["emoji"], r["label"]), (1, None, "Heart"))
        self.assertEqual(r["glyph"], "\u2764", "a page can draw the heart; the stored value stays the type number")

    def test_a_built_in_reaction_nobody_has_named_gets_no_picture(self):
        who = fl(1, fl(1, bytes(range(16))))
        blob = fv(1, 9) + fl(4, fv(2, 1) + fl(4, fl(2, fl(1, b"hello")))) + fl(6, fv(1, 1_727_100_060_000) + fl(14, who + fl(2, fv(1, 4)) + fv(3, 5)))
        r = messaging.decode_message(blob, None)["reactions"][0]
        self.assertEqual((r["label"], r.get("glyph")), ("Bitmoji reaction, type 4", None), "a type is never guessed as an emoji")


class Exported(unittest.TestCase):
    """The HTML export says how a snap plays in the same words as the chat view."""

    def said(self, playback, kind="snap"):
        from snapinsight import export_package
        return export_package.playback_text({"kind": kind, "details": {"playback": playback}})

    def test_a_photo_says_its_timer_or_its_no_limit_mark(self):
        self.assertEqual(self.said({"kind": "photo", "seconds": 5, "no_limit": False, "label": "5 s"}), "5 s timer")
        self.assertEqual(self.said({"kind": "photo", "seconds": None, "no_limit": True, "label": "No limit"}), "no time limit")
        self.assertEqual(self.said({"kind": "photo", "seconds": None, "no_limit": False, "label": None}), "")

    def test_a_video_says_its_length_and_whether_it_repeats(self):
        self.assertEqual(self.said({"kind": "video", "seconds": None, "no_limit": True, "ms": 7000, "label": "Loops"}), "7 s, loops")
        self.assertEqual(self.said({"kind": "video", "seconds": 7, "no_limit": False, "ms": 6500, "label": "Plays once"}), "6.5 s, plays once")
        self.assertEqual(self.said({"kind": "video", "seconds": None, "no_limit": False, "ms": 4000, "label": None}), "4 s")

    def test_only_a_snap_has_a_playing_time(self):
        self.assertEqual(self.said({"kind": "photo", "seconds": 5, "no_limit": False, "label": "5 s"}, kind="media"), "")
        from snapinsight import export_package
        self.assertEqual(export_package.playback_text({"kind": "snap", "details": None}), "")


if __name__ == "__main__":
    unittest.main()
