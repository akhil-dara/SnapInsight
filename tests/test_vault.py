"""My Eyes Only: checking and searching the passcode, unwrapping item keys, and finding every copy of the vault's record."""
import base64
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from snapinsight import vault  # noqa: E402

# The vault record of Joshua Hickman's public Android 14 image (Digital Corpora).  Its creation notes state the passcode.
PUBLIC_HASH = "$2a$06$9/r6Kh4JJjWfBy78G8rH7el.VKhwD9J.ZUMNEuxUd5GgNB8KMcAvq"
PUBLIC_PASSCODE = "1149"

# Invented passcodes, hashed with a second bcrypt implementation: (passcode, salt, hash)
REFERENCE = [
    (b"4821", "$2a$04$7GXBUUl3jJl1ftXyRW24Oe", "$2a$04$7GXBUUl3jJl1ftXyRW24OeVQ/lKV6mSSBMkGKP6IooskHWxpNrSoO"),
    (b"0007", "$2a$04$RmHcqniDFCe0IWh6c4vEae", "$2a$04$RmHcqniDFCe0IWh6c4vEaeVTZE9cucPJBeXQ.J2wEBidh91WhlbRy"),
    (b"Correct-Horse-Battery-7", "$2a$05$PGasP3cz8wxaMFDZdfqwce", "$2a$05$PGasP3cz8wxaMFDZdfqwceLma6yq.7cinXCPVfK5QbsFcqIlkEwNC"),
    (b"", "$2a$04$5mB7mq.ruQrtXjwISKYU0.", "$2a$04$5mB7mq.ruQrtXjwISKYU0.oB3Y90fKRSU4DYOZpEvS./7z9h7hV9W"),
    ("\U0001F512 secret 9".encode(), "$2a$04$0onnoNXhl1DdEz7.wGyxKu", "$2a$04$0onnoNXhl1DdEz7.wGyxKuP8vIWGL.r6KT1N8X0.9Gwnp12TLQXyq"),
]
HASH_4821, HASH_0007 = REFERENCE[0][2], REFERENCE[1][2]

# An invented master key, and an item key and IV wrapped with it (AES-256-CBC, PKCS#7), made with a second AES implementation
MASTER_KEY, MASTER_IV = "K7mFtnuWMUmC1X6RjtoGE2s293JATv7sFdQXvlbkAs8=", "MQI1IA5lyRVjbGJHzzhV8g=="
ITEM_KEY, ITEM_IV = "6AjgzGFO07kIK9vDibgYXm9tuKN+TWGZGfalAFbSCZg=", "3evIPgEQX/WEGFLahtIKiA=="
WRAPPED_KEY = "6kTX9pW8DhHrqnW3LyksuxR03CON5KcaHpyOqGIOG+2EpFu6dW2Iv0C31Tpp7kUx"
WRAPPED_IV = "F3lpRdGUh4t3xkqFzm9mccY21ClsagvzTK90XPzKou4="
OTHER_KEY, OTHER_IV = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=", "AAECAwQFBgcICQoLDA0ODw=="

CREATE = """CREATE TABLE memories_meo_confidential (
    user_id TEXT NOT NULL PRIMARY KEY,
    hashed_passcode TEXT NOT NULL,
    master_key TEXT NOT NULL,
    master_key_iv TEXT NOT NULL
)"""
PUT = "INSERT OR REPLACE INTO memories_meo_confidential (user_id, hashed_passcode, master_key, master_key_iv) VALUES ('dummy', ?, ?, ?)"


