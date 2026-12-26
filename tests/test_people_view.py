"""The People page answers "who are this account's friends" with the people someone actually added.

Every Snapchat account carries two accounts the app itself puts in the friends table (Team Snapchat and My AI): a
friend link with no added time on either side.  They are not friends anyone made, and hundreds of suggested accounts
are not friends at all.  The default list is the friends; the rest is one tab away, each kind counted."""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight.case import Case  # noqa: E402
from snapinsight.server.app import Api  # noqa: E402

HOLDER, PAL, ADDED = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d", "9f8e7d6c-5b4a-4c3d-8e2f-1a0b9c8d7e6f", "11111111-2222-4333-8444-555555555555"
UNDATED = "22222222-3333-4444-8555-666666666666"
TEAM, AI = "84ee8839-3911-492d-8b94-72dd80f3713a", "b42f1f70-5a8b-4c53-8c25-34e7ec9e6781"
DAY = 86_400_000


class PeopleView(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="people_")
        path = os.path.join(cls.tmp, "case.snapinsight.db")
        case = Case(path)
        row = "insert into users(user_id, username, display_name, is_owner, friend_status, friend_link_type, added_ts, added_me_ts, source) values(?,?,?,?,?,?,?,?,?)"
        case.db.execute(row, (HOLDER, "casey.reed", "Casey Reed", 1, "Account owner", None, None, None, "databases/main.db:Friend:rowid=2"))
        case.db.execute(row, (TEAM, "teamsnapchat", "Team Snapchat", 0, "Friend (mutual)", 0, None, None, "databases/main.db:Friend:rowid=1"))
        case.db.execute(row, (AI, "myai", "My AI", 0, "Friend (mutual)", 0, None, None, "databases/main.db:Friend:rowid=3"))
        case.db.execute(row, (PAL, "jordan.b", "Jordan Blake", 0, "Friend (mutual)", 0, 1_722_095_909_536, 1_722_095_909_536, "databases/main.db:Friend:rowid=48"))
        case.db.execute(row, (ADDED, "sam.w", "Sam Wu", 0, "Added by owner (not added back)", 1, 1_722_095_909_536 + DAY, None, "databases/main.db:Friend:rowid=49"))
        # a friend whose added times the phone no longer holds: still a friend someone made
        case.db.execute(row, (UNDATED, "riley.k", "Riley Kim", 0, "Friend (mutual)", 0, None, None, "databases/main.db:Friend:rowid=50"))
        for n in range(40):
            case.db.execute(row, (f"00000000-0000-4000-8000-{n:012d}", f"suggested{n}", f"Suggested {n}", 0, "Suggested", 5, None, None, f"databases/main.db:Friend:rowid={100 + n}"))
        case.commit()
        case.close()
        cls.api = Api(path)

    @classmethod
    def tearDownClass(cls):
        cls.api.db().close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_the_default_list_is_the_people_someone_added(self):
        d = self.api.people({})
        self.assertEqual([u["username"] for u in d["people"]], ["jordan.b", "riley.k", "sam.w"],
                         "two-way friends first, newest first; the app's own accounts and suggestions are elsewhere")
        self.assertEqual(d["matched"], 3)
        self.assertEqual(d["holder"]["username"], "casey.reed", "the account holder is named above the list, not counted in it")

    def test_every_kind_is_counted_so_nothing_is_hidden(self):
        c = self.api.people({})["groups"]
        self.assertEqual((c["friends"], c["service"], c["suggested"], c["everyone"]), (2, 2, 40, 46))

    def test_friends_are_the_two_way_links_someone_made(self):
        d = self.api.people({"status": "Friend (mutual)"})
        self.assertEqual([u["username"] for u in d["people"]], ["jordan.b", "riley.k"],
                         "a friend whose added time is gone stays a friend: only the app's two accounts are set apart")
        self.assertFalse(any(u["service"] for u in d["people"]))

    def test_the_apps_own_accounts_have_their_own_list_and_say_why(self):
        d = self.api.people({"scope": "service"})
        self.assertEqual(sorted(u["username"] for u in d["people"]), ["myai", "teamsnapchat"])
        self.assertTrue(all(u["service"] for u in d["people"]))
        self.assertIn("no added time", d["people"][0]["service_note"])

    def test_suggested_accounts_have_their_own_list(self):
        d = self.api.people({"status": "Suggested", "limit": "5"})
        self.assertEqual((len(d["people"]), d["matched"]), (5, 40))

    def test_everyone_still_lists_every_account(self):
        self.assertEqual(self.api.people({"scope": "all"})["matched"], 46)


class InTheReport(unittest.TestCase):
    """The written report gives the same answer as the page."""

    def test_the_report_counts_friends_without_the_apps_own_accounts(self):
        from snapinsight import report
        tmp = tempfile.mkdtemp(prefix="people_report_")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "case.snapinsight.db")
        case = Case(path)
        row = "insert into users(user_id, username, display_name, is_owner, friend_status, friend_link_type, added_ts, added_me_ts, source) values(?,?,?,?,?,?,?,?,?)"
        case.db.execute(row, (HOLDER, "casey.reed", "Casey Reed", 1, "Account owner", None, None, None, "databases/main.db:Friend:rowid=2"))
        case.db.execute(row, (TEAM, "teamsnapchat", "Team Snapchat", 0, "Friend (mutual)", 0, None, None, "databases/main.db:Friend:rowid=1"))
        case.db.execute(row, (AI, "myai", "My AI", 0, "Friend (mutual)", 0, None, None, "databases/main.db:Friend:rowid=3"))
        case.db.execute(row, (PAL, "jordan.b", "Jordan Blake", 0, "Friend (mutual)", 0, 1_722_095_909_536, 1_722_095_909_536, "databases/main.db:Friend:rowid=48"))
        case.commit()
        case.close()
        html = open(report.write_report(path, os.path.join(tmp, "report.html"), transcripts=False), encoding="utf-8").read()
        self.assertIn("<td>Friend (mutual)</td><td>1</td>", html)
        self.assertIn("<td>Snapchat's own account</td><td>2</td>", html.replace("&#x27;", "'"))
        team = html[html.index(">teamsnapchat<"):]
        self.assertIn("Snapchat's own account", team[:400].replace("&#x27;", "'"), "the app's own account is not called a mutual friend")


if __name__ == "__main__":
    unittest.main()
