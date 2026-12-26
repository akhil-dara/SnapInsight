"""Previews of videos are made beside the window, never by it: a page full of videos must not make the window wait."""
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
try:
    import PySide6.QtMultimedia  # noqa: F401
    HAVE_QT = True
except ImportError:               # the desktop app is optional
    HAVE_QT = False

DRILL = r"""
import glob, json, os, sys, threading, time
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from snapinsight.desktop import app as desk
from snapinsight.desktop.media import PosterMaker
from tests_support_window import leave
folder = sys.argv[1]
desk.portable_dir = lambda: folder                       # settings of this drill, not the examiner's own
desk.register_scheme()
app, cache, made = QApplication([]), os.path.join(folder, "cache"), {}
maker = PosterMaker()

def ask(name, **more):
    maker.request(os.path.join(folder, name), cache, lambda path: made.__setitem__(name, [path, threading.current_thread() is threading.main_thread()]), **more)

def until(names):
    end = time.time() + 40
    while not all(n in made for n in names) and time.time() < end:
        loop = QEventLoop(); QTimer.singleShot(20, loop.quit); loop.exec()

out = {}
ask("red.avi")
end = time.time() + 40                                   # the window is busy: it handles no event at all
while not glob.glob(os.path.join(cache, "*.jpg")) and time.time() < end:
    time.sleep(0.02)
out["made while the window was busy"] = bool(glob.glob(os.path.join(cache, "*.jpg")))
until(["red.avi"])
path, in_window = made.get("red.avi", [None, None])
c = QImage(path).pixelColor(20, 20) if path else None
out["first"] = {"colour": [c.red(), c.green(), c.blue()] if c else None, "answered in the window's thread": in_window}
if "wanted" in sys.argv:
    ask("broken.avi"); ask("left.avi", wanted=lambda: False); ask("blue.avi", wanted=lambda: True)
    until(["broken.avi", "blue.avi"])
    out["broken"] = made.get("broken.avi", ["no answer"])[0]
    out["after"] = [bool(made.get("blue.avi", [None])[0]), len(glob.glob(os.path.join(cache, "*.jpg")))]
    maker.close()
    w, answers = desk.MainWindow(), []
    w._resolve_media = lambda params: os.path.join(folder, params["u"])
    w.bridge.answer = lambda key, code, *rest: answers.append([key, code])
    w._native(7, "play", {"u": "red.avi", "title": "a clip"}); w._native(8, "play", {"u": "none.avi"}); w._native(9, "poster", {"u": "none.avi"})
    w.bridge.done.connect(lambda key, code, *rest: answers.append([key, code]))
    end = time.time() + 20
    while len(answers) < 3 and time.time() < end:
        loop = QEventLoop(); QTimer.singleShot(20, loop.quit); loop.exec()
    out["play"] = {"windows": [p.windowTitle() for p in w.players], "answers": sorted(answers)}
    w.close()                                            # closes the player as well
    loop = QEventLoop(); QTimer.singleShot(300, loop.quit); loop.exec()
    out["play"]["left open"] = len(w.players)
print(json.dumps(out))
leave()
"""


def avi(path, bgr, frames=5, w=64, h=48):
    """A video every player can read: uncompressed frames of one colour."""
    chunk = lambda tag, data: tag + struct.pack("<I", len(data)) + data + b"\0" * (len(data) % 2)
    picture = bytes(bgr) * (w * h)
    head = struct.pack("<14I", 100000, len(picture) * 10, 0, 0x10, frames, 0, 1, len(picture), w, h, 0, 0, 0, 0)
    stream = b"vidsDIB " + struct.pack("<IHHIIIIIIII4H", 0, 0, 0, 0, 1, 10, 0, frames, len(picture), 0xFFFFFFFF, 0, 0, 0, w, h)
    form = struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(picture), 0, 0, 0, 0)
    lists = chunk(b"LIST", b"hdrl" + chunk(b"avih", head) + chunk(b"LIST", b"strl" + chunk(b"strh", stream) + chunk(b"strf", form)))
    movi = chunk(b"LIST", b"movi" + chunk(b"00db", picture) * frames)
    index = b"".join(struct.pack("<4sIII", b"00db", 0x10, 4 + k * (8 + len(picture)), len(picture)) for k in range(frames))
    with open(path, "wb") as fh:
        fh.write(chunk(b"RIFF", b"AVI " + lists + movi + chunk(b"idx1", index)))


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class VideoPreviews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        avi(os.path.join(cls.tmp.name, "red.avi"), (0, 0, 255))
        avi(os.path.join(cls.tmp.name, "blue.avi"), (255, 0, 0))
        avi(os.path.join(cls.tmp.name, "left.avi"), (0, 255, 0))
        with open(os.path.join(cls.tmp.name, "broken.avi"), "wb") as fh:
            fh.write(b"this is not a video" * 40)
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=os.pathsep.join([ROOT, os.path.join(ROOT, "tests")]))
        run = subprocess.run([sys.executable, "-W", "ignore", "-c", DRILL, cls.tmp.name, "wanted"], capture_output=True, text=True, env=env, timeout=100)
        lines = run.stdout.strip().splitlines()
        if not lines:
            raise AssertionError(run.stderr[-1500:])
        cls.seen = json.loads(lines[-1])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_a_preview_is_made_while_the_window_is_busy(self):
        self.assertTrue(self.seen["made while the window was busy"])

    def test_the_preview_shows_the_video_and_is_handed_to_the_window(self):
        r, g, b = self.seen["first"]["colour"]
        self.assertTrue(r > 200 and g < 60 and b < 60, (r, g, b))
        self.assertTrue(self.seen["first"]["answered in the window's thread"])

    def test_a_file_that_is_no_video_has_no_preview_and_holds_nothing_up(self):
        self.assertIsNone(self.seen["broken"])
        self.assertTrue(self.seen["after"][0])

    def test_playing_a_video_opens_the_player_and_a_missing_one_is_said_to_be_missing(self):
        self.assertEqual(self.seen["play"]["answers"], [[7, 200], [8, 404], [9, 404]])
        self.assertEqual([t.split(" ")[0:2] for t in self.seen["play"]["windows"]], [["a", "clip"]])
        self.assertEqual(self.seen["play"]["left open"], 0, "the players close with the window")

    def test_a_video_the_reader_has_left_behind_is_skipped(self):
        self.assertEqual(self.seen["after"][1], 2, "one red, one blue; none for the page that was left")


if __name__ == "__main__":
    unittest.main()
