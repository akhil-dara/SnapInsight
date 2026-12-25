"""Native video for the desktop app.

The embedded page engine ships without the H.264 and AAC decoders, and every Snapchat video is H.264,
so a <video> element can never play one.  Qt's own multimedia backend can.  This module provides

* ``PosterMaker`` - the first decodable frame of a video as a JPEG, cached next to the case, and
* ``VideoPlayer`` - a player window with seek, speed and frame stepping.

Both open the file for reading only.
"""
from __future__ import annotations

import hashlib
import os
from typing import Callable, List, Optional, Tuple

from PySide6.QtCore import QObject, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer, QVideoSink
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel, QPushButton, QSlider, QStyle, QVBoxLayout,
                               QWidget)


def _clock(ms: int) -> str:
    s = max(0, int(ms)) // 1000
    return f"{s // 3600:d}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:d}:{s % 60:02d}"


class _Previews(QObject):
    """One video at a time: load, take the first frame that decodes, save it, move on.  Lives in PosterMaker's thread."""
    made = Signal(object, object)                # what to call, with the preview file (None: no frame could be read)

    def __init__(self):
        super().__init__()
        self.queue: List[tuple] = []
        self.current: Optional[tuple] = None
        self.player = None

    @staticmethod
    def cache_path(cache_dir: str, src: str) -> str:
        st = os.stat(src)
        key = hashlib.sha1(f"{src}|{st.st_size}|{int(st.st_mtime)}".encode("utf-8", "replace")).hexdigest()
        return os.path.join(cache_dir, f"v_{key}.jpg")

    @Slot(str, str, object, object)
    def add(self, src: str, cache_dir: str, done, wanted):
        try:
            out = self.cache_path(cache_dir, src)
        except OSError:
            self.made.emit(done, None)
            return
        if os.path.exists(out):
            self.made.emit(done, out)
            return
        self.queue.append((src, out, done, wanted))
        self._next()

    def _next(self):
        while self.queue and self.current is None:
            job = self.queue.pop(0)
            if not job[3]():                     # the page that asked has been left
                continue
            if self.player is None:              # made here, in this thread; loading the decoders alone takes a while
                self.player, self.sink, self.timer = QMediaPlayer(self), QVideoSink(self), QTimer(self)
                self.player.setVideoSink(self.sink)
                self.sink.videoFrameChanged.connect(self._frame)
                self.player.errorOccurred.connect(lambda *_: self._finish(None))
                self.timer.setSingleShot(True)
                self.timer.timeout.connect(lambda: self._finish(None))
            self.current = job
            self.player.setSource(QUrl.fromLocalFile(job[0]))
            self.player.play()
            self.timer.start(6000)

    def _frame(self, frame):
        if self.current is None or not frame.isValid():
            return
        img = frame.toImage()
        if img.isNull():
            return
        if max(img.width(), img.height()) > 640:
            img = img.scaled(640, 640, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        out = self.current[1]
        os.makedirs(os.path.dirname(out), exist_ok=True)
        self._finish(out if img.save(out, "JPG", 82) else None)

    def _finish(self, result: Optional[str]):
        if self.current is None:
            return
        job, self.current = self.current, None
        self.timer.stop()
        self.player.pause()                      # see VideoPlayer.closeEvent: never stop() a player that may be starting
        self.player.setSource(QUrl())
        self.made.emit(job[2], result)
        QTimer.singleShot(0, self._next)

    @Slot()
    def end(self):
        self.queue.clear()
        if self.current is not None:
            self._finish(None)
        for part in (self.player, getattr(self, "sink", None), getattr(self, "timer", None)):
            if part is not None:
                part.deleteLater()
        self.player = None
        QTimer.singleShot(0, self.thread().quit)


class PosterMaker(QObject):
    """Previews of videos, made in a thread of their own: the window never waits for a video."""
    _ask = Signal(str, str, object, object)
    _end = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.worker, self.runs_in = _Previews(), QThread(self)
        self.worker.moveToThread(self.runs_in)
        self._ask.connect(self.worker.add)
        self._end.connect(self.worker.end)
        self.worker.made.connect(self._made)
        self.runs_in.start(QThread.Priority.LowPriority)

    def request(self, src: str, cache_dir: str, done: Callable[[Optional[str]], None], wanted: Callable[[], bool] = lambda: True):
        """May be called from any thread.  `done` is called in the window's thread, unless nobody wants the preview by then."""
        self._ask.emit(src, cache_dir, done, wanted)

    @Slot(object, object)
    def _made(self, done, path):
        try:
            done(path)
        except RuntimeError:
            pass                                 # the page or the window is gone

    def close(self):
        self._end.emit()
        self.runs_in.wait(5000)


FRAME_ALLOWANCE = 48      # title bar and borders the window manager adds around the client area (logical px)


def fit_player_size(vw: int, vh: int, avail_w: int, avail_h: int, chrome_h: int, min_w: int,
                    fill: float = 0.9) -> Tuple[int, int]:
    """Client size of the player window: the video keeps its shape, the whole window (title bar and
    controls included) fits in the screen's free area, the controls never get narrower than min_w, and
    a small clip is enlarged at most twice."""
    if not vw or not vh:
        vw, vh = 9, 16                      # a snap until the file says otherwise
    room_h = max(160.0, avail_h * fill - FRAME_ALLOWANCE - chrome_h)
    room_w = max(float(min_w), avail_w * fill)
    s = min(room_w / vw, room_h / vh, 2.0)
    return max(int(min_w), round(vw * s)), round(vh * s) + int(chrome_h)


class VideoPlayer(QWidget):
    """A plain, dependable player: space to play or pause, arrows to seek, comma and period to step a frame."""

    def __init__(self, path: str, title: str, icon=None, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.path = path
        self.setWindowTitle(f"{title} — SnapInsight video")
        if icon is not None:
            self.setWindowIcon(icon)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._fitted = False
        self.video = QVideoWidget(self)
        self.video.setStyleSheet("background:#0e0f12")
        self.audio = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        st = self.style()
        self.b_play = QPushButton(st.standardIcon(QStyle.StandardPixmap.SP_MediaPlay), "")
        self.b_play.setToolTip("Play or pause (Space)")
        self.b_back = QPushButton(st.standardIcon(QStyle.StandardPixmap.SP_MediaSkipBackward), "")
        self.b_back.setToolTip("One frame back (,)")
        self.b_back.setAccessibleName("One frame back")
        self.b_fwd = QPushButton(st.standardIcon(QStyle.StandardPixmap.SP_MediaSkipForward), "")
        self.b_fwd.setToolTip("One frame forward (.)")
        self.b_fwd.setAccessibleName("One frame forward")
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setRange(0, 0)
        self.time = QLabel("0:00 / 0:00")
        self.speed = QComboBox()
        for label, v in (("0.25×", 0.25), ("0.5×", 0.5), ("1×", 1.0), ("1.5×", 1.5), ("2×", 2.0)):
            self.speed.addItem(label, v)
        self.speed.setCurrentIndex(2)
        self.speed.setToolTip("Playback speed")
        self.b_mute = QPushButton(st.standardIcon(QStyle.StandardPixmap.SP_MediaVolume), "")
        self.b_mute.setCheckable(True)
        self.b_mute.setToolTip("Mute (M)")
        self.b_save = QPushButton("Save…")
        self.b_save.setToolTip("Save a copy of this video")
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.info.setStyleSheet("color:#5b6270;font-size:12px")
        seek_row = QHBoxLayout()                 # the timeline gets the full width of the window
        seek_row.addWidget(self.seek, 1)
        seek_row.addWidget(self.time)
        row = QHBoxLayout()
        for w in (self.b_play, self.b_back, self.b_fwd, self.b_mute):
            w.setMinimumWidth(40)
            w.setMaximumWidth(48)
        for w in (self.b_play, self.b_back, self.b_fwd, self.speed, self.b_mute):
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(self.b_save)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 8)
        lay.addWidget(self.video, 1)
        self.bar = QWidget(self)
        inner = QVBoxLayout(self.bar)
        inner.setContentsMargins(10, 6, 10, 0)
        inner.setSpacing(6)
        inner.addLayout(seek_row)
        inner.addLayout(row)
        inner.addWidget(self.info)
        lay.addWidget(self.bar)
        self._frame_ms = 33
        self._dragging = False
        self.b_play.clicked.connect(self.toggle)
        self.b_back.clicked.connect(lambda: self.step(-1))
        self.b_fwd.clicked.connect(lambda: self.step(1))
        self.b_mute.toggled.connect(self.audio.setMuted)
        self.b_save.clicked.connect(self.save_copy)
        self.speed.currentIndexChanged.connect(lambda _i: self.player.setPlaybackRate(float(self.speed.currentData())))
        self.seek.sliderPressed.connect(lambda: setattr(self, "_dragging", True))
        self.seek.sliderReleased.connect(self._released)
        self.seek.sliderMoved.connect(lambda v: self.time.setText(f"{_clock(v)} / {_clock(self.player.duration())}"))
        self.player.durationChanged.connect(lambda d: self.seek.setRange(0, int(d)))
        self.player.positionChanged.connect(self._position)
        self.player.playbackStateChanged.connect(self._state)
        self.player.metaDataChanged.connect(self._meta)
        self.player.errorOccurred.connect(lambda _e, text: self.info.setText("This file could not be played: " + (text or "unsupported format")))
        for key, fn in (("Space", self.toggle), (",", lambda: self.step(-1)), (".", lambda: self.step(1)), ("M", self.b_mute.toggle),
                        ("Left", lambda: self.jump(-5000)), ("Right", lambda: self.jump(5000)), ("Escape", self.close)):
            QShortcut(QKeySequence(key), self, activated=fn)
        self.info.setText(os.path.basename(path))
        self.info.setToolTip(path)
        sink = self.video.videoSink()
        if sink is not None and hasattr(sink, "videoSizeChanged"):
            sink.videoSizeChanged.connect(lambda: self._fit(sink.videoSize().width(), sink.videoSize().height()))
        self._fit(0, 0, final=False)
        self.player.setSource(QUrl.fromLocalFile(path))
        self.player.play()

    def _fit(self, vw: int, vh: int, final: bool = True):
        """Size the window to the video and to the screen it is on, once the video's size is known."""
        if self._fitted or (final and (not vw or not vh)):
            return
        from PySide6.QtWidgets import QApplication
        anchor = QApplication.activeWindow()
        screen = (anchor.screen() if anchor is not None and anchor is not self else None) or self.screen() or QApplication.primaryScreen()
        free = screen.availableGeometry()
        chrome = self.bar.sizeHint().height() + 8
        w, h = fit_player_size(vw, vh, free.width(), free.height(), chrome, self.bar.minimumSizeHint().width())
        self.resize(w, h)
        self.move(free.left() + (free.width() - w) // 2, max(free.top(), free.top() + (free.height() - h - FRAME_ALLOWANCE) // 2))
        self._fitted = final

    def toggle(self):
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            if self.player.duration() and self.player.position() >= self.player.duration() - 50:
                self.player.setPosition(0)
            self.player.play()

    def step(self, direction: int):
        self.player.pause()
        self.player.setPosition(max(0, min(self.player.duration(), self.player.position() + direction * self._frame_ms)))

    def jump(self, ms: int):
        self.player.setPosition(max(0, min(self.player.duration(), self.player.position() + ms)))

    def _released(self):
        self._dragging = False
        self.player.setPosition(self.seek.value())

    def _position(self, pos: int):
        if not self._dragging:
            self.seek.setValue(int(pos))
        self.time.setText(f"{_clock(pos)} / {_clock(self.player.duration())}")

    def _state(self, state):
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.b_play.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPause if playing else QStyle.StandardPixmap.SP_MediaPlay))

    def _meta(self):
        md = self.player.metaData()
        bits = []
        res = md.value(QMediaMetaData.Key.Resolution)
        if res is not None and hasattr(res, "width") and res.width():
            bits.append(f"{res.width()} × {res.height()}")
            self._fit(res.width(), res.height())
        fps = md.value(QMediaMetaData.Key.VideoFrameRate)
        try:
            if fps and float(fps) > 1:
                self._frame_ms = max(8, int(round(1000 / float(fps))))
                bits.append(f"{float(fps):.2f} frames/s")
        except (TypeError, ValueError):
            pass
        for key in (QMediaMetaData.Key.VideoCodec, QMediaMetaData.Key.AudioCodec):
            v = md.stringValue(key)
            if v:
                bits.append(v)
        try:
            bits.append(f"{os.path.getsize(self.path):,} bytes")
        except OSError:
            pass
        self.info.setText(os.path.basename(self.path) + (" · " + " · ".join(bits) if bits else ""))

    def save_copy(self):
        import shutil
        dest, _ = QFileDialog.getSaveFileName(self, "Save a copy of this video", os.path.basename(self.path))
        if dest:
            shutil.copyfile(self.path, dest)

    def closeEvent(self, e):
        # Calling stop() at once can deadlock Qt's FFmpeg backend when the audio renderer is still starting (after a
        # seek and a play).  Detach the output first, pause, and release the source a moment later from the event loop.
        e.ignore()
        self.hide()
        self.audio.setMuted(True)
        self.player.pause()
        QTimer.singleShot(250, self._release)

    def _release(self):
        try:
            self.player.setAudioOutput(None)
            self.player.setVideoOutput(None)
            self.player.setSource(QUrl())
        finally:
            self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
            self.deleteLater()
