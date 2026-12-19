"""Time away from home (from the owner's own located records) and the app / device history (from the user-agent
string the app stores with each Memory)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight import travel  # noqa: E402

DAY = 86_400_000


class UserAgent(unittest.TestCase):
    def test_a_memory_user_agent_is_split_into_app_android_and_model(self):
        ua = "Snapchat/13.84.0.50 (SM-X999; Android 16#U.R4T3.248d671#36; gzip) V/MUSHROOM"
        self.assertEqual(travel.parse_user_agent(ua), {"app": "13.84.0.50", "model": "SM-X999", "android": "16"})

    def test_anything_else_is_not_guessed(self):
        self.assertIsNone(travel.parse_user_agent("Mozilla/5.0"))
        self.assertIsNone(travel.parse_user_agent(None))

    def test_history_lists_each_combination_with_first_and_last_seen(self):
        rows = [(3 * DAY, 3 * DAY, "Snapchat/14.1.0.1 (M1; Android 16#x; gzip)"), (1 * DAY, 1 * DAY, "Snapchat/13.9.0.1 (M1; Android 15#x; gzip)"),
                (2 * DAY, 2 * DAY, "Snapchat/13.9.0.1 (M1; Android 15#x; gzip)"), (4 * DAY, 4 * DAY, "junk"),
                (5 * DAY, 5 * DAY, "Snapchat/14.1.0.1 (M1; Android 16#y; gzip)")]
        h = travel.device_history(rows)
        self.assertEqual([(x["app"], x["android"], x["first_ts"], x["last_ts"], x["count"]) for x in h],
                         [("13.9.0.1", "15", DAY, 2 * DAY, 2), ("14.1.0.1", "16", 3 * DAY, 5 * DAY, 2)])

    def test_a_version_stamped_on_older_memories_when_it_re_saved_them_is_not_dated_by_them(self):
        ua_new, ua_old = "Snapchat/14.9.0.1 (M1; Android 16#x; gzip)", "Snapchat/12.0.0.1 (M1; Android 14#x; gzip)"
        rows = [(1 * DAY, 300 * DAY, ua_new), (2 * DAY, 300 * DAY, ua_new),     # captured long before, written by 14.9 on day 300
                (100 * DAY, 100 * DAY, ua_old), (301 * DAY, 301 * DAY, ua_new)]
        h = {x["app"]: x for x in travel.device_history(rows)}
        self.assertEqual((h["14.9.0.1"]["first_ts"], h["14.9.0.1"]["count"], h["14.9.0.1"]["resaved"]), (301 * DAY, 3, 2))
        self.assertEqual(h["12.0.0.1"]["first_ts"], 100 * DAY)

    def test_a_newer_version_seen_before_an_older_one_is_flagged_and_rows_follow_version_order(self):
        ua_new, ua_old = "Snapchat/14.9.0.1 (M1; Android 16#x; gzip)", "Snapchat/12.0.0.1 (M1; Android 14#x; gzip)"
        rows = [(1 * DAY, 1 * DAY, ua_new), (100 * DAY, 100 * DAY, ua_old), (301 * DAY, 301 * DAY, ua_new)]   # saved date rewritten too
        h = travel.device_history(rows)
        self.assertEqual([x["app"] for x in h], ["12.0.0.1", "14.9.0.1"])
        self.assertTrue(h[1]["out_of_order"])
        self.assertFalse(h[0]["out_of_order"])

    def test_a_memory_saved_days_after_capture_is_counted_but_does_not_make_the_version_out_of_order(self):
        ua = "Snapchat/14.30.0.1 (M1; Android 16#x; gzip)"
        h = travel.device_history([(10 * DAY, 10 * DAY, ua), (2 * DAY, 11 * DAY, ua)])[0]
        self.assertEqual((h["resaved"], h["out_of_order"], h["first_ts"]), (1, False, 10 * DAY))


class Away(unittest.TestCase):
    def pts(self, spec):
        return [{"ts": d * DAY, "cc": cc, "label": lab, "tz": tz} for d, cc, lab, tz in spec]

    def test_home_is_where_most_records_are_and_a_trip_is_a_run_abroad(self):
        p = self.pts([(1, "IN", "Hyderabad", "Asia/Kolkata"), (2, "IN", "Hyderabad", "Asia/Kolkata"), (3, "IN", "Pune", "Asia/Kolkata"),
                      (10, "AE", "Dubai", "Asia/Dubai"), (11, "US", "Dallas", "America/Chicago"), (12, "US", "Dallas", "America/Chicago"),
                      (20, "US", "New York", "America/New_York"), (30, "IN", "Hyderabad", "Asia/Kolkata")])
        r = travel.away_periods(p)
        self.assertEqual(r["home"], "IN")
        self.assertEqual(len(r["periods"]), 1)
        t = r["periods"][0]
        self.assertEqual((t["start"], t["end"], t["records"]), (10 * DAY, 20 * DAY, 4))
        self.assertEqual([c["cc"] for c in t["countries"]], ["US", "AE"])
        self.assertEqual(t["countries"][0]["name"], "United States")
        self.assertIn("America/Chicago", t["time_zones"])

    def test_two_trips_without_records_at_home_between_them_are_split_by_a_long_gap(self):
        p = self.pts([(1, "IN", "x", ""), (2, "IN", "x", ""), (3, "IN", "x", ""), (5, "NP", "Kathmandu", ""), (6, "NP", "Kathmandu", ""),
                      (80, "TH", "Bangkok", ""), (81, "TH", "Bangkok", "")])
        r = travel.away_periods(p)
        self.assertEqual([[c["cc"] for c in t["countries"]] for t in r["periods"]], [["NP"], ["TH"]])

    def test_no_records_or_one_country_means_no_trips(self):
        self.assertEqual(travel.away_periods([])["periods"], [])
        self.assertEqual(travel.away_periods(self.pts([(1, "IN", "x", ""), (9, "IN", "y", "")]))["periods"], [])


if __name__ == "__main__":
    unittest.main()
