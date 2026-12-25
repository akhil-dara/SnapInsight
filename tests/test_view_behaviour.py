"""How the conversation views behave in the desktop window (the steps are in window_views_drill.py)."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
sys.path.insert(0, HERE)
from snapinsight import ingest  # noqa: E402
from test_demo_case import _load_demo  # noqa: E402
from ux_stress import fill_longest_chat  # noqa: E402

try:
    import PySide6.QtWebEngineCore  # noqa: F401
    HAVE_QT = True
except ImportError:               # the desktop app is optional
    HAVE_QT = False
LONG = int(os.environ.get("SI_TEST_MESSAGES", "2500"))


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class ConversationViews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        app = _load_demo().build_demo_tree(os.path.join(cls.tmp, "demo"))
        small = os.path.dirname(ingest.run(app, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None))
        cls.case = fill_longest_chat(small, LONG)
        c = sqlite3.connect(os.path.join(cls.case, "case.snapinsight.db"))
        cls.long = c.execute("select conv_id from messages group by 1 order by count(*) desc limit 1").fetchone()[0]
        cls.other = c.execute("select conv_id from messages where conv_id is not null and conv_id<>? group by 1 order by count(*) desc limit 1", (cls.long,)).fetchone()[0]
        ids = [r[0] for r in c.execute("select id from messages where conv_id=? and kind='text' and recovery_status='live' order by created_ts, id", (cls.long,))]
        for i, text in ((ids[0], "the oldest message"), (ids[len(ids) // 2], "needle in the middle"), (ids[-1], "the newest message")):
            c.execute("update messages set text=? where id=?", (text, i))
        lo, hi = c.execute("select min(created_ts), max(created_ts) from messages where conv_id=?", (cls.long,)).fetchone()
        for n, i in enumerate(ids[5::90]):              # recovered messages from one end to the other
            c.execute("update messages set recovery_status='deleted', origin='freelist', text=? where id=?", (f"recovered number {n}", i))
        c.execute("update messages set created_ts=? where id=?", (lo - 1000, ids[0]))
        c.execute("update messages set created_ts=? where id=?", (hi + 1000, ids[-1]))
        c.commit()
        c.close()
        # two windows side by side: the steps that only compute, and the ones an examiner would do
        cls.seen, runs = {}, []
        for n, only in enumerate(("dates,activity chart,days,long numbers,filters and months", "long chat,pictures,scroll up,far away,home and end,find,recovered,link to a message,refresh,switch,fast clicks,list filter,saved page,data,day filters,long tables,places,left while loading,find keys,whole page")):
            settings = os.path.join(cls.tmp, f"settings{n}")
            os.makedirs(settings)
            runs.append(subprocess.Popen([sys.executable, "-W", "ignore", os.path.join(HERE, "window_views_drill.py"), cls.case, settings, cls.long, cls.other],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                         env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "SI_DRILL_STEPS": only}))
        for r in runs:
            out, err = r.communicate(timeout=400)
            lines = [x for x in out.splitlines() if x.startswith("{")]
            if r.returncode or not lines:
                raise AssertionError(f"the drill ended with {r.returncode}: {(lines or [out[-600:]])[-1][:1800]}\n{err[-800:]}")
            got = json.loads(lines[-1])
            got["console errors"] = got["console errors"] + cls.seen.get("console errors", [])
            got["steps that do not exist"] += cls.seen.get("steps that do not exist", [])
            cls.seen.update(got)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        shutil.rmtree(os.path.dirname(cls.case), ignore_errors=True)

    def step(self, name):
        got = self.seen[name]
        self.assertNotIn("failed", got, name)
        return got

    def test_dates_read_exactly_as_the_platform_writes_them_in_every_zone(self):
        got = self.step("dates")
        self.assertGreater(got["checked"], 5_000)
        self.assertEqual(got["wrong"], [])
        self.assertEqual(got["nums"], [])

    def test_a_page_of_dates_does_not_build_a_formatter_for_each_date(self):
        got = self.step("dates")
        self.assertGreater(got["dates"], 150)
        self.assertLess(got["built"], 20)

    def test_a_day_begins_and_ends_where_the_wall_clock_says(self):
        got = self.step("days")
        self.assertGreater(got["changes"], 100)
        self.assertGreater(got["days"], 60)
        self.assertEqual(got["wrong"], [])

    def test_one_wrong_date_does_not_stretch_the_activity_chart(self):
        got = self.step("activity chart")
        self.assertEqual((len(got["whole"]["used"]), got["whole"]["gaps"]), (53, []))
        self.assertIn(got["whole"]["cells"], range(365, 380), "a year is drawn day by day")
        self.assertEqual(got["wrong"]["used"], ["1970-01-01: 1 message"] + got["whole"]["used"], "no day is left out")
        self.assertLess(got["wrong"]["cells"], 400)
        self.assertEqual(got["wrong"]["gaps"], ["No messages from 1970-01-02 to 2024-12-31"])
        self.assertTrue(got["wrong"]["columns"], "a column is still one week")
        self.assertEqual(got["pause"]["gaps"], [], "a quiet spring is drawn as it was")

    def test_filter_buttons_stand_apart_and_small_months_stay_in_their_cards(self):
        got = self.step("filters and months")
        self.assertGreater(got["sites"]["n"], 2, "every site has its button")
        self.assertEqual(got["sites"]["border"], 0, "no browser default border")
        self.assertGreaterEqual(got["sites"]["gap"], 4)
        self.assertGreaterEqual(got["sites"]["height"], 24, "large enough to click")
        self.assertEqual(got["months"]["n"], 12)
        self.assertLess(got["months"]["over"], -6, "every day keeps to the card's inner edge")
        self.assertLess(got["months"]["widths"], 0.6, "the days of every month are drawn at one size")
        self.assertLess(got["months"]["square"], 0.6)

    def test_long_numbers_keep_every_digit(self):
        got = self.step("long numbers")
        self.assertEqual(got, {"a": "9007199254740993", "b": ["12345678901234567890", "5", "-98765432109876543"], "c": "x: 12345678901234567, y", "d": 1.5, "e": 1734567890123})

    def test_the_stored_number_stands_beside_the_time(self):
        got = self.step("link to a message")
        self.assertIn(got["stored"], got["panel"])
        self.assertIn(got["iso"], got["panel"])
        self.assertRegex(got["trace"], r"\d{13}")
        self.assertIn(got["traceIso"], got["trace"], "the time beside a stored number is that number's time")

    def test_a_long_conversation_opens_at_its_newest_message_without_drawing_all_of_it(self):
        got = self.step("long chat")
        self.assertIn(f"{self.seen['data']['all']:,}", got["count"])
        self.assertTrue(got["newest"] and got["bottom"])
        self.assertLess(got["drawn"], 400)

    def test_a_picture_has_its_place_before_it_arrives(self):
        got = self.step("pictures")
        self.assertGreater(got["arrived"], 3, got)
        self.assertEqual((got["grew"], got["cut"]), (0, 0), got)

    def test_older_messages_come_as_the_reader_scrolls_up_and_nothing_jumps(self):
        got = self.step("scroll up")
        self.assertGreater(got["after"], got["before"])
        self.assertGreater(got["steps"], 20)
        self.assertLess(got["moved"], 3)
        self.assertEqual(got["repeated"], 0, "a day is named once")

    def test_only_the_messages_around_the_reader_stay_drawn(self):
        got = self.step("far away")
        self.assertGreater(got["climbed"], 400)
        self.assertLess(got["most"], 320)
        self.assertLess(self.step("recovered")["most"], 320)

    def test_scrolling_far_shows_every_message_once_and_in_its_place(self):
        got = self.step("far away")
        self.assertEqual((got["wrong"], got["holes"], got["atEnd"]), (0, 0, True), got)
        self.assertLess(got["moved"], 3)

    def test_selected_text_and_the_keyboard_survive_a_long_scroll(self):
        got = self.step("far away")
        self.assertTrue(got["kept"] and got["keyboard"], got)

    def test_a_date_filter_shows_the_days_that_were_chosen(self):
        got = self.step("day filters")
        self.assertGreater(got["memoriesWanted"], 0)
        self.assertGreater(got["storiesWanted"], 0)
        self.assertEqual((got["memories"], got["stories"]), (got["memoriesWanted"], got["storiesWanted"]))

    def test_a_long_table_draws_the_rows_near_the_reader_and_all_of_them_on_request(self):
        got = self.step("long tables")
        self.assertLess(got["first"], 120)
        self.assertIn("1,000", got["said"])
        self.assertGreater(got["scrolled"], got["first"] + 200)
        self.assertTrue(got["order"])
        self.assertEqual((got["all"], got["whole"]), (1000, True))

    def test_load_all_leaves_the_window_alive_between_the_portions(self):
        got = self.step("long tables")["loadAll"]
        self.assertEqual(got["rows"], 1000)
        self.assertGreater(got["portions"], 3, got)
        self.assertEqual(got["turns"], got["portions"], "something else had its turn before each portion")

    def test_a_pdf_holds_the_whole_conversation_and_says_how_it_was_filtered(self):
        got = self.step("whole page")
        self.assertGreaterEqual(got["listed"], 400)
        self.assertLess(got["drawn"], got["listed"])
        self.assertEqual((got["newest"], got["days missing"]), (1, 0), "every day of the conversation, down to its newest message")
        self.assertTrue(got["filter named"])
        self.assertEqual(got["drawn after"], got["drawn"], "the page on the screen stays as it was")

    def test_select_all_takes_the_whole_conversation(self):
        got = self.step("whole page")
        self.assertEqual(got["selected"], got["listed"])

    def test_a_page_left_while_loading_opens_the_next_time(self):
        got = self.step("left while loading")
        self.assertEqual(got["left"]["error"], "")
        self.assertGreater(got["left"]["text"], 100)

    def test_a_page_whose_data_failed_once_opens_the_next_time(self):
        got = self.step("left while loading")
        self.assertIn("not now", got["refused"])
        self.assertEqual(got["again"]["error"], "")

    def test_a_place_opens_where_it_stands(self):
        got = self.step("places")
        self.assertTrue(got["opened"] and got["closed"], got)
        self.assertLess(got["moved"], 2)
        self.assertTrue(got["kept"], "opening a place must not take away the rows already loaded")
        self.assertTrue(got["focus"], "the keyboard stays on the place")

    def test_rows_are_made_when_the_reader_comes_near_them(self):
        got = self.step("places")
        self.assertLess(got["made"], 150, "400 places, 60 of them on the page")

    def test_back_returns_to_the_row_that_was_left(self):
        back = self.step("long tables")["back"]
        self.assertGreater(back["rows"], 300)
        self.assertLess(back["moved"], 3)

    def test_ctrl_f_in_a_conversation_searches_all_of_it(self):
        self.assertEqual(self.step("find keys"), {"field": True, "asked in the chat": 0, "asked elsewhere": 1})

    def test_home_and_end_reach_the_first_and_last_message(self):
        got = self.step("home and end")
        self.assertTrue(got["home"] and got["end"] and got["bottom"], got)
        self.assertTrue(got["topDay"])

    def test_find_covers_messages_that_are_not_drawn(self):
        got = self.step("find")
        self.assertTrue(got["found"])
        self.assertTrue(got["count"].startswith("1 of "), got["count"])
        self.assertIn(f"{self.seen['data']['all']:,} messages", got["cleared"])

    def test_clearing_a_search_shows_the_message_that_was_found_in_its_context(self):
        got = self.step("find")
        self.assertTrue(got["context"])
        self.assertGreater(got["around"], 10)

    def test_the_recovered_stepper_reaches_every_recovered_message(self):
        got = self.step("recovered")
        self.assertEqual(got["total"], self.seen["data"]["recovered"])
        self.assertEqual(got["away"], 0)
        self.assertGreater(got["different"], 1)

    def test_a_link_to_a_message_shows_that_message(self):
        got = self.step("link to a message")
        self.assertTrue(got["selected"] and got["inView"] and got["record"], got)

    def test_a_refresh_keeps_the_reader_where_they_were(self):
        got = self.step("refresh")
        self.assertTrue(got["found"])
        self.assertLess(got["moved"], 3)

    def test_opening_another_conversation_keeps_the_list(self):
        got = self.step("switch")
        self.assertTrue(got["sameList"] and got["shown"], got)
        self.assertEqual((got["after"], got["selected"], got["instantly"]), (got["top"], [self.other], "true"))
        self.assertTrue(got["focus"], "the keyboard stays in the list")

    def test_the_last_conversation_clicked_is_the_one_shown(self):
        got = self.step("fast clicks")
        self.assertIn(self.long, got["shown"])
        self.assertEqual((got["threads"], got["lists"], got["selected"]), (1, 1, [self.long]))

    def test_filtering_the_list_and_clearing_it_brings_every_row_back(self):
        got = self.step("list filter")
        self.assertEqual(got["none"], 0)
        self.assertIn("No conversation matches", got["said"])
        self.assertEqual(got["after"], got["before"])

    def test_a_saved_page_holds_every_message(self):
        got = self.step("saved page")
        self.assertEqual(got["bubbles"], self.seen["data"]["items"])
        self.assertTrue(got["oldest"] and got["newest"])
        self.assertEqual((got["repeated"], got["controls"]), (0, 0))

    def test_no_script_errors(self):
        self.assertEqual(self.seen["console errors"], [])


if __name__ == "__main__":
    unittest.main()
