"""Snap Map sharing: who could see the owner's location, since when, ghost mode, map ranking."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from snapinsight import mapshare  # noqa: E402

A, B, C = "aaaaaaaa-0000-4000-8000-000000000001", "bbbbbbbb-0000-4000-8000-000000000002", "cccccccc-0000-4000-8000-000000000003"


def slp(iso, allowed, ghost=0, ghost_until=None, state="current", src="databases/feature:ShareLocationPreferences:1", audience="CUSTOM"):
    return {"artifact": "ShareLocationPreferences", "version_iso": iso, "audience": audience, "ghost_mode_enabled": ghost,
            "ghost_mode_expiration": ghost_until, "ghost_mode_duration_ms": 86400000 if ghost else None,
            "whitelist_friend_ids": json.dumps(allowed), "blacklist_friend_ids": "[]", "state": state, "_source": src}


class MapShare(unittest.TestCase):
    ROWS = [slp("2026-04-17T06:56:18+00:00", [A, B, C], ghost=1, ghost_until="2026-04-18T06:56:18+00:00"),
            slp("2024-12-24T18:54:24+00:00", [A, B], state="carved (deleted/older record version)", src="databases/feature:122909"),
            slp("2024-12-24T18:54:24+00:00", [A, B], state="historic (WAL commit)"),            # the same version twice
            {"artifact": "MapBestFriend", "userId": C, "ranking": 2, "_source": "databases/feature:MapBestFriend:2"},
            {"artifact": "MapBestFriend", "userId": A, "ranking": 1, "_source": "databases/feature:MapBestFriend:1"},
            {"artifact": "LocationMutedFriends", "mutedFriendIds": json.dumps([B]), "_source": "databases/feature:LocationMutedFriends:1"}]

    def test_versions_oldest_first_without_duplicates(self):
        s = mapshare.summarise(self.ROWS)
        self.assertEqual([v["when"] for v in s["versions"]], ["2024-12-24T18:54:24+00:00", "2026-04-17T06:56:18+00:00"])
        self.assertEqual(s["current"]["allowed"], [A, B, C])
        self.assertTrue(s["current"]["ghost"])

    def test_each_friend_since_the_first_version_that_lists_them(self):
        f = mapshare.summarise(self.ROWS)["friends"]
        self.assertEqual(f[A]["first_listed"], "2024-12-24T18:54:24+00:00")
        self.assertEqual(f[C]["first_listed"], "2026-04-17T06:56:18+00:00")
        self.assertEqual(f[C]["added_after"], "2024-12-24T18:54:24+00:00", "added between the two versions")
        self.assertTrue(f[A]["in_current"])
        self.assertTrue(f[B]["muted"])
        self.assertEqual(f[A]["map_rank"], 1)

    def test_ghost_periods(self):
        g = mapshare.summarise(self.ROWS)["ghost_periods"]
        self.assertEqual(g, [{"from": "2026-04-17T06:56:18+00:00", "until": "2026-04-18T06:56:18+00:00", "source": "databases/feature:ShareLocationPreferences:1"}])


if __name__ == "__main__":
    unittest.main()
