"""The main window opens maximized; self-tests keep a fixed size so their screenshots are comparable."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    import PySide6  # noqa: F401
    HAVE_QT = True
except ImportError:               # the desktop app is optional
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class WindowStart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication, QMainWindow
        cls.app = QApplication.instance() or QApplication([])
        cls.QMainWindow = QMainWindow

    def test_opens_maximized(self):
        from snapinsight.desktop.app import show_main_window
        w = self.QMainWindow()
        show_main_window(w, selftest=False)
        self.assertTrue(w.isMaximized())
        w.close()

    def test_selftest_keeps_its_fixed_size(self):
        from snapinsight.desktop.app import show_main_window
        w = self.QMainWindow()
        w.resize(1480, 940)
        show_main_window(w, selftest=True)
        self.assertFalse(w.isMaximized())
        w.close()
