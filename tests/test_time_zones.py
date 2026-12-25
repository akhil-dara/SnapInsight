"""Times belong to a moment: a zone whose clocks change must be counted, grouped and written with the right offset."""
import datetime as dt
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
from snapinsight import export_package, ingest  # noqa: E402
from snapinsight.server.app import Api, local_ms, zone_rules  # noqa: E402
from test_demo_case import _load_demo  # noqa: E402

UTC = dt.timezone.utc
ms = lambda *a: int(dt.datetime(*a, tzinfo=UTC).timestamp() * 1000)
# New York: UTC-5 in winter, UTC-4 from 10 March to 3 November 2024
NEW_YORK = f"-300@0,-240@{ms(2024, 3, 10, 7)},-300@{ms(2024, 11, 3, 6)}"


class Rules(unittest.TestCase):
    def test_the_written_form_is_read_and_anything_else_means_utc(self):
        self.assertEqual(zone_rules("330"), [(0, 330)])
        self.assertEqual(zone_rules(NEW_YORK)[1], (ms(2024, 3, 10, 7), -240))
        for bad in (None, "", "abc", "1;drop table messages", "99999", "330@x", ",".join(["60@1"] * 900)):
            self.assertEqual(zone_rules(bad), [(0, 0)], bad)

    def test_sql_gives_the_wall_clock_on_both_sides_of_a_change(self):
        db, rules = sqlite3.connect(":memory:"), zone_rules(NEW_YORK)
        for moment, want in ((ms(2024, 1, 15, 4, 59), "2024-01-14 23:59"), (ms(2024, 3, 10, 6, 59), "2024-03-10 01:59"), (ms(2024, 3, 10, 7), "2024-03-10 03:00"),
                             (ms(2024, 7, 1, 4), "2024-07-01 00:00"), (ms(2024, 11, 3, 5, 59), "2024-11-03 01:59"), (ms(2024, 11, 3, 6), "2024-11-03 01:00")):
            got = db.execute(f"select strftime('%Y-%m-%d %H:%M', {local_ms('?1', rules)} / 1000, 'unixepoch')", (moment,)).fetchone()[0]
            self.assertEqual(got, want)

    def test_the_export_writes_the_offset_in_force(self):
        clock = export_package.Clock(zone_rules(NEW_YORK), "America/New_York")
        self.assertEqual(clock.full(ms(2024, 7, 1, 3, 30)), "30 Jun 2024, 23:30:00 UTC-04:00")
        self.assertEqual(clock.full(ms(2024, 12, 1, 3, 30)), "30 Nov 2024, 22:30:00 UTC-05:00")
        self.assertEqual(clock.suffix, "UTC-05:00 and UTC-04:00")
        fixed = export_package.Clock(330, "test")
        self.assertEqual((fixed.full(ms(2024, 7, 1, 0)), fixed.suffix), ("01 Jul 2024, 05:30:00 UTC+05:30", "UTC+05:30"))


class Days(unittest.TestCase):
    """Two messages at half past midnight New York time, one in July and one in December."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        app = _load_demo().build_demo_tree(os.path.join(cls.tmp, "demo"))
        cls.path = ingest.run(app, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None)
        c = sqlite3.connect(cls.path)
        keep = [r[0] for r in c.execute("select id from messages where kind='text' and recovery_status='live' order by id limit 2")]
        c.execute("delete from messages where id not in (?, ?)", keep)
        for i, moment in zip(keep, (ms(2024, 7, 9, 4, 30), ms(2024, 12, 9, 5, 30))):
            c.execute("update messages set created_ts=? where id=?", (moment, i))
        c.commit()
        c.close()
        cls.api = Api(cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.api.prov.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_the_calendar_puts_each_message_on_its_own_day(self):
        days = self.api.calendar({"tz": NEW_YORK})["days"]
        self.assertEqual([k for k, v in days.items() if v.get("messages")], ["2024-07-09", "2024-12-09"])
        # one fixed offset, which is what a winter reader's clock says today, gets the July message wrong
        self.assertIn("2024-07-08", self.api.calendar({"tz": "-300"})["days"])

    def test_the_hours_are_the_hours_on_the_wall(self):
        got = self.api.analytics({"tz": NEW_YORK})
        self.assertEqual({g["hour"] for g in got["grid"]}, {0})
        self.assertEqual([d["d"] for d in got["days"]], ["2024-07-09", "2024-12-09"])
        self.assertEqual([m["m"] for m in got["months"]], ["2024-07", "2024-12"])

    def test_the_exported_pages_agree(self):
        out = os.path.join(self.tmp, "out")
        os.makedirs(out)
        res = export_package.build(self.path, out, zone=zone_rules(NEW_YORK), tz_label="America/New_York")
        pages = "".join(open(os.path.join(res["path"], "chats", f), encoding="utf-8").read() for f in os.listdir(os.path.join(res["path"], "chats")))
        self.assertIn("09 Jul 2024, 00:30:00 UTC-04:00", pages)
        self.assertIn("09 Dec 2024, 00:30:00 UTC-05:00", pages)
        self.assertIn(f"2024-07-09T04:30:00.000Z; stored as {ms(2024, 7, 9, 4, 30)}", pages)
        self.assertFalse(re.search(r"0[89] Jul 2024, \d\d:30:00 UTC-05:00", pages))


if __name__ == "__main__":
    unittest.main()
