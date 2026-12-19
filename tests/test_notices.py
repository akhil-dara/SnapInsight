"""Status notices (screen capture, save, delete, group created) and what a snap's own record carries
(caption, place sticker, lens).  Synthetic payloads only."""
import os
import sys
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_core import CONV, FRIEND, OWNER, fl, fv  # noqa: E402

from snapinsight import enums  # noqa: E402
from snapinsight.parsers.messaging import decode_message  # noqa: E402

THIRD = uuid.UUID("22222222-3333-4444-5555-666666666666")


def status(slot: int, body: bytes, content_type=6, sender=OWNER):
    return (fl(2, fl(1, sender.bytes)) + fl(3, fl(1, fl(1, fl(1, CONV.bytes))))
            + fl(4, fv(2, content_type) + fl(4, fl(8, fl(slot, body)))) + fl(6, fv(1, 1700000000000)))


def nest(path, payload: bytes) -> bytes:
    for n in reversed(path):
        payload = fl(n, payload)
    return payload


def snap(body: bytes):
    return fl(2, fl(1, FRIEND.bytes)) + fl(4, fv(2, 0) + fl(4, fl(11, body))) + fl(6, fv(1, 1700000000000))


class Notices(unittest.TestCase):
    def test_screenshot_notice(self):
        d = decode_message(status(1, fv(2, 0) + fv(3, 1) + fv(4, 1), content_type=10), str(OWNER))
        self.assertEqual(d["kind"], "status")
        self.assertEqual(d["details"]["status_type"], "SCREEN_CAPTURE")
        self.assertEqual(d["summary"], "Took a screenshot")
        self.assertEqual(d["details"]["capture"]["type"], "Screenshot")
        self.assertEqual(d["details"]["capture"]["fields"], {"f2": 0, "f3": 1, "f4": 1})
        # the tool does not claim to know what was captured
        self.assertIsNone(d["details"]["capture"]["target"])
        self.assertIn("friendship profile", d["details"]["capture"]["target_note"])

    def test_screen_record_notice(self):
        d = decode_message(status(1, fv(2, 1) + fv(3, 1), content_type=11), str(OWNER))
        self.assertEqual(d["summary"], "Screen recorded")
        self.assertEqual(d["details"]["capture"]["type"], "Screen recording")

    def test_saved_to_camera_roll(self):
        body = fl(1, fl(1, FRIEND.bytes)) + fv(2, 12345) + fl(3, fv(1, 1) + fv(2, 2)) + fl(3, fv(1, 2) + fv(2, 1))
        d = decode_message(status(7, body, content_type=9), str(OWNER))
        self.assertEqual(d["details"]["status_type"], "SAVE_TO_CAMERA_ROLL")
        self.assertEqual(d["summary"], "Saved to Camera Roll (3 items)")
        self.assertEqual(d["details"]["save"]["user"], str(FRIEND))
        self.assertEqual(d["details"]["save"]["counts"], [{"type": 1, "count": 2}, {"type": 2, "count": 1}])

    def test_deleted_a_chat(self):
        d = decode_message(status(5, fl(1, fl(1, OWNER.bytes)) + fv(2, 2)), str(OWNER))
        self.assertEqual(d["details"]["status_type"], "MESSAGE_ERASE")
        self.assertEqual(d["summary"], "Deleted a chat")
        self.assertEqual(d["details"]["user"], str(OWNER))

    def test_group_created(self):
        body = fl(1, fl(1, FRIEND.bytes)) + b"".join(fl(2, fl(1, u.bytes)) for u in (OWNER, FRIEND, THIRD))
        d = decode_message(status(6, body, sender=FRIEND), str(OWNER))
        self.assertEqual(d["details"]["status_type"], "GROUP_CHAT_CREATED")
        self.assertEqual(d["details"]["group_created"]["creator"], str(FRIEND))
        self.assertEqual(d["details"]["group_created"]["members"], [str(OWNER), str(FRIEND), str(THIRD)])
        self.assertEqual(d["summary"], "Group chat created (3 members listed)")

    def test_unknown_slot_stays_unknown(self):
        d = decode_message(status(33, fv(1, 1)), str(OWNER))
        self.assertEqual(d["details"]["status_type"], "STATUS_33")
        self.assertEqual(d["details"]["status_basis"], "INFER")

    def test_content_type_table(self):
        self.assertEqual(enums.CONTENT_TYPES[9][0], "STATUS_SAVE_TO_CAMERA_ROLL")
        self.assertEqual(enums.CONTENT_TYPES[10][0], "STATUS_CONVERSATION_CAPTURE_SCREENSHOT")
        self.assertEqual(enums.NATIVE_STATUS_ORDER[7], "ChangeConversationRetentionPolicy")   # slot 8, the proven anchor


class SnapRecord(unittest.TestCase):
    def test_caption_place_and_lens(self):
        body = (nest((5, 1, 2), fl(1, "see you at 6".encode()))
                + nest((5, 1, 4, 3, 2), fl(1, "see you at 6".encode()) + fl(6, b"Classic"))
                + nest((5, 1, 4, 3, 3, 1), fl(1, b"\x01" * 18) + fv(2, 3) + fl(3, "Example Cinema".encode()))
                + nest((11,), fv(1, 57716950937)))
        d = decode_message(snap(body), str(OWNER))
        self.assertEqual(d["kind"], "snap")
        self.assertEqual(d["details"]["captions"], ["see you at 6"])            # same text at two paths, kept once
        self.assertEqual(d["text"], "see you at 6")
        self.assertEqual(d["details"]["place_stickers"], [{"name": "Example Cinema", "place_ref": "01" * 18}])
        self.assertEqual(d["details"]["lens_ids"], ["57716950937"])
        self.assertIn("Example Cinema", d["summary"])

    def test_plain_snap_has_no_extras(self):
        d = decode_message(snap(nest((5, 1, 1, 4), fl(1, b"A" * 44))), str(OWNER))
        for k in ("captions", "place_stickers", "lens_ids"):
            self.assertNotIn(k, d["details"])
        self.assertFalse(d["text"])


if __name__ == "__main__":
    unittest.main()