class Bcrypt(unittest.TestCase):
    def test_the_built_in_engine_reproduces_hashes_made_by_another_implementation(self):
        for passcode, salt, hashed in REFERENCE:
            self.assertEqual(vault.hashpw(passcode, salt.encode()).decode(), hashed, passcode)

    def test_the_passcode_documented_for_the_public_image_verifies_with_every_engine(self):
        for engine in vault.engines():
            self.assertTrue(vault.check(PUBLIC_PASSCODE, PUBLIC_HASH, engine=engine), engine)
            self.assertFalse(vault.check("1148", PUBLIC_HASH, engine=engine), engine)

    def test_the_built_in_engine_is_always_there(self):
        self.assertIn("built in", vault.engines())

    def test_a_passcode_of_any_text_is_checked_as_the_bytes_the_app_hashes(self):
        self.assertTrue(vault.check("\U0001F512 secret 9", REFERENCE[4][2], engine="built in"))
        self.assertTrue(vault.check("", REFERENCE[3][2], engine="built in"))

    def test_text_that_is_not_a_bcrypt_hash_never_matches_and_never_raises(self):
        for bad in ("", "1149", "$2a$06$short", PUBLIC_HASH[:-1], PUBLIC_HASH + "x", "$2a$99$" + PUBLIC_HASH[7:], None, b"\xff\xfe"):
            for engine in vault.engines():
                self.assertFalse(vault.check("1149", bad, engine=engine), (bad, engine))

    def test_the_cost_is_read_from_the_hash(self):
        self.assertEqual(vault.cost_of(PUBLIC_HASH), 6)
        self.assertEqual(vault.cost_of(HASH_4821), 4)
        self.assertIsNone(vault.cost_of("not a hash"))


class Candidates(unittest.TestCase):
    def test_every_four_digit_code_is_tried_exactly_once(self):
        codes = [c for c, _ in vault.four_digit_candidates()]
        self.assertEqual(len(codes), 10000)
        self.assertEqual(sorted(codes), [f"{n:04d}" for n in range(10000)])

    def test_numbers_from_the_account_come_first_then_the_usual_choices(self):
        got = vault.four_digit_candidates(["1987-04-23", "+44 7700 900461", "casey.reed_77"])
        codes = [c for c, _ in got]
        early = codes[:40]
        for code in ("1987", "2304", "0423", "0461"):               # year, day+month, month+day, last digits of the phone
            self.assertIn(code, early, code)
        self.assertLess(codes.index("1987"), codes.index("1234"))
        self.assertLess(codes.index("1234"), codes.index("5830"))    # a usual choice before an arbitrary code
        self.assertEqual(dict(got)["1987"], "from the account's own details")
        self.assertEqual(dict(got)["1234"], "a commonly chosen code")
        self.assertEqual(len(set(codes)), 10000)


class Search(unittest.TestCase):
    def test_finds_the_passcode_and_says_how_many_tries_it_took(self):
        for engine in vault.engines():
            got = vault.search(HASH_4821, [("1111", "x"), ("4821", "a commonly chosen code"), ("9999", "x")], engine=engine)
            self.assertEqual((got["found"], got["tried"], got["basis"], got["cancelled"]), ("4821", 2, "a commonly chosen code", False), engine)
            self.assertEqual(got["engine"], engine)

    def test_a_search_that_finds_nothing_says_so(self):
        got = vault.search(HASH_4821, [("1111", "x"), ("2222", "x")], engine="built in")
        self.assertEqual((got["found"], got["tried"], got["of"], got["cancelled"]), (None, 2, 2, False))

    def test_progress_is_reported_while_it_runs(self):
        seen = []
        vault.search(HASH_0007, ["0005", "0006", "0007", "0008", "0009"], engine="built in", progress=lambda tried, of: seen.append((tried, of)))
        self.assertEqual(seen, [(1, 5), (2, 5), (3, 5)])             # 0007 is the third code
        self.assertEqual([t for t, _ in seen], sorted(t for t, _ in seen))

    def test_it_stops_when_asked_and_reports_how_far_it_got(self):
        stop, seen = threading.Event(), []

        def progress(tried, of):
            seen.append(tried)
            if tried >= 2:
                stop.set()
        got = vault.search(HASH_4821, [(f"{n:04d}", "x") for n in range(200)], engine="built in", progress=progress, stop=stop)
        self.assertEqual((got["cancelled"], got["found"], got["tried"]), (True, None, 2))

    @unittest.skipUnless("bcrypt module" in vault.engines(), "the optional bcrypt module is not installed")
    def test_the_fast_engine_searches_on_several_threads_and_still_finds_it(self):
        codes = vault.four_digit_candidates()
        got = vault.search(HASH_4821, codes, engine="bcrypt module", workers=4)
        self.assertEqual(got["found"], "4821")
        self.assertEqual(got["tried"], [c for c, _ in codes].index("4821") + 1)


