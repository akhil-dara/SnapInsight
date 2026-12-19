"""Examiner-review fixes: custody anchor, import history, friend add times, list 6.10, coverage, report header."""
import contextlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_e2e import build_tree  # noqa: E402

from snapinsight import enums, ingest, verify  # noqa: E402
from snapinsight.case import Case, import_history_of  # noqa: E402
from snapinsight.report import write_report  # noqa: E402


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


class AnchorStatus(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "case.snapinsight.db")
        self.anchor = os.path.join(self.tmp, "custody-anchor.log")
        c = Case(self.path)
        for i in range(3):
            c.custody("step", {"n": i})
        c.close()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_matching_anchor(self):
        c = Case(self.path)
        st = c.anchor_status()
        self.assertEqual((st["state"], st["entries"], st["anchored"]), ("matches", 3, 3))
        self.assertEqual(st["head"], c.custody_head()[1])
        self.assertFalse(st["created_by_backfill"])
        self.assertIsInstance(st["sentence"], str)
        c.close()

    def test_missing_anchor_is_reported_and_not_created_by_reading(self):
        os.remove(self.anchor)
        c = Case(self.path)
        st = c.anchor_status()
        self.assertEqual((st["state"], st["entries"], st["anchored"]), ("missing", 3, 0))
        self.assertTrue(c.verify_custody())               # verify_custody keeps its meaning: a missing anchor is not a failure
        self.assertFalse(os.path.exists(self.anchor), "only writing to the log may create the anchor")
        c.close()

    def test_first_write_backfills_the_anchor_and_anchors_its_own_entry(self):
        os.remove(self.anchor)
        c = Case(self.path)
        c.custody("verify", {"ok": True})
        rows = c.db.execute("select action, detail from custody order by seq").fetchall()
        self.assertEqual([r[0] for r in rows], ["step", "step", "step", "custody-anchor-created", "verify"])
        self.assertEqual(json.loads(rows[3][1]), {"from_existing_entries": 3,
                         "note": "anchors the log as it stood; earlier changes cannot be detected"})
        with open(self.anchor, encoding="utf-8") as fh:
            lines = [ln.split("\t") for ln in fh.read().splitlines()]
        self.assertEqual([ln[0] for ln in lines], ["1", "2", "3", "4", "5"])
        self.assertEqual(lines[3][2], "custody-anchor-created")
        st = c.anchor_status()
        self.assertEqual((st["state"], st["entries"], st["anchored"], st["created_by_backfill"]), ("matches", 5, 5, True))
        self.assertTrue(c.verify_custody())
        c.close()

    def test_an_existing_anchor_is_not_backfilled_again(self):
        c = Case(self.path)
        c.custody("more")
        self.assertEqual(c.db.execute("select count(*) from custody where action='custody-anchor-created'").fetchone()[0], 0)
        c.close()

    def test_cut_chain_is_a_mismatch(self):
        db = sqlite3.connect(self.path)
        db.execute("delete from custody where seq=3")
        db.commit()
        db.close()
        c = Case(self.path)
        self.assertEqual(c.anchor_status()["state"], "mismatch")
        self.assertFalse(c.verify_custody())
        c.close()

    def test_altered_anchor_line_is_a_mismatch(self):
        with open(self.anchor, encoding="utf-8") as fh:
            text = fh.read()
        with open(self.anchor, "w", encoding="utf-8") as fh:
            fh.write(text.replace("\tstep\t", "\tstep\t0", 1))
        c = Case(self.path)
        self.assertEqual(c.anchor_status()["state"], "mismatch")
        c.close()

    def test_a_broken_chain_is_not_given_a_clean_anchor(self):
        os.remove(self.anchor)
        db = sqlite3.connect(self.path)
        db.execute("update custody set detail='x' where seq=2")
        db.commit()
        db.close()
        c = Case(self.path)
        c.custody("verify", {})
        self.assertFalse(os.path.exists(self.anchor) and "custody-anchor-created" in open(self.anchor, encoding="utf-8").read())
        self.assertFalse(c.verify_custody())
        c.close()

    def test_verify_prints_the_anchor_state(self):
        tmp = tempfile.mkdtemp()
        try:
            ev = build_tree(tmp)
            cp = quiet(ingest.run, ev, os.path.join(tmp, "case"), {}, logger=lambda m: None)
            os.remove(os.path.join(tmp, "case", "custody-anchor.log"))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertTrue(verify.verify(cp))
            text = out.getvalue()
            self.assertIn("Custody anchor: MISSING", text)
            self.assertIn("Custody anchor now: MATCHES", text)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ImportHistory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.ev = build_tree(cls.tmp)
        cls.case_dir = os.path.join(cls.tmp, "case")
        cls.path = quiet(ingest.run, cls.ev, cls.case_dir, {}, logger=lambda m: None)
        cls.after_first = cls.snapshot(cls.path)
        quiet(ingest.run, cls.ev, cls.case_dir, {"append": True}, logger=lambda m: None, stages=["timeline"])
        cls.after_second = cls.snapshot(cls.path)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def snapshot(path):
        con = sqlite3.connect(path)
        r = {"custody": con.execute("select seq, ts, action, detail from custody order by seq").fetchall(),
             "meta": dict(con.execute("select key, value from meta"))}
        con.close()
        return r

    def actions(self, snap):
        return [r[2] for r in snap["custody"]]

    def test_first_run_is_a_creation(self):
        a = self.actions(self.after_first)
        self.assertEqual(a[:2], ["case-created", "evidence-hashed"])
        for k in ("first_ingested_utc", "last_processed_utc", "first_ingest_version", "last_processed_version"):
            self.assertTrue(self.after_first["meta"].get(k), k)

    def test_a_rerun_is_not_a_second_creation_or_a_second_hashing(self):
        a = self.actions(self.after_second)
        self.assertEqual(a.count("case-created"), 1)
        self.assertEqual(a.count("evidence-hashed"), 1)
        self.assertEqual(a.count("case-reprocessed"), 1)
        self.assertEqual(a.count("evidence-manifest-reused"), 1)

    def test_rerun_entries_say_what_happened(self):
        by = {r[2]: json.loads(r[3]) for r in self.after_second["custody"]}
        self.assertEqual(by["case-reprocessed"]["stages"], ["timeline"])
        n = self.after_first["meta"]["evidence_file_count"]
        self.assertEqual(by["evidence-manifest-reused"]["files"], int(n))
        self.assertEqual(by["evidence-manifest-reused"]["note"], "files not re-read")

    def test_first_is_kept_and_last_moves(self):
        m1, m2 = self.after_first["meta"], self.after_second["meta"]
        self.assertEqual(m1["first_ingested_utc"], m2["first_ingested_utc"])
        self.assertEqual(m1["first_ingest_version"], m2["first_ingest_version"])
        self.assertGreater(m2["last_processed_utc"], m1["last_processed_utc"])

    def test_first_ingested_is_backfilled_from_the_earliest_custody_entry(self):
        con = sqlite3.connect(self.path)
        con.execute("delete from meta where key in ('first_ingested_utc','first_ingest_version')")
        con.commit()
        hist = import_history_of(con)               # a read of a case made before the keys existed
        self.assertEqual(hist["first_ingested_utc"], self.after_first["custody"][0][1])
        self.assertEqual(hist["first_ingest_version"], json.loads(self.after_first["custody"][0][3])["version"])
        self.assertGreaterEqual(hist["times_processed"], 2)
        con.close()
        # and a later run writes the keys back from the custody log, not from the clock
        quiet(ingest.run, self.ev, self.case_dir, {"append": True}, logger=lambda m: None, stages=["timeline"])
        con = sqlite3.connect(self.path)
        self.assertEqual(dict(con.execute("select key, value from meta"))["first_ingested_utc"], self.after_first["custody"][0][1])
        con.close()


