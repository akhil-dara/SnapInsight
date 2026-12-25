"""Text is text even when its bytes look like something else.

A protobuf field does not say whether it holds a word or a nested message, so the decoder has to judge.  A short word can be
valid protobuf by accident ("hi", "HAHA", "8888"), and emoji and many scripts contain invisible characters that Python does
not count as printable.  Neither may make a caption or a name disappear."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_core import FRIEND, OWNER, fl, fv  # noqa: E402

from snapinsight import case, proto  # noqa: E402
from snapinsight.parsers import messaging, profiles, recovery  # noqa: E402
from snapinsight.parsers.messaging import decode_message  # noqa: E402

ACCIDENTAL = ["hi", "HI", "HAHA", "Haha", "8888", "XOXO", "PAPA", "Money", "1+2=3"]
JOINED = ["\U0001F937\U0001F3FD\u200D\u2642\uFE0F",                       # a man shrugging: four code points and a joiner
          "love \u2764\uFE0F\u200D\U0001F525",                             # heart on fire
          "\U0001F3F4\U000E0067\U000E0062\U000E0065\U000E006E\U000E0067\U000E007F",      # the flag of England
          "\u0C15\u0C4D\u200C\u0C37", "\u0915\u094D\u200D\u0937",          # Telugu and Hindi with a joiner
          "10\u00A0km", "\u200Fשלום\u200E", "\U0001FAE9"]                  # a no-break space, direction marks, a recent emoji


def snap_with_caption(caption):
    return (fl(2, fl(1, FRIEND.bytes)) + fl(4, fl(4, fl(11, fl(5, fl(1, fl(2, fl(1, caption.encode()))))))) + fl(6, fv(1, 1700000001000)))


class Captions(unittest.TestCase):
    def test_a_caption_that_is_valid_protobuf_by_accident_is_shown(self):
        for s in ACCIDENTAL:
            with self.subTest(s):
                d = decode_message(snap_with_caption(s), str(OWNER))
                self.assertEqual((d["text"], d["details"].get("captions")), (s, [s]))

    def test_a_caption_with_invisible_joiners_is_shown_unchanged(self):
        for s in JOINED:
            with self.subTest(s.encode("unicode_escape")):
                self.assertEqual(decode_message(snap_with_caption(s), str(OWNER))["text"], s)

    def test_an_empty_caption_field_is_no_caption(self):
        d = decode_message(snap_with_caption(""), str(OWNER))
        self.assertEqual((d["text"], d["details"].get("captions")), (None, None))


def group_created(name):
    created = fl(1, fl(1, OWNER.bytes)) + fl(2, fl(1, OWNER.bytes)) + fl(2, fl(1, FRIEND.bytes)) + fl(3, name.encode())
    return fl(2, fl(1, OWNER.bytes)) + fl(4, fv(2, 6) + fl(4, fl(8, fl(6, created)))) + fl(6, fv(1, 1700000001000))


class GroupNames(unittest.TestCase):
    def test_the_name_given_to_a_new_group_is_kept(self):
        for name in ("Trip", "HAHA", JOINED[1]):
            with self.subTest(name):
                self.assertEqual(decode_message(group_created(name), str(OWNER))["details"]["group_created"]["name"], name)


class ExistingCases(unittest.TestCase):
    """A case made by an earlier version gets the text it lacks from "refresh", without a new import."""

    def test_refresh_adds_what_was_missing_and_changes_nothing_else(self):
        tmp = tempfile.mkdtemp()
        c = case.Case(os.path.join(tmp, "case.snapinsight.db"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self.addCleanup(c.close)
        old = [("snap", snap_with_caption("hi"), None, "{}"), ("snap", snap_with_caption(JOINED[0]), None, '{"lens_ids": ["7"]}'),
               ("snap", snap_with_caption("as before"), "as before", '{"captions": ["as before"]}'), ("snap", snap_with_caption(""), None, "{}"),
               ("status", group_created("HAHA"), None, '{"status_slot": 6, "group_created": {"members": 2}}')]
        for kind, raw, text, det in old:
            c.db.execute("insert into messages(conv_id, kind, raw, text, details) values('c', ?, ?, ?, ?)", (kind, raw, text, det))
        messaging.refresh(c.db)
        got = [(t, json.loads(d)) for t, d in c.db.execute("select text, details from messages order by id")]
        self.assertEqual([t for t, _ in got], ["hi", JOINED[0], "as before", None, None])
        self.assertEqual([d.get("captions") for _, d in got[:4]], [["hi"], [JOINED[0]], ["as before"], None])
        self.assertEqual(got[1][1]["lens_ids"], ["7"], "what was there stays")
        self.assertEqual(got[4][1]["group_created"]["name"], "HAHA")
        self.assertEqual(got[4][1]["status_slot"], 6)


class Readable(unittest.TestCase):
    def test_text_is_told_from_bytes(self):
        for s in JOINED + ["two\nlines", "tab\there", "plain"]:
            self.assertTrue(proto.readable(s), s.encode("unicode_escape"))
        for s in ("\x00", "a\x01b", "\x7f", "\x9b", "\uFFFF", "\U00050000"):
            self.assertFalse(proto.readable(s), s.encode("unicode_escape"))

    def test_every_page_shows_such_text_as_text(self):
        for s in JOINED:
            with self.subTest(s.encode("unicode_escape")):
                b = s.encode()
                self.assertEqual(proto.to_tree(proto.decode(fl(5, b)))[0].get("v"), s, "the raw protobuf panel")
                self.assertEqual(case.jdump({"x": b}), '{"x": "%s"}' % s, "a recovered row")
                self.assertEqual(profiles.render("displayName", b), (s, s), "a stored field of a person")
                self.assertEqual(recovery._short(b), s, "the preview of a recovered row")


if __name__ == "__main__":
    unittest.main()
