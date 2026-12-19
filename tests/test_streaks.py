"""Streak history: started / ended events, and restores proven by an impossible later count."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight import streaks  # noqa: E402

DAY = 86_400_000
T0 = 1_782_777_600_000          # a fixed instant


class Restores(unittest.TestCase):
    def test_lost_then_lost_again_at_a_higher_count_means_restored(self):
        ended = [(T0, 789, 11), (T0 + 8 * DAY, 790, 12)]
        got = streaks.restores(ended, current=None)
        self.assertEqual(len(got), 1)
        r = got[0]
        self.assertEqual((r["lost_count"], r["later_count"], r["later_kind"]), (789, 790, "ended again"))
        self.assertEqual(r["restored_from"], T0)
        self.assertEqual(r["restored_by"], T0 + 48 * 3600_000, "a restore is only possible within 48 hours")
        self.assertEqual(r["basis"], "INFER")
        self.assertEqual(r["message_ids"], [11, 12])

    def test_a_current_streak_too_long_to_be_new_means_restored(self):
        got = streaks.restores([(T0, 85, 3)], current=(91, T0 + 7 * DAY))
        self.assertEqual([(r["lost_count"], r["later_count"], r["later_kind"]) for r in got], [(85, 91, "current streak")])

    def test_a_new_streak_is_not_mistaken_for_a_restore(self):
        self.assertEqual(streaks.restores([(T0, 4, 1), (T0 + 9 * DAY, 10, 2)], current=None), [],
                         "10 days after 9 days is within a day of what a new streak can reach")
        self.assertEqual(streaks.restores([(T0, 5, 1)], current=(3, T0 + 20 * DAY)), [])
        self.assertEqual(streaks.restores([], current=(500, T0)), [])


class Labels(unittest.TestCase):
    def test_event_names_follow_the_app(self):
        self.assertEqual(streaks.EVENT[1], "Streak started")
        self.assertEqual(streaks.EVENT[2], "Streak ended")


if __name__ == "__main__":
    unittest.main()