class FriendAddTimes(unittest.TestCase):
    """addedTimestamp (owner added them) and reverseAddedTimestamp (they added the owner) are separate columns."""

    def test_columns_are_mapped_one_to_one_even_when_equal(self):
        tmp = tempfile.mkdtemp()
        try:
            ev = build_tree(tmp)
            m = sqlite3.connect(os.path.join(ev, "databases", "main.db"))
            m.execute("insert into Friend values(3,'11111111-1111-4111-8111-111111111111','f3',2,'F3',0,1690000005000,1690000005000,0,0,null,null,null)")
            m.execute("insert into Friend values(4,'22222222-2222-4222-8222-222222222222','f4',2,'F4',0,1690000005000,1690000009000,0,0,null,null,null)")
            m.execute("insert into Friend values(5,'33333333-3333-4333-8333-333333333333','f5',2,'F5',6,0,1690000007000,0,0,null,null,null)")
            m.commit()
            m.close()
            cp = quiet(ingest.run, ev, os.path.join(tmp, "case"), {}, logger=lambda m: None)
            con = sqlite3.connect(cp)
            got = {r[0][:2]: r[1:] for r in con.execute("select user_id, added_ts, added_me_ts from users")}
            self.assertEqual(got["11"], (1690000005000, 1690000005000))     # equal in the evidence, equal in the case
            self.assertEqual(got["22"], (1690000005000, 1690000009000))
            self.assertEqual(got["33"], (None, 1690000007000))
            con.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ListSixTen(unittest.TestCase):
    def test_it_is_not_called_screenshotted_by(self):
        name, basis, why = enums.METADATA_LISTS[10]
        self.assertNotIn("screenshot", name)
        self.assertEqual(basis, "INFER")
        self.assertIn("not proven", why)
        self.assertNotIn("screenshotted_by", [v[0] for v in enums.METADATA_LISTS.values()])


