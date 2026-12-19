"""The video player window sizes itself to the video and to the screen it opens on."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    import PySide6  # noqa: F401
    HAVE_QT = True
except ImportError:               # the desktop app is optional
    HAVE_QT = False
if HAVE_QT:
    from snapinsight.desktop.media import fit_player_size, FRAME_ALLOWANCE


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class PlayerSize(unittest.TestCase):
    SCREEN = (1536, 816)          # a 1920x1080 laptop at 125 % scaling, taskbar excluded
    CHROME, MIN_W = 104, 420

    def check(self, vw, vh, screen=SCREEN):
        w, h = fit_player_size(vw, vh, screen[0], screen[1], self.CHROME, self.MIN_W)
        self.assertLessEqual(h + FRAME_ALLOWANCE, screen[1], "the whole window, controls included, fits on the screen")
        self.assertLessEqual(w, screen[0])
        self.assertGreaterEqual(w, self.MIN_W, "the controls are never squeezed")
        return w, h - self.CHROME

    def test_portrait_snap_fits_without_wide_black_bars(self):
        w, video_h = self.check(720, 1280)
        self.assertGreater(video_h, 500, "a portrait snap is shown at a useful size")
        self.assertLessEqual(w, max(self.MIN_W, round(video_h * 720 / 1280) + 2), "no wider than the video needs")

    def test_landscape_video_keeps_its_shape(self):
        w, video_h = self.check(1920, 1080)
        self.assertAlmostEqual(w / video_h, 1920 / 1080, delta=0.03)

    def test_small_screen_and_tiny_video(self):
        self.check(720, 1280, screen=(1280, 680))
        w, video_h = self.check(240, 320)
        self.assertLessEqual(video_h, 640, "a tiny clip is enlarged at most twice")


if __name__ == "__main__":
    unittest.main()
