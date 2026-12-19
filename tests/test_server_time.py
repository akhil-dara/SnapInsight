"""What the server's Last-Modified says about a message, measured on the reference dataset (1,343 messages):
most uploads land seconds before the message's own time (median 12 s before, 90 % between 46 s before and 1 s
after), and saved media on Snapchat's Google-hosted storage is rewritten about three months later."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight.remote import server_time_reading  # noqa: E402

SENT = 1_714_211_894_000          # message time on the phone, ms (Sat, 27 Apr 2024 09:58:14 UTC)


class Reading(unittest.TestCase):
    def test_an_upload_seconds_before_the_message_confirms_the_phone_clock(self):
        r = server_time_reading("Sat, 27 Apr 2024 09:58:02 GMT", SENT, saved=False)
        self.assertEqual(r["kind"], "upload")
        self.assertEqual(r["delta_s"], -12)
        self.assertIn("12 s before", r["text"])
        self.assertIn("independent of the phone", r["text"])

    def test_an_upload_long_before_means_made_earlier_and_sent_later(self):
        r = server_time_reading("Sat, 27 Apr 2024 07:00:00 GMT", SENT, saved=False)
        self.assertEqual(r["kind"], "earlier")
        self.assertIn("before the message", r["text"])

    def test_saved_media_rewritten_months_later_is_not_the_upload_time(self):
        r = server_time_reading("Mon, 29 Jul 2024 10:00:00 GMT", SENT, saved=True)
        self.assertEqual(r["kind"], "rewritten")
        self.assertIn("not the upload time", r["text"])

    def test_a_server_time_after_an_unsaved_message_flags_the_clock(self):
        r = server_time_reading("Sat, 27 Apr 2024 11:00:00 GMT", SENT, saved=False)
        self.assertEqual(r["kind"], "after")
        self.assertIn("clock", r["text"])

    def test_missing_or_unreadable_values_give_no_reading(self):
        self.assertIsNone(server_time_reading(None, SENT, saved=False))
        self.assertIsNone(server_time_reading("not a date", SENT, saved=False))
        self.assertIsNone(server_time_reading("Sat, 27 Apr 2024 09:58:02 GMT", None, saved=False))


if __name__ == "__main__":
    unittest.main()
