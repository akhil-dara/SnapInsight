"""Hardening of the case file, verification, archive intake, export, downloads and the smaller parsers.

Each test builds its own crafted input in a temporary folder; no real evidence is used."""
import base64
import contextlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_e2e import build_tree  # noqa: E402

from snapinsight import evidence, ingest, remote, report  # noqa: E402
from snapinsight import verify as verify_mod  # noqa: E402
from snapinsight.case import Case  # noqa: E402
from snapinsight.parsers import people, timeline  # noqa: E402


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


class CustodyAnchor(unittest.TestCase):
    """The custody chain is mirrored in an append-only file beside the case, so cutting or rewriting it shows."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "case.snapinsight.db")
        c = Case(self.path)
        for i in range(3):
            c.custody("step", {"n": i})
        c.close()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_intact_chain_verifies(self):
        c = Case(self.path)
        self.assertTrue(c.verify_custody())
        self.assertEqual(c.custody_head()[0], 3)
        c.close()

    def test_cutting_the_last_entries_is_detected(self):
        db = sqlite3.connect(self.path)
        db.execute("delete from custody where seq = (select max(seq) from custody)")
        db.commit()
        db.close()
        c = Case(self.path)
        self.assertFalse(c.verify_custody(), "a chain that lost its last entry must not verify")
        c.close()

    def test_a_recomputed_chain_is_detected(self):
        import hashlib
        db = sqlite3.connect(self.path)
        rows = db.execute("select seq, ts, action, detail from custody order by seq").fetchall()
        prev = "0" * 64
        for seq, ts, action, detail in rows:          # rewrite every entry and recompute every hash
            detail = detail.replace('"n"', '"m"')
            h = hashlib.sha256(f"{prev}|{ts}|{action}|{detail}".encode()).hexdigest()
            db.execute("update custody set detail=?, prev_hash=?, hash=? where seq=?", (detail, prev, h, seq))
            prev = h
        db.commit()
        db.close()
        c = Case(self.path)
        self.assertFalse(c.verify_custody(), "a fully recomputed chain must disagree with the anchor file")
        c.close()

    def test_a_case_from_before_the_anchor_still_verifies(self):
        os.remove(os.path.join(self.tmp, "custody-anchor.log"))
        c = Case(self.path)
        self.assertTrue(c.verify_custody())
        c.close()


class ArtifactColumnNames(unittest.TestCase):
    def test_a_column_name_with_a_quote_is_stored(self):
        tmp = tempfile.mkdtemp()
        try:
            c = Case(os.path.join(tmp, "c.db"))
            c.add_artifact("odd", "Odd", "Test", [{'a"b': 1, "plain": "x"}])
            got = c.db.execute('select "a""b", plain from a_odd').fetchone()
            self.assertEqual(got, (1, "x"))
            c.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class VerifyEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.evidence = build_tree(cls.tmp)
        cls.case_path = ingest.run(cls.evidence, os.path.join(cls.tmp, "case"), {}, logger=lambda m: None)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def copy_case(self):
        d = tempfile.mkdtemp(dir=self.tmp)
        for f in os.listdir(os.path.dirname(self.case_path)):
            src = os.path.join(os.path.dirname(self.case_path), f)
            if os.path.isfile(src):
                shutil.copy(src, d)
        return os.path.join(d, os.path.basename(self.case_path))

    def test_untouched_evidence_verifies(self):
        self.assertTrue(quiet(verify_mod.verify, self.copy_case()))

    def test_a_rewritten_manifest_does_not_verify(self):
        path = self.copy_case()
        db = sqlite3.connect(path)
        rel = db.execute("select relpath from evidence_files limit 1").fetchone()[0]
        db.execute("update evidence_files set sha256=? where relpath=?", ("0" * 64, rel))
        db.commit()
        db.close()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ok = verify_mod.verify(path)
        self.assertFalse(ok)
        self.assertIn("seal", out.getvalue().lower())

    def test_a_broken_custody_chain_does_not_verify(self):
        path = self.copy_case()
        db = sqlite3.connect(path)
        db.execute("update custody set detail='{}' where seq=(select min(seq) from custody)")
        db.commit()
        db.close()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ok = verify_mod.verify(path)
        self.assertFalse(ok)
        self.assertIn("custody", out.getvalue().lower())

    def test_the_result_says_what_was_checked_when_the_archive_was_not_hashed(self):
        path = self.copy_case()
        src = os.path.join(self.tmp, "x.zip")
        with zipfile.ZipFile(src, "w") as z:
            z.writestr("a.txt", b"a")
        db = sqlite3.connect(path)
        db.execute("insert or replace into meta values('evidence_source', ?)", (json.dumps({"archive": src, "sha256": None}),))
        db.commit()
        db.close()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            verify_mod.verify(path)
        self.assertIn("working folder only", out.getvalue())


class ExportPackage(VerifyEvidence):
    """Re-uses the ingested synthetic case of VerifyEvidence."""

    def test_untouched_evidence_verifies(self):
        pass

    test_a_rewritten_manifest_does_not_verify = test_a_broken_custody_chain_does_not_verify = test_untouched_evidence_verifies
    test_the_result_says_what_was_checked_when_the_archive_was_not_hashed = test_untouched_evidence_verifies

    def test_the_package_does_not_carry_local_folder_paths(self):
        from snapinsight import export_package
        out = os.path.join(self.tmp, "exp")
        os.makedirs(out, exist_ok=True)
        res = export_package.build(self.copy_case(), out)
        root = res["path"]
        info = json.load(open(os.path.join(root, "manifest.json"), encoding="utf-8"))
        for key in ("case", "evidence"):
            self.assertNotIn("/", (info.get(key) or "").replace("\\", "/"), f"{key} is a name, not a path")
        tmp = os.path.normcase(self.tmp).replace("\\", "/")
        for f in ("manifest.json", "README.txt", "index.html", "integrity.html"):
            text = open(os.path.join(root, f), encoding="utf-8").read()
            self.assertNotIn(tmp, os.path.normcase(text).replace("\\\\", "/").replace("\\", "/"), f)
        self.assertGreater(info["custody"]["entries"], 0)
        self.assertRegex(info["custody"]["head_sha256"], r"^[0-9a-f]{64}$")

    def test_media_of_unknown_type_is_written_as_bin(self):
        from snapinsight import export_package
        out = os.path.join(self.tmp, "pkg")
        os.makedirs(out, exist_ok=True)
        page = os.path.join(self.tmp, "trap.html")
        with open(page, "w") as fh:
            fh.write("<script>alert(1)</script>")
        pkg = export_package.Package(type("A", (), {"root": self.tmp})(), out, None, True, lambda s: None)
        for hint in ("", "unknown", "html"):
            pkg.copied.clear()
            self.assertTrue(pkg.copy(page, hint)["rel"].endswith(".bin"), hint)
        jpg = os.path.join(self.tmp, "real.dat")
        with open(jpg, "wb") as fh:
            fh.write(b"\xff\xd8\xff\xe0" + b"x" * 64)
        self.assertTrue(pkg.copy(jpg, "")["rel"].endswith(".jpg"))


class FolderIntake(unittest.TestCase):
    def test_symbolic_links_in_the_evidence_folder_are_not_followed(self):
        tmp = tempfile.mkdtemp()
        try:
            root = os.path.join(tmp, "ev")
            os.makedirs(root)
            outside = os.path.join(tmp, "outside.txt")
            with open(outside, "w") as fh:
                fh.write("not evidence")
            with open(os.path.join(root, "real.txt"), "w") as fh:
                fh.write("evidence")
            try:
                os.symlink(outside, os.path.join(root, "link.txt"))
            except (OSError, NotImplementedError):
                self.skipTest("this system does not allow creating symbolic links")
            self.assertEqual([r for r, _ in evidence.iter_files(root)], ["real.txt"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ArchiveLimits(unittest.TestCase):
    PKG = "data/data/com.snapchat.android/"

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.zip = os.path.join(self.tmp, "ev.zip")
        with zipfile.ZipFile(self.zip, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(self.PKG + "databases/a.db", b"\0" * 2_000_000)      # compresses to a few KB
            z.writestr(self.PKG + "shared_prefs/b.xml", b"<map/>")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_prepare(self):
        return evidence.prepare_input(self.zip, os.path.join(self.tmp, "case"), hash_archive=False)

    def test_an_archive_that_expands_far_beyond_its_size_is_stopped(self):
        with mock.patch.object(evidence, "MAX_EXPANSION_RATIO", 10), mock.patch.object(evidence, "EXPANSION_FLOOR", 100_000):
            root, info = self.run_prepare()
        self.assertIsNone(root)
        self.assertIn("expands", info["error"])

    def test_extraction_stops_when_the_case_drive_is_full(self):
        usage = shutil.disk_usage(self.tmp)
        tiny = type(usage)(usage.total, usage.total - 1000, 1000)
        with mock.patch.object(evidence.shutil, "disk_usage", return_value=tiny):
            root, info = self.run_prepare()
        self.assertIsNone(root)
        self.assertIn("free space", info["error"])

    def test_too_many_members_are_refused(self):
        with mock.patch.object(evidence, "MAX_MEMBERS", 1):
            root, info = self.run_prepare()
        self.assertIsNone(root)
        self.assertIn("files", info["error"])

    def test_a_normal_archive_still_extracts(self):
        root, info = self.run_prepare()
        self.assertTrue(root and os.path.isdir(root))
        self.assertEqual(info["files_extracted"], 2)


class SmallParsers(unittest.TestCase):
    def test_birthday_of_the_wrong_type_does_not_raise(self):
        self.assertEqual(people.birthday("abc"), "raw abc")
        self.assertEqual(people.birthday(3.5), "raw 3.5")
        self.assertEqual(people.birthday((7 << 32) | 22), "22 Jul")

    def test_timeline_skips_users_with_non_numeric_times(self):
        tmp = tempfile.mkdtemp()
        try:
            c = Case(os.path.join(tmp, "c.db"))
            c.db.execute("insert into users(user_id, username, added_ts, added_me_ts) values('u1','a','abc', 1700000000000)")
            c.db.execute("insert into users(user_id, username, added_ts) values('u2','b', 1700000000000)")
            c.db.execute("insert into conversations(conv_id, created_ts) values('c1', 'x')")
            ctx = type("Ctx", (), {"case": c, "log": staticmethod(lambda m: None)})()
            st = timeline.parse(ctx)
            self.assertEqual(st.get("owner_added"), 1)
            self.assertEqual(st.get("added_owner"), 1)
            c.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_report_time_of_an_impossible_value_is_blank(self):
        self.assertEqual(report.ts(10 ** 30), "")
        self.assertEqual(report.ts("soon"), "")
        self.assertEqual(report.ts(float("inf")), "")
        self.assertTrue(report.ts(1700000000000).startswith("2023-"))


class AccountStage(unittest.TestCase):
    def test_a_malformed_timestamp_does_not_lose_the_rest_of_the_account(self):
        tmp = tempfile.mkdtemp()
        try:
            ev = build_tree(tmp)
            app = ev if os.path.isdir(os.path.join(ev, "shared_prefs")) else os.path.join(ev, "data", "data", "com.snapchat.android")
            with open(os.path.join(app, "shared_prefs", "identity_persistent_store.xml"), "w", encoding="utf-8") as fh:
                fh.write('<?xml version="1.0" encoding="utf-8"?><map>'
                         '<string name="LAST_LOGGED_IN_USERNAME">someone</string>'
                         '<string name="INSTALL_ON_DEVICE_TIMESTAMP">not-a-number</string></map>')
            path = ingest.run(ev, os.path.join(tmp, "case"), {}, logger=lambda m: None)
            db = sqlite3.connect(path)
            got = dict(db.execute("select key, value from a_account_summary"))
            db.close()
            self.assertEqual(got.get("username"), "someone")
            self.assertNotIn("app_installed_ms", got)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class DownloadLimits(unittest.TestCase):
    def test_a_body_larger_than_the_cap_is_refused(self):
        class R:
            headers = {}

            def __init__(self, data):
                self.f = io.BytesIO(data)

            def read(self, n=-1):
                return self.f.read(n)
        with self.assertRaises(ValueError):
            remote.read_capped(R(b"x" * 5000), 1000)
        self.assertEqual(remote.read_capped(R(b"x" * 500), 1000), b"x" * 500)

    def test_a_stated_length_over_the_cap_is_refused_before_reading(self):
        class R:
            headers = {"Content-Length": "999999999999"}

            def read(self, n=-1):
                raise AssertionError("must not read")
        with self.assertRaises(ValueError):
            remote.read_capped(R(), 1000)


class RecoveredFileNames(unittest.TestCase):
    def test_two_media_ids_that_clean_to_the_same_name_get_their_own_files(self):
        from test_remote import IV, JPEG, KEY, encrypt
        tmp = tempfile.mkdtemp()
        try:
            store = remote.RemoteStore(tmp)
            buckets = [("cf-st.sc-cdn.net", "o", "B1")]
            paths = []
            for mid, body in (("MEDIA.ID.ONE", JPEG), ("MEDIA/ID/ONE", JPEG + b"\x01" * 32)):
                item = {"media_id": mid, "key_b64": base64.b64encode(KEY).decode(), "iv_b64": base64.b64encode(IV).decode(),
                        "url": "https://cf-st.sc-cdn.net/o/MEDIAIDONE?bo=Z&uc=4"}
                ct = encrypt(KEY, IV, body)
                rec = remote.fetch_one(store, item, buckets, get=lambda u, ct=ct: (200, ct, {}))
                self.assertEqual(rec["status"], "recovered")
                paths.append(rec["path"])
            self.assertNotEqual(paths[0], paths[1])
            with open(os.path.join(store.dir, paths[0]), "rb") as fh:
                self.assertEqual(fh.read(), JPEG, "the first file is not overwritten by the second")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_bundle_total_is_capped(self):
        from test_remote import IV, JPEG, KEY, encrypt
        tmp = tempfile.mkdtemp()
        try:
            store = remote.RemoteStore(tmp)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for i in range(4):
                    z.writestr(f"media~{i}", JPEG + b"\0" * 6000)
            item = {"media_id": "BUNDLEID", "key_b64": base64.b64encode(KEY).decode(), "iv_b64": base64.b64encode(IV).decode(),
                    "url": "https://cf-st.sc-cdn.net/o/BUNDLEID?bo=Z&uc=4"}
            ct = encrypt(KEY, IV, buf.getvalue())
            with mock.patch.object(remote, "MAX_BUNDLE_TOTAL", 14_000):
                rec = remote.fetch_one(store, item, [("cf-st.sc-cdn.net", "o", "B1")], get=lambda u: (200, ct, {}))
            mem = json.loads(rec["members"])
            self.assertEqual(sum(1 for m in mem if m["path"]), 2, "members past the total cap are recorded, not unpacked")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ReleaseWorkflows(unittest.TestCase):
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def read(self, name):
        with open(os.path.join(self.ROOT, ".github", "workflows", name), encoding="utf-8") as fh:
            return fh.read()

    def test_workflows_pin_actions_and_dependencies(self):
        import re
        for name in ("ci.yml", "release.yml"):
            text = self.read(name)
            self.assertRegex(text, r"(?m)^permissions:\s*\n\s+contents: read", f"{name}: default token is read-only")
            for use in re.findall(r"uses:\s*(\S+)", text):
                self.assertRegex(use, r"@[0-9a-f]{40}$", f"{name}: {use} is pinned to a commit")
            self.assertIn("--require-hashes", text, f"{name}: installs only hash-locked packages")
            self.assertIn("persist-credentials: false", text)

    def test_release_write_token_is_only_in_the_publish_job(self):
        text = self.read("release.yml")
        jobs = text.split("\n  publish:")
        self.assertEqual(len(jobs), 2, "a separate publish job")
        self.assertNotIn("contents: write", jobs[0])
        self.assertIn("contents: write", jobs[1])
        self.assertNotIn("pip install", jobs[1], "nothing is installed where the write token is")
        self.assertNotIn("tests/requirements.txt", text, "what only the tests need never reaches the release build")

    def test_every_third_party_module_the_build_bundles_has_its_licence_collected(self):
        """A module named in the build's own list ships in the package, so its licence must ship too."""
        import importlib.util
        import re
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        spec = importlib.util.spec_from_file_location("third_party_licenses", os.path.join(root, "tools", "third_party_licenses.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        collected = {re.sub(r"[-_.]+", "-", d).lower() for d in mod.DISTRIBUTIONS}
        with open(os.path.join(root, "snapinsight.spec"), encoding="utf-8") as fh:
            hidden = fh.read().split("hidden = ", 1)[1].split("]", 1)[0]
        bundled = {m.split(".")[0].lower() for m in re.findall(r'"([A-Za-z0-9_.]+)"', hidden)} - {"snapinsight"}
        for module in sorted(bundled):
            self.assertTrue(any(d == module or d.startswith(module + "-") or d.startswith(module) for d in collected),
                            f"the build bundles {module}; its licence is not collected")

    def test_lock_file_has_a_hash_for_every_package(self):
        import re
        for file, packages in (("requirements-lock.txt", 5), (os.path.join("tests", "requirements.txt"), 1)):
            with open(os.path.join(self.ROOT, file), encoding="utf-8") as fh:
                text = fh.read()
            self.assertGreaterEqual(len(re.findall(r"(?m)^([A-Za-z0-9_.\-]+)==", text)), packages)
            for block in re.split(r"(?m)^(?=[A-Za-z0-9_.\-]+==)", text):
                if "==" in block.split("\n")[0]:
                    self.assertIn("--hash=sha256:", block, file)


if __name__ == "__main__":
    unittest.main()


class AudioFromTheServer(unittest.TestCase):
    """A voice note downloaded from the server is recognised in the audio formats Snapchat and Android use."""

    def test_audio_formats_are_recognised(self):
        self.assertEqual(remote.sniff(b"OggS\x00\x02" + b"\x00" * 40), "ogg")
        self.assertEqual(remote.sniff(b"\xff\xf1\x50\x80" + b"\x00" * 40), "aac")
        self.assertEqual(remote.sniff(b"ID3\x04\x00" + b"\x00" * 40), "mp3")
        self.assertEqual(remote.sniff(b"#!AMR\n" + b"\x00" * 40), "amr")
        self.assertEqual(remote.sniff(b"\x1aE\xdf\xa3" + b"\x00" * 40), "webm")
        self.assertEqual(remote.sniff(b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 40), "mp4")
        self.assertEqual(remote.sniff(b"\x00" * 44), "unknown")

    def test_a_voice_note_is_recovered_not_rejected(self):
        from test_remote import IV, KEY, encrypt
        tmp = tempfile.mkdtemp()
        try:
            store = remote.RemoteStore(tmp)
            ogg = b"OggS\x00\x02" + b"opus-voice" * 40
            item = {"media_id": "VOICEIDVOICEIDVOICEID", "key_b64": base64.b64encode(KEY).decode(), "iv_b64": base64.b64encode(IV).decode(),
                    "url": "https://cf-st.sc-cdn.net/o/VOICEIDVOICEIDVOICEID?bo=Z&uc=4"}
            rec = remote.fetch_one(store, item, [("cf-st.sc-cdn.net", "o", "B1")], get=lambda u: (200, encrypt(KEY, IV, ogg), {}))
            self.assertEqual((rec["status"], rec["type"]), ("recovered", "ogg"))
            self.assertTrue(rec["path"].endswith(".ogg"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