class Unwrap(unittest.TestCase):
    def test_the_master_key_unwraps_an_item_key_and_iv(self):
        key, iv = vault.item_key(MASTER_KEY, MASTER_IV, WRAPPED_KEY, WRAPPED_IV)
        self.assertEqual((base64.b64encode(key).decode(), base64.b64encode(iv).decode()), (ITEM_KEY, ITEM_IV))

    def test_base64_with_the_line_break_the_app_stores_is_read_as_well(self):
        key, iv = vault.item_key(MASTER_KEY + "\n", MASTER_IV + "\n", WRAPPED_KEY + "\n", WRAPPED_IV + "\n")
        self.assertEqual(base64.b64encode(key).decode(), ITEM_KEY)

    def test_another_master_key_unwraps_nothing(self):
        self.assertIsNone(vault.item_key(OTHER_KEY, OTHER_IV, WRAPPED_KEY, WRAPPED_IV))

    def test_damaged_values_unwrap_nothing_and_never_raise(self):
        for bad in (None, "", "not base64 !!", WRAPPED_KEY[:-5], "AAAA"):
            self.assertIsNone(vault.item_key(MASTER_KEY, MASTER_IV, bad, WRAPPED_IV), bad)
            self.assertIsNone(vault.item_key(bad, MASTER_IV, WRAPPED_KEY, WRAPPED_IV), bad)


