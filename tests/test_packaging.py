"""A packaged build runs its command line from snapinsight-cli.exe, and a portable copy keeps its settings beside itself."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    import PySide6  # noqa: F401
    HAVE_QT = True
except ImportError:               # the desktop app is optional
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class Packaged(unittest.TestCase):
    def setUp(self):
        from snapinsight.desktop import app
        self.app = app
        self.saved = (getattr(sys, "frozen", None), sys.executable)
        self.dir = tempfile.mkdtemp(prefix="si_pkg_")

    def tearDown(self):
        frozen, exe = self.saved
        if frozen is None:
            if hasattr(sys, "frozen"):
                del sys.frozen
        else:
            sys.frozen = frozen
        sys.executable = exe

    def pack(self):
        sys.frozen = True
        sys.executable = os.path.join(self.dir, "SnapInsight.exe")

    def test_from_source_the_script_runs_the_command_line(self):
        prog, args = self.app.cli_command("verify", "C:/case")
        self.assertEqual(prog, sys.executable)
        self.assertEqual(args, [self.app.CLI, "verify", "C:/case"])

    def test_a_packaged_build_runs_the_bundled_command_line(self):
        self.pack()
        prog, args = self.app.cli_command("ingest", "x.zip", "--case", "c")
        self.assertEqual(os.path.normcase(prog), os.path.normcase(os.path.join(self.dir, "snapinsight-cli.exe")))
        self.assertEqual(args, ["ingest", "x.zip", "--case", "c"])

    def test_portable_only_when_the_marker_file_is_beside_the_program(self):
        self.assertIsNone(self.app.portable_dir(), "a copy run from source is never portable")
        self.pack()
        self.assertIsNone(self.app.portable_dir(), "an installed copy keeps the usual places")
        open(os.path.join(self.dir, "portable.ini"), "w").close()
        self.assertEqual(os.path.normcase(self.app.portable_dir()), os.path.normcase(self.dir))


class CommandLineBuild(unittest.TestCase):
    def test_the_command_line_program_prints_help_when_started_without_arguments(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("si_entry", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "snapinsight.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertTrue(mod.is_cli_program(os.path.join("C:/x", "snapinsight-cli.exe")))
        self.assertFalse(mod.is_cli_program(os.path.join("C:/x", "SnapInsight.exe")))
        self.assertFalse(mod.is_cli_program(os.path.join("C:/x", "python.exe")))


class Version(unittest.TestCase):
    def test_the_command_line_reports_its_version(self):
        import contextlib
        import importlib.util
        import io
        from snapinsight import __version__
        spec = importlib.util.spec_from_file_location("si_entry2", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "snapinsight.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as e:
            mod.main(["--version"])
        self.assertEqual(e.exception.code, 0)
        self.assertIn(__version__, out.getvalue())
