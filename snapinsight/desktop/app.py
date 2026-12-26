"""SnapInsight desktop application (PySide6).

A native window with menus, dialogs, an ingest wizard and a status bar.  The
analysis views are rendered by Qt's embedded engine, fed **in-process** through
a private ``snapinsight://`` URL scheme: no web server is started, no port is
opened, and a request interceptor refuses every address that is not part of
the application, so the tool cannot reach the network at all.

Run:  python snapinsight.py            (or: python snapinsight.py gui [case-folder])
"""
from __future__ import annotations

import json
import os
import time
import sys
import urllib.parse
from typing import Dict, Optional

from PySide6.QtCore import (QBuffer, QByteArray, QFile, QIODevice, QMarginsF, QObject, QProcess, QRunnable, QSettings, Qt,
                            QThreadPool, QTimer, QUrl, Signal)
from PySide6.QtGui import QAction, QColor, QDesktopServices, QFont, QIcon, QKeySequence, QPageLayout, QPageSize, QPainter, QPen, QPixmap
from PySide6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile, QWebEngineSettings, QWebEngineUrlRequestInterceptor,
                                     QWebEngineUrlRequestJob, QWebEngineUrlScheme, QWebEngineUrlSchemeHandler)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QStackedWidget, QVBoxLayout, QWidget)

from .. import __version__

SCHEME = b"snapinsight"
ORIGIN = "snapinsight://app"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CLI = os.path.join(ROOT, "snapinsight.py")
INK, PAPER, ACCENT, TAPE = "#1a1c21", "#f5f6f8", "#1d3d8f", "#b83c12"
PAGES = [("Dashboard", "overview", "Ctrl+1"), ("Account && settings", "account", None), ("Chats", "chats", "Ctrl+2"), ("People", "people", "Ctrl+3"),
         ("Groups", "groups", None), ("Calls", "calls", "Ctrl+4"), ("Calendar", "calendar", None), ("Timeline", "timeline", "Ctrl+5"),
         ("Media", "media", "Ctrl+6"), ("Memories", "memories", None), ("Stories", "stories", None), ("Bitmoji && AI", "ai", None), ("Places", "map", None),
         ("Deleted && traces", "traces", "Ctrl+7"), ("Saved messages", "list/saved", None), ("Status events", "list/status", None),
         ("Media recovery", "recovery", None), ("Recovered records", "recovered", "Ctrl+8"), ("All artifacts", "artifacts", "Ctrl+9"),
         ("Tagged items", "tagged", None), ("Evidence && integrity", "evidence", "Ctrl+0")]


def cli_command(*args):
    """The program and arguments that run SnapInsight's command line: the bundled snapinsight-cli.exe in a packaged
    build (it has no Python or script of its own), the script otherwise."""
    if getattr(sys, "frozen", False):
        name = "snapinsight-cli.exe" if os.name == "nt" else "snapinsight-cli"
        return os.path.join(os.path.dirname(sys.executable), name), list(args)
    return sys.executable, [CLI, *args]


def portable_dir():
    """A packaged copy whose folder holds portable.ini keeps its settings and page storage in that folder, so it
    leaves nothing in the registry or the user's AppData on the analysis computer."""
    if getattr(sys, "frozen", False):
        d = os.path.dirname(os.path.abspath(sys.executable))
        if os.path.isfile(os.path.join(d, "portable.ini")):
            return d
    return None


def register_scheme():
    """Must run before QApplication is created."""
    s = QWebEngineUrlScheme(SCHEME)
    s.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    F = QWebEngineUrlScheme.Flag
    flags = F.SecureScheme | F.CorsEnabled
    for name in ("FetchApiAllowed", "LocalAccessAllowed"):
        if hasattr(F, name):
            flags |= getattr(F, name)
    s.setFlags(flags)
    QWebEngineUrlScheme.registerScheme(s)


def app_icon() -> QIcon:
    """The product mark: the shipped vector icon, or a drawn fallback if it cannot be loaded."""
    svg = os.path.join(ROOT, "snapinsight", "server", "static", "icon.svg")
    try:
        from PySide6.QtSvg import QSvgRenderer
        r = QSvgRenderer(svg)
        if r.isValid():
            icon = QIcon()
            for size in (16, 24, 32, 48, 64, 128, 256):
                pm = QPixmap(size, size)
                pm.fill(Qt.GlobalColor.transparent)
                p = QPainter(pm)
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                from PySide6.QtGui import QPainterPath
                from PySide6.QtCore import QRectF
                clip = QPainterPath()
                clip.addRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)
                p.setClipPath(clip)
                r.render(p, QRectF(0, 0, size, size))
                p.end()
                icon.addPixmap(pm)
            return icon
    except Exception:
        pass
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(INK))
        p.setPen(Qt.PenStyle.NoPen)
        r = size * 0.22
        p.drawRoundedRect(0, 0, size, size, r, r)
        pen = QPen(QColor(PAPER))
        pen.setWidthF(max(1.6, size * 0.085))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        k = size / 24.0
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        path.moveTo(7 * k, 18 * k)
        path.lineTo(7 * k, 6 * k)
        path.lineTo(12.5 * k, 6 * k)
        path.cubicTo(17.5 * k, 6 * k, 17.5 * k, 13.5 * k, 12.5 * k, 13.5 * k)
        path.lineTo(7 * k, 13.5 * k)
        path.moveTo(13 * k, 13.5 * k)
        path.lineTo(17.5 * k, 18 * k)
        p.drawPath(path)
        p.end()
        icon.addPixmap(pm)
    return icon


# --------------------------------------------------------------------------- in-process transport
class _Work(QRunnable):
    def __init__(self, bridge, key, method, path, params, body):
        super().__init__()
        self.args = (bridge, key, method, path, params, body)

    def run(self):
        bridge, key, method, path, params, body = self.args
        if key not in bridge.jobs and method == "GET":
            return                               # the page that asked has been left; nobody is waiting for this
        from ..server.app import dispatch
        api = bridge.api
        if api is None:
            bridge.done.emit(key, 404, "text/plain", b"no case open", {})
            return
        code, ctype, payload, extra = dispatch(api, method, path, params, body=body, check_token=False)
        try:
            bridge.done.emit(key, code, ctype, payload, extra)
        except RuntimeError:
            pass  # the window closed while this request was being answered


