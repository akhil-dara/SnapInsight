"""The fictional demo case (tools/demo_case.py): built for screenshots and demonstrations, never real data.

Builds the demo extraction once, runs the real ingest on it, and checks that every feature it demonstrates is
present and decoded the way the tool decodes a real phone.
"""
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from snapinsight import ingest  # noqa: E402
from snapinsight.server.app import Api  # noqa: E402


def _load_demo():
    spec = importlib.util.spec_from_file_location("demo_case", os.path.join(ROOT, "tools", "demo_case.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DemoCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = _load_demo()
        cls.tmp = tempfile.mkdtemp()
        cls.app = cls.demo.build_demo_tree(os.path.join(cls.tmp, "demo"))
        cls.case_path = ingest.run(cls.app, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None)
        cls.db = sqlite3.connect(cls.case_path)
        cls.db.row_factory = sqlite3.Row
        cls.api = Api(cls.case_path)

    @classmethod
    def tearDownClass(cls):
        cls.api.prov.close()
        getattr(cls.api.local, "c", None) and cls.api.local.c.close()
        cls.db.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _person(self, display):
        return next(p for p in self.demo.CAST if p["display_name"] == display)

    def _one_to_one(self, a, b):
        for c in self.db.execute("select conv_id, participants from conversations where kind='One-on-one'"):
            if set(json.loads(c["participants"])) == {a["id"], b["id"]}:
                return c["conv_id"]
        self.fail(f"no chat between {a['display_name']} and {b['display_name']}")

    def test_demo_case_decoding_agrees_with_the_columns_beside_it(self):
        messages = next(g for g in self.api.evidence({})["decoding"] if g["id"] == "messages")
        checks = {c["id"]: c for c in messages["checks"]}
        self.assertLessEqual({"sender", "type", "created", "read", "opened", "seen", "saved", "released", "media", "reply", "bundle"}, set(checks))
        self.assertEqual({k: c["rows"] for k, c in checks.items() if c["differ"]}, {})
        self.assertEqual(checks["saved"]["agree"], messages["records"])
        self.assertIn("saved_by_size() > 0", checks["saved"]["meaning"])

    # ---- people, chats, deleted messages ------------------------------------------------
    def test_demo_case_people_and_chats(self):
        names = {r[0] for r in self.db.execute("select display_name from users")}
        self.assertTrue({p["display_name"] for p in self.demo.CAST} <= names)
        kabir = self._person("Kabir Malhotra")
        self.assertEqual(self.db.execute("select value from meta where key='owner_user_id'").fetchone()[0], kabir["id"])
        groups = self.db.execute("select title, participants from conversations where kind='Group'").fetchall()
        self.assertEqual([(g["title"], len(json.loads(g["participants"]))) for g in groups], [("Studio 7", 5)])
        n_one = self.db.execute("select count(*) from conversations where kind='One-on-one'").fetchone()[0]
        self.assertGreaterEqual(n_one, 6)
        self.assertGreaterEqual(self.db.execute("select count(*) from messages").fetchone()[0], 120)
        q = lambda sql: self.db.execute(sql).fetchone()[0]
        self.assertGreater(q("select count(*) from messages where read_ts > 0"), 20)
        self.assertGreater(q("select count(*) from messages where seen_by is not null and seen_by <> '[]'"), 20)
        self.assertGreater(q("select count(*) from messages where saved_by is not null and saved_by <> '[]'"), 3)
        self.assertGreater(q("select count(*) from messages where other_lists like '%replayed_by%'"), 1)
        self.assertGreater(q("select count(*) from messages where quoted_server_id > 0"), 1)
        self.assertGreater(q("select count(*) from messages where kind='story_reply'"), 0)
        self.assertGreater(q("select count(*) from messages where details like '%\"profile\"%'"), 0)
        self.assertGreater(q("select count(*) from messages where details like '%\"links\"%'"), 0)
        emoji = q("select count(*) from messages where reactions like '%\"emoji\": \"%'")
        self.assertGreater(emoji, 0)
        group_reacted = [json.loads(r[0]) for r in self.db.execute(
            "select m.reactions from messages m join conversations c using(conv_id) where c.kind='Group' and m.reactions is not null")]
        self.assertTrue(any(len(r) >= 3 for r in group_reacted), "a group message with 3 or more reactions")

    def test_demo_case_deleted_thread(self):
        kabir, farhan = self._person("Kabir Malhotra"), self._person("Farhan Qureshi")
        conv = self._one_to_one(kabir, farhan)
        gone = self.db.execute("select count(*) from messages where conv_id=? and recovery_status<>'live'", (conv,)).fetchone()[0]
        self.assertGreaterEqual(gone, 4)
        r = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tools", "verify_carving.py"), self.case_path, self.app],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout[-800:] + r.stderr[-800:])


    # ---- media, broadcast, split recording, server stand-in ---------------------------------
    def test_demo_case_broadcast_snap_in_six_chats(self):
        self.assertEqual(self.api.media_usage({"media_id": self.demo.BROADCAST_MEDIA_ID})["conversations"], 6)

    def test_demo_case_split_recording_part_found_elsewhere(self):
        conv = self._one_to_one(self._person("Kabir Malhotra"), self._person("Advait Verma"))
        msgs = self.api.messages({"conv": conv})["messages"]
        self.assertTrue(any(m.get("bundle_size") == 3 for m in msgs))
        self.assertTrue(any(m.get("parts_elsewhere") for m in msgs), "part 2 should be found in another chat")

    def test_demo_case_media_on_device(self):
        n = self.db.execute("select count(*) from message_media where file_relpath is not null").fetchone()[0]
        self.assertGreaterEqual(n, 20)

    def test_demo_case_server_stand_in_decrypts(self):
        from snapinsight import remote
        import base64
        cdn = os.path.join(self.tmp, "demo", "demo_cdn")
        index = json.load(open(os.path.join(cdn, "index.json"), encoding="utf-8"))
        rows = [r for r in self.db.execute("select media_id, key_b64, iv_b64 from message_media where file_relpath is null")
                if r["media_id"] in index]
        self.assertGreaterEqual(len(rows), 5)
        for r in rows:
            data = open(os.path.join(cdn, index[r["media_id"]]), "rb").read()
            pt, ok = remote.unpad(remote.aes_cbc_decrypt(base64.b64decode(r["key_b64"]), base64.b64decode(r["iv_b64"]), data))
            self.assertTrue(ok)
            self.assertIn(remote.sniff(pt), ("jpeg", "mp4"))


    # ---- people details, replaced account, calls, places, AI ------------------------------
    def test_demo_case_replaced_account(self):
        old, new = self.demo.OLD_FARHAN["id"], self._person("Farhan Qureshi")["id"]
        links = self.api.account_links().get(old, [])
        self.assertEqual([(x["new"], x["strength"]) for x in links], [(new, "strong")])

    def test_demo_case_plus_and_streak(self):
        leela = self._person("Leela Pillai")["id"]
        plus = self.db.execute("select raw from user_facts where user_id=? and field='isPlusSubscriber'", (leela,)).fetchone()
        self.assertIsNotNone(plus)
        self.assertIn(str(plus[0]), ("1", "True", "true"))
        conv = self._one_to_one(self._person("Kabir Malhotra"), self._person("Leela Pillai"))
        self.assertEqual(self.db.execute("select streak_count from conversations where conv_id=?", (conv,)).fetchone()[0], 41)

    def test_demo_case_calls_and_places(self):
        calls = self.db.execute("select result from calls").fetchall()
        self.assertGreaterEqual(len(calls), 4)
        self.assertGreaterEqual(len({r[0] for r in calls}), 2, "answered and missed calls")
        self.assertGreaterEqual(self.db.execute("select count(*) from locations").fetchone()[0], 3)

    def test_demo_case_my_selfie_and_cameos(self):
        ai = self.api.ai_bitmoji({})
        self.assertEqual([p["kind"] for p in ai["selfies"][0]["parts"]], ["jpeg", "png"])
        big = [c for c in ai["cameos"] if c["count"] >= 30]
        self.assertGreaterEqual(len(big), 2)


    def test_demo_case_stories(self):
        st = self.api.stories({})
        self.assertGreaterEqual(st["total"], 3)
        kinds = {s["kind_name"] for s in st["stories"]}
        self.assertTrue({"FRIEND", "MY"} <= kinds, kinds)
        mine = [s for s in self.db.execute("select friend_view_count, friend_screenshot_count from a_story_snaps where is_mine=1")]
        self.assertTrue(mine and mine[0][0] >= 5 and mine[0][1] >= 1, mine)


    def test_demo_case_restored_streak(self):
        conv = self._one_to_one(self._person("Kabir Malhotra"), self._person("Leela Pillai"))
        sh = self.api.messages({"conv": conv})["conversation"]["streak_history"]
        self.assertEqual((sh["started"], sh["ended"]), (1, 1))
        self.assertEqual([(r["lost_count"], r["later_count"], r["later_kind"]) for r in sh["restores"]], [(39, 41, "current streak")])
        lines = [m["summary"] for m in self.api.messages({"conv": conv})["messages"] if m["kind"] == "status"]
        self.assertIn("Streak ended — 39 days", lines)
        self.assertIn("Streak started", lines)


    def test_demo_case_links_page(self):
        d = self.api.links({})
        urls = sorted(x["url"] for x in d["links"])
        self.assertEqual(urls, ["https://example.com/fonts", "https://example.org/moodboard"])
        first = next(x for x in d["links"] if x["url"].endswith("moodboard"))
        self.assertEqual(first["domain"], "example.org")
        self.assertEqual(first["sender"]["name"], "Tara Fernandes")
        self.assertIn("Moodboard for the packaging", first["text"])
        self.assertTrue(first["conv_id"] and first["message_id"] and first["source"])
        self.assertEqual(first["recovery_status"], "live")
        self.assertEqual({x["domain"]: x["n"] for x in d["domains"]}, {"example.org": 1, "example.com": 1})

    def test_demo_case_voice_note_media_types_and_pin(self):
        vn = self.db.execute("select m.kind, mm.media_type from messages m join message_media mm on mm.message_id=m.id where m.kind='voice_note'").fetchall()
        self.assertEqual([tuple(r) for r in vn], [("voice_note", "audio")])
        types = {r[0] for r in self.db.execute("select distinct media_type from message_media where media_type is not null")}
        self.assertTrue({"image", "video", "audio"} <= types)
        leela = self.db.execute("select pinned_ts from conversations where conv_id=?", (self.demo._id("conv:leela"),)).fetchone()[0]
        self.assertIsNotNone(leela)

    def test_demo_case_snap_also_saved_to_memories(self):
        cap = self.demo.ms("2026-10-02", "09:40")
        mid = self.db.execute("select id from messages where captured_ts=?", (cap,)).fetchone()[0]
        mems = self.api.message({"id": mid})["memories"]
        self.assertEqual(len(mems), 1)
        sends = self.api.memory_sends({})["by_capture"][str(cap)]
        self.assertEqual([s["message_id"] for s in sends], [mid])

    # ---- My Eyes Only, timers, favourites, cached Memories files, the app's own accounts ---------------
    def test_demo_case_vault_record_and_its_passcode(self):
        from snapinsight import vault
        rows = [dict(r) for r in self.db.execute("select state, cost, hashed_passcode, master_key, passcode from vault_records")]
        self.assertEqual([(r["state"], r["cost"], r["passcode"]) for r in rows], [("live", 6, None)], "nothing is searched during an import")
        self.assertTrue(vault.check(self.demo.VAULT_PASSCODE, rows[0]["hashed_passcode"]), "the demo's passcode is a four-digit code a search finds")
        self.assertTrue(self.demo.VAULT_PASSCODE.isdigit() and len(self.demo.VAULT_PASSCODE) == 4)
        v = json.loads(self.db.execute("select value from meta where key='vault'").fetchone()[0])
        self.assertEqual((v["items"], v["wrapped"], v["unwrapped"], v["agree"], v["differ"]), (3, 3, 3, 3, 0))
        self.assertEqual(v["originals_marked_deleted"], 1, "a snap moved into the vault leaves its original row, marked deleted")

    def test_demo_case_vault_items_are_on_the_server_stand_in(self):
        from snapinsight import remote
        import base64
        cdn = os.path.join(self.tmp, "demo", "demo_cdn")
        index = json.load(open(os.path.join(cdn, "index.json"), encoding="utf-8"))
        rows = [r for r in self.db.execute("select object_id, key_b64, iv_b64, role from memory_media where is_private=1 and marked_deleted=0")]
        self.assertGreaterEqual(len([r for r in rows if r["role"] == "media"]), 3)
        for r in rows:
            data = open(os.path.join(cdn, index[r["object_id"]]), "rb").read()
            pt, ok = remote.unpad(remote.aes_cbc_decrypt(base64.b64decode(r["key_b64"]), base64.b64decode(r["iv_b64"]), data))
            self.assertTrue(ok, r["role"])

    def test_demo_case_memories_have_favourites_timers_and_a_file_tied_to_its_record(self):
        rows = {r["snap_id"]: r for r in self.api.memories({})["rows"]}
        self.assertGreaterEqual(sum(r["favorite"] for r in rows.values()), 2)
        self.assertTrue(any(r["no_limit"] for r in rows.values()) and any(not r["no_limit"] and r["duration"] for r in rows.values()))
        linked = [r for r in rows.values() if r["files"]]
        self.assertGreaterEqual(len(linked), 2)
        self.assertEqual({f["basis"] for r in linked for f in r["files"]}, {"INFER"})
        self.assertGreaterEqual(self.api.memory_files({})["several"] + self.api.memory_files({})["none"], 1, "and one file that is honestly left without a record")

    def test_demo_case_snap_timers_and_a_heart_reaction(self):
        labels = set()
        hearts = 0
        for r in self.db.execute("select details, reactions from messages where kind='snap'"):
            pb = (json.loads(r["details"] or "{}")).get("playback")
            if pb:
                labels.add(pb["label"])
        for r in self.db.execute("select reactions from messages where reactions is not null"):
            hearts += sum(1 for x in json.loads(r["reactions"]) if x.get("label") == "Heart")
        self.assertTrue({"3 s", "10 s", "No limit"} <= labels, labels)
        self.assertTrue(labels & {"Loops", "Plays once"}, labels)
        self.assertGreaterEqual(hearts, 1)

    def test_demo_case_own_story_posts_are_on_the_timeline(self):
        n = self.db.execute("select count(*) from events where kind='story_posted'").fetchone()[0]
        self.assertGreaterEqual(n, 1)

    def test_demo_case_the_apps_own_accounts_and_suggestions_are_set_apart(self):
        d = self.api.people({})
        self.assertEqual(d["groups"]["service"], 2)
        self.assertGreaterEqual(d["groups"]["suggested"], 5)
        names = [u["display_name"] for u in d["people"]]
        self.assertNotIn("Team Snapchat", names)
        self.assertNotIn(self.demo.P["kabir"]["display_name"], names, "the account holder is named above the list")


class DemoAssetPool(unittest.TestCase):
    def test_snaps_never_use_cameo_frames_or_the_selfie(self):
        import tempfile
        demo_case = _load_demo()
        d = tempfile.mkdtemp()
        for name, data in (("cameo-desk-hero-00.jpg", b"CAMEO"), ("selfie.jpg", b"SELFIE"), ("goa.jpg", b"GOA")):
            open(os.path.join(d, name), "wb").write(data)
        for i in range(40):
            got = demo_case._asset(d, demo_case.new_media(f"pool-{i}"), d)
            self.assertEqual(got, b"GOA")


if __name__ == "__main__":
    unittest.main()
