"""The vault as the app's pages see it: nothing secret unless asked for, and searches that are kept and logged."""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from snapinsight.server.app import Api, dispatch  # noqa: E402
from test_vault import HASH_4821, ITEM_KEY, MASTER_IV, MASTER_KEY, OTHER_KEY  # noqa: E402
from test_vault_case import imported  # noqa: E402

SECRETS = (HASH_4821, MASTER_KEY, MASTER_IV, ITEM_KEY, OTHER_KEY)


def post(api, path, body, token=None):
    status, _, payload, _ = dispatch(api, "POST", path, {}, body=json.dumps(body).encode(), token=api.token if token is None else token)
    return status, json.loads(payload)


class Page(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vaultapi_")
        imported(self.tmp).close()
        self.api = Api(os.path.join(self.tmp, "case", "case.snapinsight.db"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(self.close)

    def close(self):
        self.api.vault_stop({})
        c = getattr(self.api.local, "c", None)
        if c is not None:
            c.close()

    def finished(self, seconds=60):
        end = time.time() + seconds
        while time.time() < end:
            job = self.api.vault_job({})
            if not job.get("running"):
                return job
            time.sleep(0.02)
        self.fail("the search did not end")

    def custody(self):
        con = sqlite3.connect(self.api.case_path)
        rows = [(a, json.loads(d or "{}") if (d or "").startswith("{") else d) for a, d in con.execute("select action, detail from custody order by seq")]
        con.close()
        return rows

    def test_the_page_gets_the_state_of_the_vault_and_no_secret(self):
        d = self.api.vault({})
        text = json.dumps(d)
        for secret in SECRETS:
            self.assertNotIn(secret, text)
        self.assertTrue(d["set_up"])
        rec = d["records"][0]
        self.assertEqual((rec["state"], rec["cost"], rec["hash"]["length"], rec["master_key"]["bytes"], rec["master_key_iv"]["bytes"]), ("live", 4, 60, 32, 16))
        self.assertEqual(rec["passcode"]["state"], "not searched")
        self.assertIn("databases/memories.db", rec["source"])
        self.assertEqual((d["summary"]["items"], d["summary"]["unwrapped"], d["summary"]["agree"]), (2, 2, 1))
        self.assertEqual(sorted(i["snap_id"] for i in d["items"]), ["snap-vault", "snap-wrapped"])
        vault_item = next(i for i in d["items"] if i["snap_id"] == "snap-vault")
        self.assertEqual(sorted(o["role"] for o in vault_item["objects"]), ["media", "thumbnail"])
        self.assertTrue(vault_item["favorite"])
        self.assertIn("built in", d["engines"])

    def test_a_secret_is_given_only_to_a_post_that_carries_the_session_token(self):
        self.assertEqual(post(self.api, "/api/vault_reveal", {"id": 1, "field": "hash"}), (200, {"value": HASH_4821}))
        self.assertEqual(post(self.api, "/api/vault_reveal", {"id": 1, "field": "master_key"})[1]["value"], MASTER_KEY)
        self.assertEqual(post(self.api, "/api/vault_reveal", {"id": 1, "field": "master_key_iv"})[1]["value"], MASTER_IV)
        self.assertEqual(post(self.api, "/api/vault_reveal", {"id": 1, "field": "hash"}, token="wrong")[0], 403)
        self.assertEqual(dispatch(self.api, "GET", "/api/vault_reveal", {"id": "1", "field": "hash"})[0], 404)
        self.assertIn("error", post(self.api, "/api/vault_reveal", {"id": 1, "field": "rowid; drop"})[1])
        self.assertIn("error", post(self.api, "/api/vault_reveal", {"id": 99, "field": "hash"})[1])

    def test_a_search_finds_the_passcode_keeps_it_in_the_case_and_logs_the_run_without_it(self):
        self.assertEqual(post(self.api, "/api/vault_search", {"id": 1, "candidates": "1111\n4821\n9999", "engine": "built in"})[1], {"ok": True})
        job = self.finished()
        self.assertEqual((job["outcome"], job["of"]), ("found", 3))
        self.assertNotIn("4821", json.dumps(job))
        rec = self.api.vault({})["records"][0]
        self.assertEqual((rec["passcode"]["state"], rec["passcode"]["kind"]), ("found", "a four-digit passcode"))
        self.assertNotIn("4821", json.dumps(self.api.vault({})))
        shown_value = post(self.api, "/api/vault_reveal", {"id": 1, "field": "passcode"})[1]
        self.assertEqual(shown_value["value"], "4821")
        (action, detail), (shown, what) = self.custody()[-2:]
        self.assertEqual((action, detail["outcome"], detail["candidates"]), ("vault-passcode-search", "found", 3))
        self.assertEqual((shown, what["field"]), ("vault-secret-shown", "passcode"), "showing the passcode is logged too")
        for entry in (detail, what):
            self.assertNotIn("4821", json.dumps(entry))
            self.assertNotIn(HASH_4821, json.dumps(entry))
        again = Api(self.api.case_path)                     # the result is in the case, not only in this session
        self.assertEqual(again.vault({})["records"][0]["passcode"]["state"], "found")
        again.db().close()

    def test_where_in_the_list_a_passcode_was_found_is_kept_as_secret_as_the_passcode(self):
        """The order in which codes are tried is public.  The place and the time at which one was found would give it
        away, so neither is logged, listed or left in the finished run: only the examiner who asks to see the passcode
        is told them, and that request is logged."""
        post(self.api, "/api/vault_search", {"id": 1, "candidates": "1111\n2222\n4821\n9999", "engine": "built in"})
        job = self.finished()
        self.assertIsNone(job["tried"], "the finished run does not say how far it got")
        listed = self.api.vault({})["records"][0]["passcode"]
        for told in ("tried", "seconds", "basis", "length"):
            self.assertNotIn(told, listed)
        self.assertEqual(listed["of"], 4)
        action, detail = self.custody()[-1]
        self.assertEqual(action, "vault-passcode-search")
        for told in ("tried", "seconds", "basis"):
            self.assertNotIn(told, detail)
        shown = post(self.api, "/api/vault_reveal", {"id": 1, "field": "passcode"})[1]
        self.assertEqual((shown["value"], shown["found_at"]["tried"], shown["found_at"]["of"]), ("4821", 3, 4))

    def test_a_search_that_finds_nothing_says_how_many_were_tried(self):
        post(self.api, "/api/vault_search", {"id": 1, "candidates": "0001\n0002", "engine": "built in"})
        job = self.finished()
        self.assertEqual((job["outcome"], job["tried"], job["of"]), ("not found", 2, 2))
        listed = self.api.vault({})["records"][0]["passcode"]
        self.assertEqual((listed["state"], listed["tried"], listed["of"]), ("not found", 2, 2))
        self.assertEqual(self.custody()[-1][1]["tried"], 2)

    def test_a_search_that_finds_nothing_is_kept_as_such_and_does_not_erase_an_earlier_result(self):
        post(self.api, "/api/vault_search", {"id": 1, "candidates": "4821", "engine": "built in"})
        self.finished()
        post(self.api, "/api/vault_search", {"id": 1, "candidates": "0001\n0002", "engine": "built in"})
        job = self.finished()
        self.assertEqual((job["outcome"], job["tried"]), ("not found", 2))
        self.assertEqual(self.api.vault({})["records"][0]["passcode"]["state"], "found")

    def test_without_candidates_every_four_digit_code_is_tried_and_the_search_can_be_stopped(self):
        post(self.api, "/api/vault_search", {"id": 1, "engine": "built in"})
        time.sleep(0.3)
        job = self.api.vault_job({})
        self.assertEqual((job["running"], job["of"]), (True, 10000))
        self.assertIn("error", post(self.api, "/api/vault_search", {"id": 1})[1], "one search at a time")
        self.assertEqual(post(self.api, "/api/vault_stop", {})[1], {"ok": True})
        job = self.finished()
        self.assertEqual(job["outcome"], "stopped")
        self.assertLess(job["tried"], 10000)
        self.assertEqual(self.api.vault({})["records"][0]["passcode"]["state"], "stopped")
        self.assertEqual(self.custody()[-1][1]["outcome"], "stopped")

    def test_leaving_the_case_ends_a_running_search_and_the_log_says_where_it_stopped(self):
        """What the window does when a case is closed: no search goes on unseen, none is cut off without a log entry."""
        post(self.api, "/api/vault_search", {"id": 1, "engine": "built in"})
        time.sleep(0.3)
        self.assertTrue(self.api.searching_vault)
        self.assertTrue(self.api.stop_vault_search(30), "it has ended by the time the call returns")
        self.assertFalse(self.api.searching_vault)
        last = self.custody()[-1]
        self.assertEqual((last[0], last[1]["outcome"]), ("vault-passcode-search", "stopped"))
        self.assertTrue(self.api.stop_vault_search(1), "nothing running: nothing to wait for")

    def test_a_passcode_the_examiner_was_given_can_be_checked_and_is_kept_when_right(self):
        self.assertEqual(post(self.api, "/api/vault_check", {"id": 1, "passcode": "0000", "engine": "built in"})[1], {"match": False})
        self.assertEqual(self.api.vault({})["records"][0]["passcode"]["state"], "not searched")
        self.assertEqual(post(self.api, "/api/vault_check", {"id": 1, "passcode": "4821", "engine": "built in"})[1], {"match": True})
        rec = self.api.vault({})["records"][0]
        self.assertEqual((rec["passcode"]["state"], rec["passcode"]["method"]), ("found", "given to the examiner and checked"))
        action, detail = self.custody()[-1]
        self.assertEqual((action, detail["outcome"]), ("vault-passcode-check", "matches"))
        self.assertNotIn("4821", json.dumps(detail))

    def test_every_reveal_of_a_secret_is_logged_without_the_secret(self):
        before = len(self.custody())
        for field in ("hash", "master_key", "master_key_iv"):
            self.assertTrue(post(self.api, "/api/vault_reveal", {"id": 1, "field": field})[1]["value"])
        log = self.custody()[before:]
        self.assertEqual([a for a, _ in log], ["vault-secret-shown"] * 3)
        self.assertEqual([d["field"] for _, d in log], ["passcode hash", "master key", "master key IV"])
        text = json.dumps(log)
        for secret in (HASH_4821, MASTER_KEY, MASTER_IV):
            self.assertNotIn(secret, text)

    def test_exporting_the_hash_for_outside_software_is_logged(self):
        status, got = post(self.api, "/api/vault_reveal", {"id": 1, "field": "hash", "purpose": "export"})
        self.assertEqual(got["value"], HASH_4821)
        action, detail = self.custody()[-1]
        self.assertEqual(action, "vault-hash-exported")
        self.assertNotIn(HASH_4821, json.dumps(detail))

    def test_a_case_without_a_vault_record_still_lists_the_items_marked_private(self):
        tmp = tempfile.mkdtemp(prefix="vaultapi_")
        self.addCleanup(shutil.rmtree, tmp, True)
        imported(tmp, vault=False).close()
        api = Api(os.path.join(tmp, "case", "case.snapinsight.db"))
        d = api.vault({})
        api.db().close()
        self.assertEqual((d["set_up"], d["records"]), (False, []))
        self.assertEqual(sorted(i["snap_id"] for i in d["items"]), ["snap-vault", "snap-wrapped"])

    def test_a_case_made_by_an_earlier_version_gives_an_empty_page_not_an_error(self):
        con = sqlite3.connect(self.api.case_path)
        con.executescript("drop table vault_records; drop table memory_media; delete from meta where key='vault';")
        con.close()
        d = Api(self.api.case_path).vault({})
        self.assertEqual((d["set_up"], d["records"]), (False, []))
        self.assertTrue(all(i["objects"] == [] for i in d["items"]))


if __name__ == "__main__":
    unittest.main()