class Bridge(QWebEngineUrlSchemeHandler):
    """Answers snapinsight:// requests from the case API without any socket."""
    done = Signal(object, int, str, object, dict)
    native = Signal(int, str, dict)          # request key, action ("play" / "poster"), parameters

    def __init__(self, parent=None):
        super().__init__(parent)
        self.api = None
        self.jobs: Dict[int, QWebEngineUrlRequestJob] = {}
        self.documents: Dict[str, bytes] = {}    # pages being written as a PDF
        self.data, self.files = QThreadPool(self), QThreadPool(self)     # a page's data never waits behind a grid of pictures
        for pool in (self.data, self.files):
            pool.setMaxThreadCount(4)
            pool.setExpiryTimeout(-1)                                    # each thread keeps its open case connection
        self.done.connect(self._reply)
        self._n = 0

    def requestStarted(self, job: QWebEngineUrlRequestJob):
        url = job.requestUrl()
        params = {k: v[0] for k, v in urllib.parse.parse_qs(url.query(QUrl.ComponentFormattingOption.FullyEncoded)).items()}
        method = bytes(job.requestMethod()).decode() or "GET"
        body = None
        if method == "POST" and hasattr(job, "requestBody"):
            dev = job.requestBody()
            if dev is not None:
                if not dev.isOpen():
                    dev.open(QIODevice.OpenModeFlag.ReadOnly)
                body = bytes(dev.readAll())
        self._n += 1
        key = self._n
        self.jobs[key] = job
        job.destroyed.connect(lambda _=None, k=key: self.jobs.pop(k, None))
        path = url.path() or "/"
        if path.startswith("/__native/"):       # things only the desktop shell can do (video); answered by the window
            self.native.emit(key, path[len("/__native/"):], params)
            return
        if path in self.documents:
            self.answer(key, 200, "text/html", self.documents[path])
            return
        (self.data if path.startswith("/api/") else self.files).start(_Work(self, key, method, path, params, body))

    def answer(self, key, code, ctype, payload):
        self._reply(key, code, ctype, payload, {})

    def _reply(self, key, code, ctype, payload, extra):
        job = self.jobs.pop(key, None)
        if job is None:
            return
        try:
            if code == 404:
                job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
                return
            if isinstance(payload, tuple):
                dev = QFile(payload[1], job)
                if not dev.open(QIODevice.OpenModeFlag.ReadOnly):
                    job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
                    return
            else:
                dev = QBuffer(job)
                dev.setData(QByteArray(payload))
                dev.open(QIODevice.OpenModeFlag.ReadOnly)
            job.reply(QByteArray(ctype.split(";")[0].encode()), dev)
        except RuntimeError:
            pass  # the page navigated away and Qt already deleted the job


class OfflineGuard(QWebEngineUrlRequestInterceptor):
    """Refuses every request that does not belong to the application itself."""
    blocked = Signal(str)

    def interceptRequest(self, info):
        scheme = info.requestUrl().scheme()
        if scheme not in ("snapinsight", "data", "blob", "qrc", "about"):
            info.block(True)
            self.blocked.emit(info.requestUrl().host() or scheme)


class Page(QWebEnginePage):
    def __init__(self, profile, window):
        super().__init__(profile, window)
        self.window_ = window
        if hasattr(self, "permissionRequested"):
            self.permissionRequested.connect(self._permission)

    def _permission(self, perm):
        """The tool's own pages may write to the clipboard (Copy actions).  Nothing else is granted:
        no location, camera, microphone, notifications or screen capture."""
        try:
            from PySide6.QtWebEngineCore import QWebEnginePermission
            own = perm.origin().scheme() == SCHEME.decode()
            if own and perm.permissionType() == QWebEnginePermission.PermissionType.ClipboardReadWrite:
                perm.grant()
            else:
                perm.deny()
        except Exception:
            pass

    def createWindow(self, _type):
        # links that ask for a new tab (opening an evidence file) get a native viewer window
        return self.window_.new_viewer().page()

    def acceptNavigationRequest(self, url, nav_type, is_main):
        if url.scheme() in ("snapinsight", "blob", "about"):   # data: is never navigable (script injection)
            return True
        return False  # evidence may contain links; they are shown as text and never followed

    def javaScriptConsoleMessage(self, level, message, line, source):
        if level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
            self.window_.console_errors.append(f"{source}:{line} {message}")


