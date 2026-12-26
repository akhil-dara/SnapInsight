"""Drive the real window (off-screen) through a bulk download that loses its connection, as an examiner would see it.

Run by test_download_window.py in a process of its own, because the private page address has to be registered before
the first Qt object exists.  Prints one JSON object: what was on the screen at each step.  No network is used.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
CASE = sys.argv[1]

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from snapinsight import remote  # noqa: E402
from snapinsight.desktop import app as desk  # noqa: E402
from test_remote_job import TIMEOUT, StandIn  # noqa: E402
from tests_support_window import leave  # noqa: E402

servers = StandIn(os.path.join(CASE, "case.snapinsight.db"))
remote.Connections = servers
remote.PAUSES, remote.PATIENCE, remote.PATIENCE_FEW = (0.5,), 3.0, 3.0
seen = {}

desk.portable_dir = lambda: sys.argv[2]         # settings and page storage of this drill, not the examiner's own
desk.register_scheme()
qapp = QApplication(sys.argv[:1])
w = desk.MainWindow()
w.resize(1366, 768)
w.show()


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(int(ms), loop.quit)
    loop.exec()


def js(code):
    out, loop = {}, QEventLoop()

    def got(v):
        out["v"] = v
        loop.quit()
    w.view.page().runJavaScript(code, 0, got)
    QTimer.singleShot(8000, loop.quit)
    loop.exec()
    return out.get("v")


def until(code, seconds=25):
    end = time.time() + seconds
    while time.time() < end:
        v = js(code)
        if v:
            return v
        wait(120)
    print(json.dumps({"gave up waiting for": code, "seen": seen, "card": js(CARD), "console": w.console_errors[:5],
                      "job": w.bridge.api._job}, default=str))
    leave(3)


CARD = "(() => { const e = document.querySelector('.jobpill'); return e ? e.innerText.replace(/\\s+/g, ' ') : ''; })()"
STATE = "(document.querySelector('.jobpill') || {dataset: {}}).dataset.state === '%s'"


def button(text, within="document"):
    return f"[...{within}.querySelectorAll('button')].find(b => b.innerText.includes({json.dumps(text)}) || (b.getAttribute('aria-label') || '').includes({json.dumps(text)}))"


w.open_case(CASE, "recovery")
until("!!" + button("Download from Snapchat"))
seen["network label before"] = w.s_net.text()

# 1. six files arrive, then the connection dies
servers.answer = lambda mid: servers.has_it(mid) if len(servers.asked) <= 6 else TIMEOUT
js("document.querySelector('.panel select').value = 'all'")
js(button("Download from Snapchat") + ".click()")
until("!!document.querySelector('dialog.confirm')")
js("document.querySelector('dialog.confirm .btn.primary').click()")
until(STATE % "waiting")
seen["while waiting"] = js(CARD)
seen["network label during"] = w.s_net.text()
until(STATE % "ended")
seen["ended"] = js(CARD)
wait(3500)                                      # longer than any passing note stays
seen["ended, a while later"] = js(CARD)

# 2. it is still there on another page, and the rest can be fetched from it
js("location.hash = '#/people'")
wait(700)
seen["on another page"] = js(CARD)
servers.answer = servers.has_it
js("document.querySelector('.jobpill button').focus()")
js(button("Continue", "document.querySelector('.jobpill')") + ".click()")
until("(document.querySelector('.jobpill') || {innerText: ''}).innerText.includes('Download finished')")
seen["continued"] = js(CARD)

# 3. the page about it agrees, and lists every file
js("location.hash = '#/recovery'")
until("document.querySelectorAll('.srvgrid .tile').length > 0")
seen["listed"] = js("document.querySelector('.srvhead').innerText.replace(/\\s+/g, ' ')")
seen["last run line"] = js("(document.querySelector('.lastrun') || {innerText: ''}).innerText.replace(/\\s+/g, ' ')")

# 4. closing the card closes it for good
js(button("Close", "document.querySelector('.jobpill')") + ".click()")
wait(300)
js("location.hash = '#/calls'")
wait(1500)
seen["after closing the card"] = js(CARD)

# 5. closing the window while a run is going: it asks, ends the run, and the run logs its end
os.remove(os.path.join(CASE, "remote.db"))


def slow(mid):
    time.sleep(0.2)
    return servers.has_it(mid)


servers.answer = slow
seen["restarted"] = w.bridge.api.remote_fetch({"scope": "all", "acknowledged": True})
wait(900)
asked = []


def answer(wanted):
    def confirm(self, what):
        asked.append(what)
        return wanted
    return confirm


desk.MainWindow._confirm_leaving_download = answer(False)
seen["close refused"] = not w.close() and w.isVisible() and bool(w.bridge.api._job["running"])
desk.MainWindow._confirm_leaving_download = answer(True)
api = w.bridge.api
w.a_close.trigger()                             # File > Close case
seen["close asked"] = len(asked)
seen["running after close"] = bool(api._job["running"])
seen["start page after closing the case"] = w.stack.currentWidget() is w.welcome
seen["console errors"] = w.console_errors[:5]
print(json.dumps(seen, ensure_ascii=True))
leave()
