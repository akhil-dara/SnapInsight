"""The import log tells a missing optional table apart from a real failure."""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight.parsers import skip_note  # noqa: E402


class SkipWording(unittest.TestCase):
    def test_missing_table_or_column_is_not_a_failure(self):
        self.assertEqual(skip_note("memories", "memories_audit", sqlite3.OperationalError("no such table: audit")),
                         "memories: memories_audit: not in this app version (no such table: audit)")
        self.assertEqual(skip_note("media", "cache_files", sqlite3.OperationalError("no such column: TOTAL_DISK_USED_BYTES")),
                         "media: cache_files: not in this app version (no such column: TOTAL_DISK_USED_BYTES)")
        self.assertEqual(skip_note("people", "feed_streaks", IndexError("No item with that key")),
                         "people: feed_streaks: not in this app version (a column it reads is absent)")

    def test_other_errors_still_say_failed(self):
        self.assertEqual(skip_note("stories", "story_snaps", ValueError("bad varint")), "stories: story_snaps failed: bad varint")
        self.assertEqual(skip_note("media", "claims", sqlite3.DatabaseError("database disk image is malformed")),
                         "media: claims failed: database disk image is malformed")


if __name__ == "__main__":
    unittest.main()