class Coverage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.ev = build_tree(cls.tmp)
        with open(os.path.join(cls.ev, "files", "decoy.bin") if os.path.isdir(os.path.join(cls.ev, "files")) else
                  os.path.join(cls.ev, "decoy.bin"), "wb") as fh:
            fh.write(b"\x00\x01nothing reads this\x02" * 20)
        cls.path = quiet(ingest.run, cls.ev, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def parsed(self):
        con = sqlite3.connect(self.path)
        d = dict(con.execute("select relpath, parsed_by from evidence_files"))
        con.close()
        return d

    def test_files_a_stage_opened_are_recorded_with_the_stage(self):
        d = self.parsed()
        self.assertIn("messaging", (d["databases/arroyo.db"] or "").split(","))
        self.assertIn("people", (d["databases/main.db"] or "").split(","))
        self.assertIn("account", (d["shared_prefs/identity_persistent_store.xml"] or "").split(","))

    def test_a_file_no_stage_opened_stays_unparsed(self):
        d = self.parsed()
        decoy = [r for r in d if r.endswith("decoy.bin")]
        self.assertEqual(len(decoy), 1)
        self.assertIsNone(d[decoy[0]])
        self.assertTrue(all(v for v in d.values() if v is not None), "no empty parsed_by")

    def test_category_counts_add_up(self):
        from snapinsight.evidence import coverage
        con = sqlite3.connect(self.path)
        cov = coverage(con)
        total = con.execute("select count(*), count(parsed_by) from evidence_files").fetchone()
        con.close()
        self.assertEqual(sum(c["files"] for c in cov), total[0])
        self.assertEqual(sum(c["parsed"] for c in cov), total[1])
        self.assertGreater(total[1], 0)
        self.assertLess(total[1], total[0])

    def test_rerunning_a_stage_does_not_repeat_it(self):
        quiet(ingest.run, self.ev, os.path.join(self.tmp, "case"), {"append": True}, logger=lambda m: None, stages=["people"])
        by = self.parsed()["databases/main.db"].split(",")
        self.assertEqual(len(by), len(set(by)))


class ReportHeader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.ev = build_tree(cls.tmp)
        cls.path = quiet(ingest.run, cls.ev, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def report(self):
        out = write_report(self.path, os.path.join(self.tmp, "r.html"))
        with open(out, encoding="utf-8") as fh:
            html = fh.read()
        a = html.index("id='ev'")
        return html[a:html.index("id='acct'")]

    def test_acquisition_section_without_case_details(self):
        sec = self.report()
        self.assertNotIn("Case number", sec)
        self.assertIn("com.snapchat.android", sec)
        self.assertIn("First ingested", sec)
        self.assertIn("Last processed", sec)
        self.assertIn("not run since intake", sec)
        self.assertIn("Custody anchor", sec)
        self.assertIn("matches", sec)
        self.assertIn("Coverage", sec)
        self.assertNotIn(self.tmp, sec)
        self.assertNotIn(self.tmp.replace("\\", "/"), sec)

    def test_case_number_examiner_and_verification(self):
        con = sqlite3.connect(self.path)
        con.execute("insert or replace into meta values('case_number','CN-2026-0042')")
        con.execute("insert or replace into meta values('examiner','A. Examiner')")
        con.commit()
        con.close()
        quiet(verify.verify, self.path)
        sec = self.report()
        self.assertIn("CN-2026-0042", sec)
        self.assertIn("A. Examiner", sec)
        self.assertIn("Verification", sec)
        self.assertIn("evidence identical to intake", sec)
        self.assertNotIn("not run since intake", sec)
        self.assertNotIn(self.tmp, sec)

    def test_reading_the_report_does_not_write_to_the_case(self):
        before = os.path.getmtime(self.path)
        n = sqlite3.connect(self.path).execute("select count(*) from custody").fetchone()[0]
        self.report()
        self.assertEqual(sqlite3.connect(self.path).execute("select count(*) from custody").fetchone()[0], n)
        self.assertEqual(os.path.getmtime(self.path), before)


if __name__ == "__main__":
    unittest.main()