# --------------------------------------------------------------------------- dialogs
class NewCaseDialog(QDialog):
    """Pick the evidence and the case folder, then run the ingest with live progress."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("New case from acquired evidence")
        self.setAcceptDrops(True)
        self.setMinimumWidth(720)
        self.case_path: Optional[str] = None
        self.proc: Optional[QProcess] = None
        lay = QVBoxLayout(self)
        intro = QLabel("Choose the acquired <b>com.snapchat.android</b> folder (or any folder that contains it), or a "
                       "<b>.zip / .tar / .tar.gz</b> extraction that contains it, and an empty folder for the case. You can also "
                       "drop the folder or archive onto this window. The evidence is only read: an archive is hashed and the "
                       "app's folder is unpacked into the case folder; every file is hashed before anything is parsed.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        form = QFormLayout()
        self.evidence = QLineEdit()
        self.case = QLineEdit()
        for edit, title, label in ((self.evidence, "Choose the evidence folder", "Evidence"),
                                   (self.case, "Choose a folder for the case", "Case folder")):
            row = QHBoxLayout()
            row.addWidget(edit, 1)
            b = QPushButton("Folder…")
            b.clicked.connect(lambda _=False, e=edit, t=title: self._browse(e, t))
            row.addWidget(b)
            if edit is self.evidence:
                z = QPushButton("Archive…")
                z.setToolTip("A .zip, .tar, .tar.gz or .tgz file that contains the app's folder")
                z.clicked.connect(self._browse_archive)
                row.addWidget(z)
            form.addRow(label, row)
        self.deep = QCheckBox("Also search very large databases (over 100 MB) and downloaded content "
                              "(publisher stories, Discover cards, lens lists) for deleted rows. Slower.")
        self.norec = QCheckBox("Skip deleted-record recovery (fastest; recovered messages and calls will be missing)")
        self.archhash = QCheckBox("Also hash the whole archive (SHA-256). Runs alongside the analysis, once per case. "
                                  "The extracted Snapchat files are always hashed.")
        self.archhash.setChecked(False)
        self.archhash.setToolTip("A 300 GB archive takes about 3 minutes on a fast SSD and 30 to 50 minutes on a USB hard drive. "
                                 "The extracted Snapchat files are always hashed one by one.")
        form.addRow("", self.deep)
        form.addRow("", self.norec)
        form.addRow("", self.archhash)
        lay.addLayout(form)
        self.stage = QLabel("")
        self.bar = QProgressBar()
        self.bar.setRange(0, 13)
        self.bar.setVisible(False)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setVisible(False)
        self.log.setMinimumHeight(220)
        f = QFont("Cascadia Mono")
        f.setStyleHint(QFont.StyleHint.Monospace)
        self.log.setFont(f)
        lay.addWidget(self.stage)
        lay.addWidget(self.bar)
        lay.addWidget(self.log, 1)
        self.buttons = QDialogButtonBox()
        self.start = self.buttons.addButton("Create case", QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel = self.buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.start.clicked.connect(self._run)
        self.cancel.clicked.connect(self._cancel)
        lay.addWidget(self.buttons)

    def _browse(self, edit, title):
        d = QFileDialog.getExistingDirectory(self, title, edit.text() or os.path.expanduser("~"))
        if d:
            edit.setText(d)

    def _browse_archive(self):
        f, _ = QFileDialog.getOpenFileName(self, "Choose the extraction archive", self.evidence.text() or os.path.expanduser("~"),
                                           "Archives (*.zip *.tar *.tar.gz *.tgz *.tar.bz2 *.tar.xz);;All files (*)")
        if f:
            self.evidence.setText(f)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and any(u.isLocalFile() for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.isLocalFile():
                self.evidence.setText(u.toLocalFile())
                e.acceptProposedAction()
                break

    def _run(self):
        ev, case = self.evidence.text().strip(), self.case.text().strip()
        from ..evidence import is_archive
        if not os.path.isdir(ev) and not is_archive(ev):
            QMessageBox.warning(self, "Evidence", "That is neither a folder nor a zip / tar archive. Choose the folder that was acquired "
                                "from the device, or the archive that contains it.")
            return
        if not case:
            QMessageBox.warning(self, "Case folder", "Choose where the case should be written. It must not be inside the evidence folder.")
            return
        if os.path.abspath(case).startswith(os.path.abspath(ev) + os.sep) or os.path.abspath(case) == os.path.abspath(ev):
            QMessageBox.warning(self, "Case folder", "The case folder is inside the evidence folder. Choose a different location so the evidence stays untouched.")
            return
        if os.path.exists(os.path.join(case, "case.snapinsight.db")):
            if QMessageBox.question(self, "Replace the existing case?", "That folder already holds a case. Creating a new one replaces its "
                                    "parsed data (your tags are kept). Continue?") != QMessageBox.StandardButton.Yes:
                return
        args = ["ingest", ev, "--case", case]
        if self.deep.isChecked():
            args.append("--deep")
        if self.norec.isChecked():
            args.append("--no-recovery")
        if self.archhash.isChecked() and os.path.isfile(ev):
            args.append("--hash-archive")
        self.case_path = case
        self.start.setEnabled(False)
        self.bar.setVisible(True)
        self.log.setVisible(True)
        self.stage.setText(("Unpacking the app's folder; the archive is hashed alongside…" if self.archhash.isChecked()
                            else "Unpacking the app's folder from the archive…") if os.path.isfile(ev)
                           else "Hashing every evidence file before anything is parsed…")
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        env = self.proc.processEnvironment()
        if env.isEmpty():
            from PySide6.QtCore import QProcessEnvironment
            env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUNBUFFERED", "1")
        self.proc.setProcessEnvironment(env)
        self.proc.readyReadStandardOutput.connect(self._out)
        self.proc.finished.connect(self._finished)
        self.proc.start(*cli_command(*args))

    def _out(self):
        text = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        for line in text.splitlines():
            if not line.strip():
                continue
            self.log.appendPlainText(line)
            if line.startswith("[archive hash]"):
                self.setWindowTitle("New case · archive hash " + line.split("(", 1)[-1].split(")", 1)[0])
            if line.lstrip().startswith(("▶", "?")):
                self.bar.setValue(self.bar.value() + 1)
                self.stage.setText("Working on: " + line.lstrip("▶? ").strip())

    def _finished(self, code, _status):
        if code == 0 and os.path.exists(os.path.join(self.case_path or "", "case.snapinsight.db")):
            self.bar.setValue(self.bar.maximum())
            self.accept()
        else:
            self.stage.setText("The case could not be created. The log below shows where it stopped; the evidence was not changed.")
            self.start.setEnabled(True)

    def _cancel(self):
        if self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
            if QMessageBox.question(self, "Stop creating the case?", "The run will stop and the partial case can be recreated later. "
                                    "The evidence is not affected.") != QMessageBox.StandardButton.Yes:
                return
            self.proc.kill()
        self.reject()


class Welcome(QWidget):
    open_case = Signal(str)
    new_case = Signal()
    browse = Signal()

    def __init__(self, recent, parent=None):
        super().__init__(parent)
        self.setObjectName("welcome")
        outer = QHBoxLayout(self)
        outer.addStretch(1)
        col = QVBoxLayout()
        col.setSpacing(14)
        outer.addLayout(col, 3)
        outer.addStretch(1)
        col.addStretch(2)
        mark = QLabel()
        mark.setPixmap(app_icon().pixmap(56, 56))
        col.addWidget(mark)
        t = QLabel("SnapInsight")
        t.setObjectName("wtitle")
        col.addWidget(t)
        s = QLabel("Forensic analysis of acquired Snapchat for Android data. Nothing leaves this computer, and the evidence is never written to.")
        s.setWordWrap(True)
        s.setObjectName("wsub")
        col.addWidget(s)
        row = QHBoxLayout()
        b1 = QPushButton("New case from a folder or archive…")
        b1.setObjectName("primary")
        b1.clicked.connect(self.new_case.emit)
        b2 = QPushButton("Open a case…")
        b2.clicked.connect(self.browse.emit)
        row.addWidget(b1)
        row.addWidget(b2)
        row.addStretch(1)
        col.addLayout(row)
        col.addSpacing(10)
        h = QLabel("Recent cases")
        h.setObjectName("wh")
        col.addWidget(h)
        self.list = QListWidget()
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.itemActivated.connect(lambda it: self.open_case.emit(it.data(Qt.ItemDataRole.UserRole)))
        self.list.itemClicked.connect(lambda it: self.open_case.emit(it.data(Qt.ItemDataRole.UserRole)))
        col.addWidget(self.list, 3)
        self.none = QLabel("No case has been opened on this computer yet. Start with “New case from a folder or archive”.")
        self.none.setWordWrap(True)
        self.none.setObjectName("wsub")
        col.addWidget(self.none)
        col.addStretch(1)
        self.set_recent(recent)

    def set_recent(self, recent):
        self.list.clear()
        for p in recent:
            ok = os.path.exists(os.path.join(p, "case.snapinsight.db"))
            it = QListWidgetItem(os.path.basename(p.rstrip("/\\")) + "\n" + p + ("" if ok else "   (not found)"))
            it.setData(Qt.ItemDataRole.UserRole, p)
            if not ok:
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            self.list.addItem(it)
        self.list.setVisible(bool(recent))
        self.none.setVisible(not recent)


STYLE = f"""
QMainWindow, QWidget#welcome {{ background: {PAPER}; }}
QLabel#wtitle {{ font-size: 30px; font-weight: 650; color: {INK}; }}
QLabel#wsub {{ font-size: 14px; color: #474c57; }}
QLabel#wh {{ font-size: 12px; font-weight: 650; color: #636978; }}
QPushButton {{ padding: 8px 14px; border: 1px solid #c3c9d3; border-radius: 7px; background: white; color: {INK}; font-size: 13px; }}
QPushButton:hover {{ border-color: #636978; }}
QPushButton:focus {{ border: 2px solid {ACCENT}; padding: 7px 13px; }}
QPushButton#primary {{ background: {ACCENT}; border-color: {ACCENT}; color: white; font-weight: 600; }}
QPushButton:disabled {{ color: #959baa; background: #eceef2; }}
QListWidget {{ background: transparent; font-size: 13px; outline: 0; }}
QListWidget::item {{ padding: 9px 10px; border: 1px solid #d8dce3; border-radius: 8px; margin-bottom: 6px; background: white; color: {INK}; }}
QListWidget::item:hover, QListWidget::item:selected {{ border-color: {ACCENT}; background: #e4eaf7; color: {INK}; }}
QStatusBar {{ background: white; border-top: 1px solid #d8dce3; color: #474c57; font-size: 12px; }}
QStatusBar QLabel {{ padding: 0 8px; }}
QProgressBar {{ border: 1px solid #c3c9d3; border-radius: 4px; height: 8px; text-align: center; background: #eceef2; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
"""


def show_main_window(w, selftest=False):
    """The window always opens maximized; a self-test keeps its fixed size so its screenshots stay comparable."""
    if selftest:
        w.show()
    else:
        w.showMaximized()


# --------------------------------------------------------------------------- main window
class MainWindow(QMainWindow):
    video_found = Signal(int, str, dict)          # request key, the video on disk, the request's parameters

    def __init__(self):
        super().__init__()
        self.setWindowTitle("SnapInsight")
        self.setWindowIcon(app_icon())
        self.resize(1480, 940)
        pd = portable_dir()
        self.settings = (QSettings(os.path.join(pd, "portable.ini"), QSettings.Format.IniFormat) if pd
                         else QSettings("SnapInsight", "SnapInsight"))
        self.case_dir: Optional[str] = None
        self.console_errors = []
        self.viewers = []
        self.bridge = Bridge(self)
        self.bridge.native.connect(self._native)
        self.video_found.connect(self._play)
        self.posters = None
        self.players = []
        self.guard = OfflineGuard(self)
        self.blocked = 0
        self.guard.blocked.connect(self._blocked)
        data = (os.path.join(pd, "ui") if pd else
                os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "SnapInsight", "ui"))
        self.profile = QWebEngineProfile("SnapInsight", self)
        self.profile.setPersistentStoragePath(data)
        self.profile.setCachePath(os.path.join(data, "cache"))
        self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.NoCache)
        self.profile.installUrlSchemeHandler(SCHEME, self.bridge)
        self.profile.setUrlRequestInterceptor(self.guard)
        self.profile.downloadRequested.connect(self._download)
        self.view = QWebEngineView(self)
        self.view.setPage(Page(self.profile, self))
        st = self.view.settings()
        st.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
        st.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
        st.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
        st.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)   # the page's own Copy actions
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)
        self.view.titleChanged.connect(lambda _t: None)
        self.view.urlChanged.connect(self._url_changed)
        self.welcome = Welcome(self.recent())
        self.welcome.open_case.connect(self.open_case)
        self.welcome.new_case.connect(self.new_case)
        self.welcome.browse.connect(self.browse_case)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.welcome)
        self.stack.addWidget(self.view)
        self.setCentralWidget(self.stack)
        self._menus()
        sb = self.statusBar()
        self.s_case = QLabel("No case open")
        self.s_counts = QLabel("")
        self.s_seal = QLabel("")
        self.s_net = QLabel("Network off")
        self.s_net.setToolTip("The views cannot reach any outside address. The network is used only if you start a server download under Media recovery.")
        sb.addWidget(self.s_case, 1)
        sb.addPermanentWidget(self.s_counts)
        sb.addPermanentWidget(self.s_seal)
        sb.addPermanentWidget(self.s_net)
        self.net_tick = QTimer(self)
        self.net_tick.timeout.connect(self._show_network)
        self.net_tick.start(500)
        self._enable(False)

    # ---- menus
    def find_in_page(self):
        """The page's own search field where only a part of its entries is drawn (a long conversation), its text elsewhere."""
        self.view.setFocus()
        self.view.page().runJavaScript("typeof findHere === 'function' && findHere()", 0, lambda own: None if own else self._find_text())

    def select_all(self):
        """Everything on the page, also what is not drawn yet; in a field, the text of the field."""
        act = lambda: self.view.page().triggerAction(QWebEnginePage.WebAction.SelectAll)
        self.view.page().runJavaScript("/^(INPUT|TEXTAREA)$/.test((document.activeElement || {}).tagName || '')", 0,
                                       lambda field: act() if field else self._ask("wholePage()", lambda _: act()))

    def _ask(self, promise, then):
        """Hand the value of one of the page's promises to `then` (runJavaScript only returns what is there at once)."""
        page = self.view.page()
        self._asked = getattr(self, "_asked", 0) + 1
        key = f"window.__ask{self._asked}"

        def look(answer):
            if answer:                                   # JSON text once it is there; only plain values come out of a page
                page.runJavaScript(f"delete {key}")
                then(json.loads(answer))
            else:
                QTimer.singleShot(50, lambda: page.runJavaScript(key, 0, look))
        page.runJavaScript(f"({promise}).then(v => {{ {key} = JSON.stringify(v ?? null); }}, e => {{ console.error(e); {key} = 'null'; }}); 0", 0, look)

    def _find_text(self):
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(self, "Find on this page", "Text to find (F3 for the next match):", text=getattr(self, "_find", ""))
        if ok:
            self._find = text
            self.view.findText(text)

    def _act(self, menu, text, slot, shortcut=None, checkable=False):
        a = QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        a.setCheckable(checkable)
        # Qt passes the action's checked state along; only a checkable action means something by it.
        a.triggered.connect(slot if checkable else lambda *_: slot())
        menu.addAction(a)
        return a

    def _menus(self):
        mb = self.menuBar()
        f = mb.addMenu("&File")
        self._act(f, "&New case from a folder or archive…", self.new_case, "Ctrl+N")
        self._act(f, "&Open case…", self.browse_case, "Ctrl+O")
        self.m_recent = f.addMenu("Open &recent")
        self._fill_recent()
        f.addSeparator()
        self.a_report = self._act(f, "Write the &HTML report…", self.write_report, "Ctrl+R")
        self.a_html = self._act(f, "Save this page as &HTML…", lambda: self.js("exportPageHtml()"), "Ctrl+S")
        self._act(f, "&Export an HTML package of conversations…", lambda: self.js("exportDialog()"), "Ctrl+E")
        self.a_pdf = self._act(f, "Save this page as &PDF…", self.save_pdf, "Ctrl+P")
        self.a_folder = self._act(f, "Show the case &folder", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.case_dir)))
        f.addSeparator()
        self.a_close = self._act(f, "&Close case", self.close_case, "Ctrl+W")
        self._act(f, "E&xit", self.close, "Alt+F4")
        ed = mb.addMenu("&Edit")
        WA = QWebEnginePage.WebAction
        self._act(ed, "&Copy", lambda: self.view.page().triggerAction(WA.Copy), "Ctrl+C")
        self._act(ed, "Select &all", self.select_all, "Ctrl+A")
        ed.addSeparator()
        self._act(ed, "&Find on this page…", self.find_in_page, "Ctrl+F")
        self._act(ed, "Find &next", lambda: self.view.findText(getattr(self, "_find", "")), "F3")
        g = mb.addMenu("&Go")
        self.a_back = self._act(g, "&Back", self.view.back, "Alt+Left")
        self.a_fwd = self._act(g, "&Forward", self.view.forward, "Alt+Right")
        g.addSeparator()
        self.go_actions = [self._act(g, title, (lambda _=False, r=route: self.go(r)), key) for title, route, key in PAGES]
        g.addSeparator()
        self.a_find = self._act(g, "&Search or jump to…", lambda: self.js("document.getElementById('q').focus();document.getElementById('q').select()"), "Ctrl+K")
        v = mb.addMenu("&View")
        self.a_reload = self._act(v, "&Reload", self.view.reload, "F5")
        self._act(v, "Zoom &in", lambda: self.view.setZoomFactor(min(2.0, self.view.zoomFactor() + 0.1)), "Ctrl+=")
        self._act(v, "Zoom &out", lambda: self.view.setZoomFactor(max(0.6, self.view.zoomFactor() - 0.1)), "Ctrl+-")
        self._act(v, "&Actual size", lambda: self.view.setZoomFactor(1.0), "Ctrl+Shift+0")
        v.addSeparator()
        self.a_theme = self._act(v, "Switch light / &dark", lambda: self.js("document.getElementById('theme').click()"), "Ctrl+D")
        tz = v.addMenu("&Time zone")
        self.tz_actions = [self._act(tz, title, (lambda _=False, k=key: self.js(f"document.querySelector('#tzseg [data-tz=\"{k}\"]').click()")))
                           for title, key in (("UTC", "utc"), ("Time zone recorded by the device", "device"), ("This computer", "local"))]
        v.addSeparator()
        self._act(v, "&Full screen", lambda: self.showMaximized() if self.isFullScreen() else self.showFullScreen(), "F11")
        t = mb.addMenu("&Tools")
        self.a_verify = self._act(t, "&Verify the evidence against its intake hashes…", self.verify, "Ctrl+Shift+V")
        self.a_copy = self._act(t, "&Copy a link to this view", lambda: QApplication.clipboard().setText(self.view.url().fragment()))
        h = mb.addMenu("&Help")
        self._act(h, "&Keyboard shortcuts", self.shortcuts, "F1")
        self._act(h, "&About SnapInsight", self.about)

    def _enable(self, on: bool):
        for a in [self.a_report, self.a_pdf, self.a_folder, self.a_close, self.a_back, self.a_fwd, self.a_find, self.a_reload,
                  self.a_theme, self.a_verify, self.a_copy] + self.go_actions + self.tz_actions:
            a.setEnabled(on)

    # ---- recent cases
    def recent(self):
        v = self.settings.value("recent", [])
        return [v] if isinstance(v, str) else list(v or [])

    def _remember(self, path):
        r = [p for p in self.recent() if os.path.normcase(p) != os.path.normcase(path)]
        r.insert(0, path)
        self.settings.setValue("recent", r[:12])
        self._fill_recent()
        self.welcome.set_recent(self.recent())

    def _fill_recent(self):
        self.m_recent.clear()
        for p in self.recent():
            self._act(self.m_recent, p, (lambda _=False, x=p: self.open_case(x)))
        self.m_recent.setEnabled(bool(self.recent()))

    # ---- case lifecycle
    def browse_case(self):
        d = QFileDialog.getExistingDirectory(self, "Open a case folder", self.settings.value("last_dir", os.path.expanduser("~")))
        if d:
            self.open_case(d)

    def new_case(self):
        dlg = NewCaseDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.case_path:
            self.open_case(dlg.case_path)

    def open_case(self, path: str, route: str = "overview"):
        db = path if path.endswith(".db") else os.path.join(path, "case.snapinsight.db")
        if not os.path.exists(db):
            QMessageBox.warning(self, "No case there", f"There is no case database in\n{path}\n\nChoose the folder that contains case.snapinsight.db, "
                                "or create a new case from an evidence folder.")
            return
        from ..server.app import Api
        try:
            api = Api(db, warm=True)
        except Exception as e:
            QMessageBox.critical(self, "The case could not be opened", f"{e}\n\nThe file may be from a different tool or be damaged.")
            return
        if not self._leave_download("Opening another case"):
            api.prov.close()
            return
        self.close_case(show_welcome=False)
        self.bridge.api = api
        self.case_dir = os.path.dirname(os.path.abspath(db))
        self.settings.setValue("last_dir", os.path.dirname(self.case_dir))
        self._remember(self.case_dir)
        self.setWindowTitle(f"{os.path.basename(self.case_dir)} — SnapInsight")
        self.s_case.setText(self.case_dir)
        self.stack.setCurrentWidget(self.view)
        self._enable(True)
        self.view.setUrl(QUrl(f"{ORIGIN}/index.html#/{route}"))
        QTimer.singleShot(50, self._status)
        # build the in-memory index while the first page is loading
        import threading
        threading.Thread(target=lambda: (api.slim(), api.names()), daemon=True).start()

    def _status(self):
        api = self.bridge.api
        if api is None:
            return
        try:
            c = api.db()
            n = c.execute("select count(*), sum(recovery_status<>'live') from messages").fetchone()
            seal = api.meta("evidence_seal_sha256") or ""
            self.s_counts.setText(f"{n[0]:,} messages · {n[1] or 0:,} recovered · {api.meta('evidence_file_count') or '?'} evidence files")
            self.s_seal.setText(f"Seal {seal[:12]}…" if seal else "")
            self.s_seal.setToolTip("SHA-256 over the hashes of every evidence file, taken before parsing:\n" + seal)
        except Exception:
            pass

    def _confirm_leaving_download(self, what: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, "A download is running", "Media is still being downloaded from Snapchat's servers.", parent=self)
        box.setInformativeText(f"{what} stops the download. Every file already fetched is kept, and the rest can be continued later.")
        stop = box.addButton("Stop the download", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton("Keep downloading", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        return box.clickedButton() is stop

    def _leave_download(self, what: str) -> bool:
        """True when the case may be left: no download is running, or the examiner chose to stop it and it has ended
        and logged its end.  Without this a run would go on unseen, or be cut off without a word in the custody log."""
        api = self.bridge.api
        if api is None or not api.downloading:
            return True
        if not self._confirm_leaving_download(what):
            return False
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            api.stop_download(20)
        finally:
            QApplication.restoreOverrideCursor()
        return True

    def close_case(self, show_welcome=True):
        if show_welcome and not self._leave_download("Closing the case"):
            return
        api, self.bridge.api = self.bridge.api, None
        if api is not None:
            try:
                api.stop_vault_search(20)       # a passcode search ends with the case, and logs where it stopped
            except Exception:
                pass
            try:
                api.prov.close()
            except Exception:
                pass
        self.case_dir = None
        if show_welcome:
            self.setWindowTitle("SnapInsight")
            self.s_case.setText("No case open")
            self.s_counts.setText("")
            self.s_seal.setText("")
            self.view.setUrl(QUrl("about:blank"))
            self.stack.setCurrentWidget(self.welcome)
            self._enable(False)

    def closeEvent(self, e):
        if not self._leave_download("Closing the window"):
            e.ignore()
            return
        for w in list(getattr(self, "players", [])):
            w.close()
        if self.posters is not None:
            self.posters.close()
            self.posters = None
        self.close_case(show_welcome=False)
        super().closeEvent(e)

    # ---- native video (the page engine has no H.264 decoder)
    def _resolve_media(self, params):
        """The real path behind a page URL such as /file?path=... or /remote?f=..., through the same checks as the page."""
        api = self.bridge.api
        u = urllib.parse.urlsplit(params.get("u") or "")
        if api is None or u.path not in ("/file", "/remote"):
            return None
        from ..server.app import dispatch
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        code, _ctype, payload, _extra = dispatch(api, "GET", u.path, q, check_token=False)
        if code != 200:
            return None
        if isinstance(payload, tuple):
            return payload[1]
        if isinstance(payload, (bytes, bytearray)):      # a member of a recovered bundle: play from a private copy
            import hashlib
            d = os.path.join(api.thumb_dir, "_play")
            os.makedirs(d, exist_ok=True)
            out = os.path.join(d, hashlib.sha1(bytes(payload)).hexdigest() + ".mp4")
            if not os.path.exists(out):
                with open(out, "wb") as fh:
                    fh.write(payload)
            return out
        return None

    def _native(self, key, action, params):
        if action == "open":          # open an export the examiner just wrote: only inside the case's exports folder
            api = self.bridge.api
            target = os.path.normpath(params.get("path") or "")
            base = os.path.normpath(os.path.join(api.case_dir, "exports")) if api else None
            if not base or not (target == base or target.startswith(base + os.sep)) or not os.path.isdir(target):
                self.bridge.answer(key, 404, "text/plain", b"not an export folder")
                return
            path = os.path.join(target, "index.html") if params.get("what") == "index" else target
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
            self.bridge.answer(key, 200, "application/json", b'{"ok": true}')
            return
        if action not in ("play", "poster"):
            self.bridge.answer(key, 404, "text/plain", b"unknown")
            return
        if self.posters is None:
            from .media import PosterMaker
            self.posters = PosterMaker(self)
        self.bridge.files.start(lambda: self._find_video(key, action, params))

    def _find_video(self, key, action, params):
        """Runs beside the window: finding a video can mean taking it out of a recovered bundle first."""
        api, path = self.bridge.api, None
        try:
            path = self._resolve_media(params)
        except Exception:
            pass                                 # answered as "not found" below
        if not path or not os.path.isfile(path):
            self.bridge.done.emit(key, 404, "text/plain", b"not found", {})
        elif action == "play":
            self.video_found.emit(key, path, params)
        else:
            self.posters.request(path, api.thumb_dir, lambda out: self.bridge.answer(
                key, 200 if out else 404, "image/jpeg", ("file", out) if out else b""), wanted=lambda: key in self.bridge.jobs)

    def _play(self, key, path, params):
        from .media import VideoPlayer
        title = os.path.basename(urllib.parse.unquote(params.get("u") or path))[-60:] or "Video"
        w = VideoPlayer(path, params.get("title") or title, app_icon())
        self.players.append(w)
        w.destroyed.connect(lambda _=None, x=w: self.players.remove(x) if x in self.players else None)
        w.show()
        w.raise_()
        self.bridge.answer(key, 200, "application/json", b'{"ok": true}')

    # ---- view helpers
    def js(self, code):
        self.view.page().runJavaScript(code)

    def go(self, route):
        self.js(f"location.hash = '#/{route}'")

    def _url_changed(self, url):
        frag = url.fragment() or ""
        if self.case_dir:
            self.s_case.setText(self.case_dir + ("   ›   " + frag.strip("/") if frag.strip("/") else ""))

    def _blocked(self, host):
        self.blocked += 1
        self.s_net.setToolTip("Last refused: " + host)
        self._show_network()

    def _show_network(self):
        """The label in the status bar: the network is off unless the examiner's download is running."""
        api = self.bridge.api
        text = ("Network in use: downloading from Snapchat's servers" if api is not None and api.downloading
                else f"Network off · {self.blocked} outside request(s) refused" if self.blocked else "Network off")
        if self.s_net.text() != text:
            self.s_net.setText(text)

    def new_viewer(self):
        v = QWebEngineView()
        v.setPage(Page(self.profile, self))
        v.setWindowTitle("Evidence file — SnapInsight")
        v.setWindowIcon(app_icon())
        v.resize(960, 720)
        v.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.viewers.append(v)
        v.destroyed.connect(lambda _=None, x=v: self.viewers.remove(x) if x in self.viewers else None)
        v.show()
        return v

    def _download(self, item):
        suggested = item.downloadFileName() or "export"
        start = os.path.join(self.settings.value("export_dir", os.path.expanduser("~")), suggested)
        path, _ = QFileDialog.getSaveFileName(self, "Save a copy", start)
        if not path:
            item.cancel()
            return
        self.settings.setValue("export_dir", os.path.dirname(path))
        item.setDownloadDirectory(os.path.dirname(path))
        item.setDownloadFileName(os.path.basename(path))
        item.accept()
        self.statusBar().showMessage(f"Saved {os.path.basename(path)}", 6000)

    # ---- actions
    def write_report(self):
        path, _ = QFileDialog.getSaveFileName(self, "Write the HTML report", os.path.join(self.case_dir, "SnapInsight_report.html"), "HTML (*.html)")
        if not path:
            return
        from ..report import write_report
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            out = write_report(os.path.join(self.case_dir, "case.snapinsight.db"), path)
        except Exception as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "The report could not be written", str(e))
            return
        QApplication.restoreOverrideCursor()
        if QMessageBox.question(self, "Report written", f"The report was written to\n{out}\n\nOpen it now?") == QMessageBox.StandardButton.Yes:
            QDesktopServices.openUrl(QUrl.fromLocalFile(out))

    def save_pdf(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save this page as PDF", os.path.join(self.case_dir, "SnapInsight_page.pdf"), "PDF (*.pdf)")
        if path:
            self.statusBar().showMessage(f"Writing {os.path.basename(path)}…")
            self._ask("pageDocument(false).then(d => d.html)", lambda html: self._print(html, path))

    def _print(self, html, path):
        """Write a document as a PDF, from memory and beside the window: the page on the screen stays as it is."""
        name = os.path.basename(path)
        if not html:
            self.statusBar().showMessage(f"{name} could not be written", 8000)
            return
        page = QWebEnginePage(self.profile, self)
        page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, False)
        self._asked += 1
        address = f"/__print/{self._asked}"

        def written(_path, ok):
            self.bridge.documents.pop(address, None)
            page.deleteLater()
            self.statusBar().showMessage(f"{name} written" if ok else f"{name} could not be written", 8000)

        def loaded(ok):
            sheet = QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait, QMarginsF(12, 12, 12, 14), QPageLayout.Unit.Millimeter)
            page.printToPdf(path, sheet) if ok else written(path, False)
        self.bridge.documents[address] = html.encode("utf-8")
        page.pdfPrintingFinished.connect(written)
        page.loadFinished.connect(loaded)
        page.load(QUrl(ORIGIN + address))

    def verify(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Verify the evidence")
        dlg.setMinimumSize(720, 420)
        lay = QVBoxLayout(dlg)
        info = QLabel("Every evidence file is being hashed again and compared with the hash taken when the case was created.")
        info.setWordWrap(True)
        lay.addWidget(info)
        log = QPlainTextEdit()
        log.setReadOnly(True)
        lay.addWidget(log, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        proc = QProcess(dlg)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda: log.appendPlainText(bytes(proc.readAllStandardOutput()).decode("utf-8", "replace").rstrip()))
        proc.finished.connect(lambda code, _s: info.setText("Finished: every file matches its intake hash." if code == 0 else
                                                             "Finished with differences or an error. Read the log below before relying on this evidence."))
        proc.start(*cli_command("verify", self.case_dir))
        dlg.exec()
        if proc.state() != QProcess.ProcessState.NotRunning:
            proc.kill()

    def shortcuts(self):
        rows = [("Ctrl+K", "Search, or jump to a person, chat or table"), ("Ctrl+C / Ctrl+A", "Copy the selected text / select everything"),
                ("Right-click", "Copy the value, the row or the whole record under the pointer"), ("Ctrl+F, F3", "Find text on this page, next match"), ("Ctrl+1 … Ctrl+0", "Dashboard, Chats, People, Calls, Timeline, Media, Deleted & traces, Recovered, Artifacts, Evidence"),
                ("Alt+Left / Alt+Right", "Back / forward"), ("Esc", "Close the panel in front"), ("Enter", "Open the focused row"),
                ("Ctrl+B", "Collapse or expand the section list"), ("Ctrl+D", "Light / dark"), ("Ctrl+= / Ctrl+-", "Zoom"), ("Ctrl+R", "Write the HTML report"), ("Ctrl+P", "Save this page as PDF"),
                ("Ctrl+Shift+V", "Verify the evidence"), ("F11", "Full screen")]
        html = "<table cellspacing=8>" + "".join(f"<tr><td><b>{k}</b></td><td>{v}</td></tr>" for k, v in rows) + "</table>"
        QMessageBox.information(self, "Keyboard shortcuts", html)

    def about(self):
        QMessageBox.about(self, "About SnapInsight",
                          f"<h3>SnapInsight {__version__}</h3><p>Forensic analysis of acquired Snapchat for Android data.</p>"
                          "<p>The evidence is hashed before parsing and is never written to. The application does not open a "
                          "network port and refuses every outside address.</p>")


def run(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    selftest = route = None
    case = None
    it = iter(argv)
    for a in it:
        if a == "--selftest":
            selftest = next(it, None)
        elif a == "--route":
            route = next(it, None)
        elif not a.startswith("-"):
            case = a
    flags = "--disable-features=Translate,OptimizationHints"
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":     # no display to draw on: Chromium must not use the GPU
        flags += " --disable-gpu"
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", flags)
    register_scheme()
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication([sys.argv[0]])
    app.setApplicationName("SnapInsight")
    app.setApplicationVersion(__version__)
    app.setWindowIcon(app_icon())
    app.setStyleSheet(STYLE)
    w = MainWindow()
    show_main_window(w, bool(selftest))
    if case:
        w.open_case(case, route or "overview")
    if selftest:
        def shot():
            w.grab().save(selftest)
            if os.environ.get("SNAPINSIGHT_SELFTEST_COPY"):     # also prove that the page's Copy action reaches the clipboard
                cb = QApplication.clipboard()
                before = cb.text()
                w.view.page().runJavaScript("copyText('snapinsight-copy-check')")
                loop_until = time.time() + 3
                while time.time() < loop_until and cb.text() != "snapinsight-copy-check":
                    QApplication.processEvents()
                copy_ok = cb.text() == "snapinsight-copy-check"
                cb.setText(before)
                print(json.dumps({"page_copy_reaches_clipboard": copy_ok}))
            print(json.dumps({"screenshot": selftest, "console_errors": w.console_errors[:20], "blocked": w.blocked,
                              "url": w.view.url().toString(), "video_players": len(getattr(w, "players", []))}))
            for i, pl in enumerate(getattr(w, "players", [])[:1]):        # proof that a player window really shows frames
                pl.grab().save(selftest.replace(".png", f"_player{i}.png"))
                print(json.dumps({"player_state": str(pl.player.playbackState()), "duration_ms": pl.player.duration(),
                                  "position_ms": pl.player.position(), "error": pl.player.errorString()}))
            app.quit()
        wait_ms = int(os.environ.get("SNAPINSIGHT_SELFTEST_MS", "9000"))
        if os.environ.get("SNAPINSIGHT_SELFTEST_JS"):      # drive the page once before the picture (e.g. open a list)
            at = int(os.environ.get("SNAPINSIGHT_SELFTEST_JS_AT", str(max(0, wait_ms - 1500))))
            QTimer.singleShot(at, lambda: w.view.page().runJavaScript(os.environ["SNAPINSIGHT_SELFTEST_JS"]))
        QTimer.singleShot(wait_ms, shot)
    return app.exec()


if __name__ == "__main__":
    sys.exit(run())
