"""Lists that arrive in portions: every entry is reached once, sorting covers all of them, and chosen days are whole days."""
import datetime as dt
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from snapinsight.case import Case  # noqa: E402
from snapinsight.server.app import Api  # noqa: E402

DAY = 86_400_000
T0 = int(dt.datetime(2024, 5, 1, 12, tzinfo=dt.timezone.utc).timestamp() * 1000)


class Portions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        case = Case(os.path.join(cls.tmp, "case.snapinsight.db"))
        db = case.db
        # one snap sent to forty chats in the same millisecond, among other messages and events
        moments = [T0 + i * 1000 for i in range(30)] + [T0 + 5000] * 40 + [T0 + 9000] * 13
        for n, ts in enumerate(moments):
            db.execute("insert into messages(conv_id, sender_id, kind, text, created_ts, recovery_status, source) values('c', ?, 'snap', ?, ?, 'live', 's')", (f"u{n % 7}", f"m{n}", ts))
        for n, ts in enumerate([T0 + 5000] * 20 + [T0 + 60_000 + i for i in range(10)]):
            db.execute("insert into events(ts, kind, category, title, source) values(?, 'x', 'Calls', ?, 's')", (ts, f"e{n}"))
        for n, (uid, name, month, day) in enumerate((("u0", "zoe", 1, 9), ("u1", "Émile", 12, 24), ("u2", "adam", None, None), ("u3", "Bela", 1, 2), ("u4", None, 6, 1), ("u5", "émilie", None, None), ("u6", "Carla", 3, 3))):
            db.execute("insert into users(user_id, username, display_name, friend_status, added_ts, birthday, birthday_month, birthday_day) values(?,?,?,'Friend (mutual)',?,?,?,?)",
                       (uid, "name" + uid, name, T0 - n * DAY, f"{day}/{month}" if month else None, month, day))
        db.execute("create table a_stories(story_id text, kind_name text, display_name text, user_id text, cached_story_snaps int, first_post_time_from_seq text, latest_post_time_from_seq text, is_friend_of_friend int, _source text)")
        cls.posts = ["2024-05-01T00:00:00+00:00", "2024-05-01T18:29:59+00:00", "2024-05-01T18:30:00+00:00", "2024-05-01T23:59:59+00:00", "2024-05-02T00:00:00+00:00", None]
        for n, t in enumerate(cls.posts):
            db.execute("insert into a_stories values(?, 'FRIEND', ?, 'u0', 0, ?, ?, 0, 's')", (f"s{n}", f"story {n}", t, t))
        db.commit()
        case.close()
        cls.api = Api(os.path.join(cls.tmp, "case.snapinsight.db"))

    @classmethod
    def tearDownClass(cls):
        cls.api.prov.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_scrolling_the_timeline_reaches_every_event_once(self):
        want = len(self.api.timeline({"limit": "50000"})["items"])
        self.assertEqual(want, 113)
        for page in (1, 7, 25, 60):
            seen, to = [], ""
            for _ in range(200):
                got = self.api.timeline({"limit": str(page), "to": to})["items"]
                if not got:
                    break
                seen += [(i["ref"] or i["title"], i["ts"]) for i in got]
                to = str(min(i["ts"] for i in got) - 1)            # what the page asks for next
            self.assertEqual((len(seen), len(set(seen))), (want, want), f"{page} at a time")
            self.assertEqual([t for _, t in seen], sorted((t for _, t in seen), reverse=True))

    def test_people_are_sorted_over_the_whole_list_not_one_portion(self):
        def walk(**how):
            out = []
            while True:
                got = self.api.people({"scope": "all", "limit": "2", "offset": str(len(out)), **how})["people"]
                if not got:
                    return [p["user_id"] for p in out]
                out += got
        self.assertEqual(walk(sort="name"), ["u2", "u3", "u6", "u1", "u5", "u4", "u0"])
        self.assertEqual(walk(sort="birthday"), ["u3", "u0", "u6", "u4", "u1", "u2", "u5"])
        self.assertEqual(walk(sort="messages")[:2], ["u0", "u1"])
        self.assertEqual(walk(), ["u0", "u1", "u2", "u3", "u4", "u5", "u6"])

    def test_a_chosen_day_of_stories_is_that_day_in_the_zone_shown(self):
        def shown(lo, hi):
            r = self.api.stories({"from": str(lo), "to": str(hi)})
            self.assertEqual(r["total"], len(r["stories"]))
            return sorted(s["display_name"] for s in r["stories"])
        utc = int(dt.datetime(2024, 5, 1, tzinfo=dt.timezone.utc).timestamp() * 1000)
        self.assertEqual(shown(utc, utc + DAY - 1), ["story 0", "story 1", "story 2", "story 3"])
        kolkata = utc - 19_800_000                                  # 1 May begins at 18:30 UTC on 30 April
        self.assertEqual(shown(kolkata, kolkata + DAY - 1), ["story 0", "story 1"])
        self.assertEqual(len(self.api.stories({})["stories"]), len(self.posts))


if __name__ == "__main__":
    unittest.main()