class Records(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vault_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def database(self, first, second=None, delete=False):
        """memories.db as an extraction would hold it.  ``second``: the record is replaced while the first copy is
        still in the main file (the change sits in the write-ahead log).  ``delete``: the record is deleted."""
        work, out = os.path.join(self.tmp, "work"), os.path.join(self.tmp, "databases")
        os.makedirs(work)
        os.makedirs(out)
        path = os.path.join(work, "memories.db")
        con = sqlite3.connect(path)
        con.execute("pragma journal_mode=wal")
        con.execute("pragma wal_autocheckpoint=0")
        con.execute("pragma secure_delete=off")
        con.execute(CREATE)
        con.execute("create table memories_entry(_id text primary key, is_private integer)")
        con.execute(PUT, first)
        con.commit()
        con.execute("pragma wal_checkpoint(truncate)")
        if second:
            con.execute(PUT, second)
            con.commit()
        if delete:
            con.execute("delete from memories_meo_confidential")
            con.commit()
        for suffix in ("", "-wal"):                     # copied while the app still has the database open
            if os.path.exists(path + suffix):
                shutil.copyfile(path + suffix, os.path.join(out, "memories.db" + suffix))
        con.close()
        return os.path.join(out, "memories.db")

    def test_the_live_record_is_read_with_where_it_is(self):
        got = vault.find_records(self.database((HASH_4821, MASTER_KEY + "\n", MASTER_IV + "\n")))
        self.assertEqual(len(got), 1)
        r = got[0]
        self.assertEqual((r["state"], r["hashed_passcode"], r["master_key"], r["master_key_iv"]), ("live", HASH_4821, MASTER_KEY, MASTER_IV))
        self.assertIn("memories.db", r["source"])
        self.assertRegex(r["source"], r"page \d+")

    def test_a_record_replaced_by_a_new_passcode_is_still_found_in_the_main_file(self):
        got = vault.find_records(self.database((HASH_4821, MASTER_KEY + "\n", MASTER_IV + "\n"), (HASH_0007, MASTER_KEY + "\n", MASTER_IV + "\n")))
        by_state = {r["state"]: r for r in got}
        self.assertEqual(sorted(by_state), ["live", "replaced"])
        self.assertEqual(by_state["live"]["hashed_passcode"], HASH_0007)
        self.assertEqual(by_state["replaced"]["hashed_passcode"], HASH_4821)
        self.assertEqual(by_state["replaced"]["master_key"], MASTER_KEY)
        self.assertRegex(by_state["live"]["source"], r"WAL frame \d+")
        self.assertRegex(by_state["replaced"]["source"], r"memories\.db: page \d+")
        self.assertEqual(got[0]["state"], "live", "the live record is listed first")

    def test_a_deleted_record_is_found_in_released_space(self):
        got = vault.find_records(self.database((HASH_4821, MASTER_KEY + "\n", MASTER_IV + "\n"), delete=True))
        self.assertEqual([(r["state"], r["hashed_passcode"], r["master_key"]) for r in got], [("deleted", HASH_4821, MASTER_KEY)])

    def test_each_record_is_listed_once_however_many_copies_exist(self):
        got = vault.find_records(self.database((HASH_4821, MASTER_KEY + "\n", MASTER_IV + "\n"), (HASH_4821, MASTER_KEY + "\n", MASTER_IV + "\n")))
        self.assertEqual(len(got), 1)
        self.assertGreaterEqual(got[0]["copies"], 2)

    def test_a_hash_whose_key_was_overwritten_is_still_reported(self):
        path = os.path.join(self.tmp, "memories.db")      # a database without a write-ahead log: one copy of the record
        con = sqlite3.connect(path)
        con.execute("pragma journal_mode=delete")
        con.execute("pragma secure_delete=off")
        con.execute(CREATE)
        con.execute(PUT, (HASH_4821, MASTER_KEY + "\n", MASTER_IV + "\n"))
        con.commit()
        con.execute("delete from memories_meo_confidential")
        con.commit()
        con.close()
        with open(path, "rb") as fh:
            data = fh.read()
        self.assertEqual(data.count(MASTER_KEY.encode()), 1)
        with open(path, "wb") as fh:                      # later writes reused part of the released space
            fh.write(data.replace(MASTER_KEY.encode()[:20], b"\0" * 20))
        got = vault.find_records(path)
        self.assertEqual([(r["state"], r["hashed_passcode"], r["master_key"]) for r in got], [("deleted", HASH_4821, None)])

    def test_the_values_older_versions_kept_in_preferences_are_read(self):
        prefs = os.path.join(self.tmp, "shared_prefs")
        os.makedirs(prefs)
        with open(os.path.join(prefs, "private_gallery.xml"), "w", encoding="utf-8") as fh:
            fh.write("<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<map>\n"
                     f"    <string name=\"meo_hashed_passcode\">{HASH_0007}</string>\n"
                     f"    <string name=\"meo_master_key\">{MASTER_KEY}&#10;</string>\n"
                     f"    <string name=\"meo_master_iv\">{MASTER_IV}&#10;</string>\n</map>\n")
        got = vault.find_records(os.path.join(self.tmp, "databases", "memories.db"), prefs_dir=prefs)
        self.assertEqual([(r["state"], r["hashed_passcode"], r["master_key"], r["master_key_iv"]) for r in got],
                         [("preferences", HASH_0007, MASTER_KEY, MASTER_IV)])
        self.assertIn("shared_prefs/private_gallery.xml", got[0]["source"])

    def test_a_database_without_the_table_or_a_missing_file_gives_no_records(self):
        self.assertEqual(vault.find_records(os.path.join(self.tmp, "nothing.db")), [])
        path = os.path.join(self.tmp, "other.db")
        sqlite3.connect(path).executescript("create table t(a); insert into t values('x');")
        self.assertEqual(vault.find_records(path), [])


class Kind(unittest.TestCase):
    def test_what_a_search_result_means_is_put_in_words(self):
        self.assertEqual(vault.describe({"found": "4821", "tried": 7, "of": 10000, "cancelled": False}), "a four-digit passcode")
        self.assertIn("16", vault.describe({"found": None, "tried": 10000, "of": 10000, "cancelled": False}))
        self.assertIn("stopped", vault.describe({"found": None, "tried": 40, "of": 10000, "cancelled": True}))


if __name__ == "__main__":
    unittest.main()
