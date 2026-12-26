"""Interface stress test for SnapInsight, run inside the real desktop window (off-screen, no network, no server).

Opens a case and works it harder than a person would, measuring what an examiner feels:

  open       every page: time until it is painted, the longest freeze, time until the pictures in view are there
  scroll     the longest lists, scrolled fast: time between frames
  chats      thirty conversations clicked faster than they can load; the last one clicked must be the one shown
  hop        a hundred page changes without waiting; the last one must be shown, and memory must not keep growing
  type       fast typing into the filters: time until the page reacts
  all        "Load all" on the longest lists
  resize     the window dragged through many sizes
  download   the same pages again while a download is running (from a stand-in inside this process)

A freeze is a stretch in which the page, or the window around it, cannot react to anything.

Usage:  python tools/ux_stress.py <case folder> [--only open,scroll,...] [--messages 20000] [--freeze 200] [--out report.json]
        --messages N works on a temporary copy of the case whose longest conversation is filled up to N messages.
Exit code 1 when something breaks, or when anything freezes for longer than --freeze milliseconds.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import sqlite3
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.append(os.path.join(ROOT, "tests"))
from tests_support_window import leave  # noqa: E402

PAGES = ["account", "chats", "@chat", "groups", "people", "@person", "calls", "calendar", "timeline", "media", "links", "memories",
         "stories", "ai", "map", "traces", "list/saved", "list/all", "recovery", "recovered", "artifacts", "@artifact", "evidence", "tagged",
         "overview"]
PHASES = ["open", "scroll", "chats", "hop", "type", "all", "resize", "download"]

PROBE = r"""
(() => {
  const P = window.__p = { gap: 0, sum: 0, errors: [], result: null };
  let last = performance.now();
  const beat = new MessageChannel();                       // a timer that is not slowed down like setInterval
  setInterval(() => { const t = performance.now(), g = t - last - 10; if (g > P.gap) P.gap = g; if (g > 50) P.sum += g; last = t; }, 10);
  addEventListener('error', e => P.errors.push(String(e.message)));
  addEventListener('unhandledrejection', e => P.errors.push('promise: ' + String(e.reason && e.reason.message || e.reason)));
  const frame = () => new Promise(r => requestAnimationFrame(r)), sleep = ms => new Promise(r => setTimeout(r, ms));
  const main = () => document.getElementById('main');
  P.reset = () => { P.gap = 0; P.sum = 0; last = performance.now(); };
  P.run = f => { P.result = null; P.reset(); f().then(v => P.result = JSON.stringify(v || {}), e => P.result = JSON.stringify({ failed: String(e && e.message || e) })); };
  P.shown = async (hash, ms = 20000) => { const end = performance.now() + ms;
    while (performance.now() < end) { if (location.hash === hash && LAST_HASH === hash && !main().hasAttribute('aria-busy')) { await frame(); await frame(); return true; } await sleep(4); } return false; };
  P.open = async hash => {
    const t0 = performance.now(); location.hash = hash;
    const ok = await P.shown(hash), ready = performance.now() - t0;
    const inView = () => [...main().querySelectorAll('img')].filter(i => { const r = i.getBoundingClientRect(); return r.width && r.bottom > 0 && r.top < innerHeight; });
    const end = performance.now() + 8000; let pics = inView();
    while (performance.now() < end && pics.some(i => !i.complete)) { await sleep(15); pics = inView(); }
    const pictures = performance.now() - t0;
    await sleep(350);                                      // what the page still does after it looks ready
    return { ok, ready, pictures: pics.length ? pictures : null, freeze: P.gap, frozen: P.sum, nodes: main().querySelectorAll('*').length, err: (main().querySelector('.err') || {}).innerText || null };
  };
  P.scroller = () => [...main().querySelectorAll('.msgs, .split > .main, .page, .tablewrap')].filter(e => e.scrollHeight > e.clientHeight + 200).sort((a, b) => b.scrollHeight - a.scrollHeight)[0];
  P.scroll = async (frames, step) => {
    const e = P.scroller(); if (!e) return { skipped: 'nothing to scroll' };
    const gaps = []; let t = performance.now(), dir = e.scrollTop > e.scrollHeight / 2 ? -1 : 1;
    for (let i = 0; i < frames; i++) { e.scrollTop += dir * step; await frame(); const n = performance.now(); gaps.push(n - t); t = n;
      if (e.scrollTop <= 0) dir = 1; else if (e.scrollTop + e.clientHeight >= e.scrollHeight - 1) dir = -1; }
    gaps.sort((a, b) => a - b);
    return { frames, median: gaps[gaps.length >> 1], p95: gaps[Math.floor(gaps.length * .95)], worst: gaps[gaps.length - 1], freeze: P.gap, height: e.scrollHeight };
  };
  P.type = async (sel, text) => {
    const e = [...document.querySelectorAll(sel)].find(x => x.offsetParent); if (!e) return { skipped: 'no field ' + sel };
    let worst = 0;
    for (const s of [...[...text].map((_, i) => text.slice(0, i + 1)), '']) { const t = performance.now(); e.value = s; e.dispatchEvent(new Event('input', { bubbles: true })); await frame(); worst = Math.max(worst, performance.now() - t); await sleep(70); }
    await sleep(700);
    return { worst, freeze: P.gap, frozen: P.sum };
  };
  P.all = async () => { let n = 0, t = performance.now();
    for (const a of [...main().querySelectorAll('.automore')].filter(a => a.loadAll && !a.isDone())) n += await a.loadAll(30000);
    await frame(); await frame(); return { rows: n, took: performance.now() - t, freeze: P.gap, frozen: P.sum, nodes: main().querySelectorAll('*').length }; };
  return 'ready';
})()
"""


def fill_longest_chat(case: str, wanted: int) -> str:
    """A temporary copy of the case in which the longest conversation holds ``wanted`` messages (copies of its own)."""
    out = os.path.join(tempfile.mkdtemp(prefix="si_stress_"), "case")
    os.makedirs(out)
    for name in ("case.snapinsight.db", "remote.db"):
        if os.path.exists(os.path.join(case, name)):
            shutil.copy2(os.path.join(case, name), out)
    db = sqlite3.connect(os.path.join(out, "case.snapinsight.db"))
    conv, have, lo, hi = db.execute("""select conv_id, count(*), min(created_ts), max(created_ts) from messages where conv_id is not null and created_ts>0
                                       group by 1 order by 2 desc limit 1""").fetchone()
    top = db.execute("select max(id) from messages").fetchone()[0]
    cols = [r[1] for r in db.execute("pragma table_info(messages)") if r[1] not in ("id", "conv_id", "created_ts")]
    mcols = [r[1] for r in db.execute("pragma table_info(message_media)") if r[1] not in ("id", "message_id")]
    copy, span = 0, hi - lo + 86_400_000
    while have * (copy + 1) < wanted:
        copy += 1
        db.execute(f"insert into messages(id, conv_id, created_ts, {','.join(cols)}) select id+?, conv_id, created_ts-?, {','.join(cols)} from messages "
                   "where conv_id=? and id<=?", (top * copy, span * copy, conv, top))
        db.execute(f"insert into message_media(message_id, {','.join(mcols)}) select message_id+?, {','.join(mcols)} from message_media "
                   "where message_id in (select id from messages where conv_id=? and id<=?)", (top * copy, conv, top))
    db.execute("update conversations set message_count=(select count(*) from messages where conv_id=? and recovery_status='live') where conv_id=?", (conv, conv))
    db.commit()
    db.close()
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("case")
    ap.add_argument("--only", default=",".join(PHASES))
    ap.add_argument("--messages", type=int, default=0)
    ap.add_argument("--freeze", type=float, default=200)
    ap.add_argument("--size", default="1920x1040")
    ap.add_argument("--out")
    ap.add_argument("--shots")
    a = ap.parse_args(argv)
    phases = [p for p in PHASES if p in a.only.split(",")]
    case = fill_longest_chat(a.case, a.messages) if a.messages else a.case
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu --enable-precise-memory-info --js-flags=--expose-gc")
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    from snapinsight import remote
    from snapinsight.desktop import app as desk
    settings = tempfile.mkdtemp(prefix="si_stress_ui_")
    desk.portable_dir = lambda: settings                      # not the examiner's own settings
    desk.register_scheme()
    qapp = QApplication(sys.argv[:1])
    w = desk.MainWindow()
    width, height = (int(x) for x in a.size.split("x"))
    w.resize(width, height)
    w.show()
    window = {"gap": 0.0, "last": time.perf_counter()}

    def beat():                                               # the window's own thread: menus, clicks, the title bar
        now = time.perf_counter()
        window["gap"], window["last"] = max(window["gap"], (now - window["last"]) * 1000 - 10), now
    pulse = QTimer()
    pulse.timeout.connect(beat)
    pulse.start(10)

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
        QTimer.singleShot(30000, loop.quit)
        loop.exec()
        return out.get("v")

    def do(call, seconds=60):
        """Run one of the page's own test functions and wait for its result."""
        window["gap"], window["last"] = 0.0, time.perf_counter()
        js(f"__p.run(() => {call})")
        end = time.time() + seconds
        while time.time() < end:
            wait(25)
            v = js("__p.result")
            if v:
                return {**json.loads(v), "window": window["gap"]}
        return {"failed": f"no result within {seconds} s"}

    problems, report = [], {}

    def judge(phase, what, r, *keys):
        if r.get("failed") or r.get("ok") is False or r.get("err"):
            problems.append(f"{phase} {what}: {r.get('failed') or r.get('err') or 'the page did not appear'}")
        for k in keys or ("freeze", "window"):
            if (r.get(k) or 0) > a.freeze:
                problems.append(f"{phase} {what}: {k} {r[k]:.0f} ms")
        report.setdefault(phase, {})[what] = r

    ms = lambda r, k: f"{r[k]:7.0f}" if isinstance(r.get(k), (int, float)) else "      -"
    w.open_case(case, "evidence")
    for _ in range(200):
        wait(50)
        if js("typeof LAST_HASH !== 'undefined' && LAST_HASH === '#/evidence'"):
            break
    js(PROBE)
    api = w.bridge.api
    pick = lambda q: (api.db().execute(q).fetchone() or [None])[0]
    chat = pick("select conv_id from messages where conv_id is not null group by 1 order by count(*) desc limit 1")
    person = pick("select sender_id from messages m join users u on u.user_id=m.sender_id where u.is_owner=0 group by 1 order by count(*) desc limit 1")
    art = pick("select name from artifact_catalog order by rows desc limit 1")
    real = {"@chat": f"chats/{chat}", "@person": f"person/{person}", "@artifact": f"artifacts/{art}"}
    path = lambda p: "#/" + real.get(p, p)
    print(f"longest conversation: {pick('select count(*) from messages where conv_id=' + repr(chat)):,} messages; window {width} x {height}")

    def opens(phase, pages, rounds=1):
        print(f"\n{phase}\n{'page':16}{'ready':>7}{'pictures':>9}{'freeze':>8}{'frozen':>8}{'window':>8}{'elements':>10}   (milliseconds)")
        for n in range(rounds):
            for p in pages:
                r = do(f"__p.open({json.dumps(path(p))})")
                judge(phase, p + (f" (round {n + 1})" if rounds > 1 else ""), r)
                print(f"{p:16}{ms(r, 'ready')}{ms(r, 'pictures'):>9}{ms(r, 'freeze'):>8}{ms(r, 'frozen'):>8}{ms(r, 'window'):>8}{r.get('nodes', 0):10,}", flush=True)
                if a.shots and n == 0:
                    os.makedirs(a.shots, exist_ok=True)
                    w.grab().save(os.path.join(a.shots, f"{phase}_{p.strip('@').replace('/', '_')}.png"))

    if "open" in phases:
        opens("open", PAGES)
    if "scroll" in phases:
        print(f"\nscroll\n{'page':16}{'median':>7}{'95 %':>8}{'worst':>8}{'window':>8}   (milliseconds between frames)")
        for p in ("@chat", "media", "people", "timeline", "memories", "stories", "@person", "map", "list/all"):
            do(f"__p.open({json.dumps(path(p))})")
            r = do("__p.scroll(180, 45)")
            judge("scroll", p, r, "worst", "window")
            print(f"{p:16}{ms(r, 'median')}{ms(r, 'p95'):>8}{ms(r, 'worst'):>8}{ms(r, 'window'):>8}", flush=True)
    if "chats" in phases:
        ids = [r[0] for r in api.db().execute("select conv_id from messages where conv_id is not null group by 1 order by count(*) desc limit 30")]
        do(f"__p.open('#/chats/{ids[0]}')")
        order = ids[1:] + ids[:1]
        r = do("(async () => { for (const id of " + json.dumps(order) + ") { const e = [...document.querySelectorAll('.conv')].find(x => x.dataset.id === id); if (e) e.click(); else location.hash = '#/chats/' + id; "
               "await new Promise(r => setTimeout(r, 90)); } const last = '#/chats/' + " + json.dumps(order[-1]) + "; const ok = await __p.shown(last); "
               "const cid = document.querySelector('.convid'); return { ok: ok && !!cid && cid.textContent.includes(" + json.dumps(order[-1]) + "), freeze: __p.gap, frozen: __p.sum }; })()")
        judge("chats", "thirty clicks", r)
        print(f"\nchats: thirty conversations clicked 90 ms apart: longest freeze {ms(r, 'freeze').strip()} ms, window {ms(r, 'window').strip()} ms, the last one is shown: {r.get('ok')}", flush=True)
    if "hop" in phases:
        rng, heap = random.Random(4), []
        for turn in range(4):
            hops = [path(rng.choice(PAGES)) for _ in range(24)] + ["#/calls"]
            r = do("(async () => { for (const x of " + json.dumps(hops) + ") { location.hash = x; await new Promise(r => setTimeout(r, 60 + Math.random() * 120)); } "
                   "const ok = await __p.shown('#/calls'); await new Promise(r => setTimeout(r, 600)); if (window.gc) { gc(); await new Promise(r => setTimeout(r, 100)); gc(); } "
                   "return { ok: ok && document.getElementById('main').dataset.view === 'calls', freeze: __p.gap, frozen: __p.sum, heap: performance.memory ? performance.memory.usedJSHeapSize : 0, left: document.querySelectorAll('body > *').length }; })()", 120)
            judge("hop", f"turn {turn + 1}", r)
            heap.append(r.get("heap") or 0)
        if heap[0] and heap[-1] > heap[0] * 1.5 + 8e6:
            problems.append(f"hop: memory grew from {heap[0] / 1e6:.0f} to {heap[-1] / 1e6:.0f} MB")
        print(f"hop: 100 page changes: longest freeze {max(x.get('freeze', 0) for x in report['hop'].values()):.0f} ms, page memory after each 25: {', '.join(f'{x / 1e6:.0f}' for x in heap)} MB", flush=True)
    if "type" in phases:
        print(f"\ntype\n{'field':34}{'reacts in':>10}{'freeze':>8}{'window':>8}   (milliseconds, slowest key)")
        for name, p, sel in (("conversation list", "chats", ".convlist input[type=search]"), ("find in a conversation", "@chat", ".thread input[type=search]"), ("people", "people", "#main input[type=search]"),
                             ("media", "media", "#main input[type=search]"), ("memories", "memories", "#main input[type=search]"), ("timeline", "timeline", "#main input[type=search]"), ("search or jump", "calls", "#q")):
            do(f"__p.open({json.dumps(path(p))})")
            r = do(f"__p.type({json.dumps(sel)}, 'snapshot')")
            judge("type", name, r, "worst", "freeze", "window")
            print(f"{name:34}{ms(r, 'worst'):>10}{ms(r, 'freeze'):>8}{ms(r, 'window'):>8}", flush=True)
    if "all" in phases:
        print(f"\nall\n{'page':16}{'rows':>8}{'took':>8}{'freeze':>8}{'window':>8}{'elements':>10}")
        for p in ("media", "timeline", "stories", "list/all", "people", "memories", "recovery"):
            do(f"__p.open({json.dumps(path(p))})")
            r = do("__p.all()", 180)
            judge("all", p, r)
            print(f"{p:16}{r.get('rows', 0):8,}{ms(r, 'took'):>8}{ms(r, 'freeze'):>8}{ms(r, 'window'):>8}{r.get('nodes', 0):10,}", flush=True)
    if "resize" in phases:
        for p in ("@chat", "@person", "media"):
            do(f"__p.open({json.dumps(path(p))})")
            js("__p.reset()")
            window["gap"], window["last"] = 0.0, time.perf_counter()
            for i in range(24):
                w.resize(1000 + (i * 137) % 920, 640 + (i * 71) % 400)
                wait(45)
            r = {"freeze": js("__p.gap"), "window": window["gap"]}
            judge("resize", p, r)
            print(f"resize on {p}: longest freeze {ms(r, 'freeze').strip()} ms, window {ms(r, 'window').strip()} ms", flush=True)
        w.resize(width, height)
        wait(200)
    if "download" in phases:
        going = threading.Event()

        class StandIn:
            def get(self, url):
                time.sleep(0.05)
                return (404, b"", {}) if not going.is_set() else (-1, b"", {"error": "stand-in"})

            def close(self):
                pass
        remote.Connections = StandIn
        scratch = tempfile.mkdtemp(prefix="si_stress_dl_")    # the stand-in's answers stay out of the case
        shutil.copy2(os.path.join(case, "case.snapinsight.db"), scratch)
        api.case_dir, kept = scratch, api.case_dir
        api.remote, store = remote.RemoteStore(scratch), api.remote
        api.remote_fetch({"scope": "all", "acknowledged": True, "retry_failed": True})
        js("watchJob()")
        opens("download", ["chats", "@chat", "people", "media", "recovery"])
        if not api.downloading:
            print("(the stand-in download ended before the pages were through)")
        api.stop_download(20)
        api.case_dir, api.remote = kept, store
        shutil.rmtree(scratch, ignore_errors=True)
    errors = js("JSON.stringify(__p.errors.slice(0, 10))")
    problems += [f"script error: {x}" for x in json.loads(errors or "[]") + w.console_errors[:10]]
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump({"problems": problems, "report": report}, fh, indent=1)
    print(f"\n{len(problems)} problem(s)" + "".join("\n  " + p for p in problems), flush=True)
    if a.messages:
        shutil.rmtree(os.path.dirname(case), ignore_errors=True)
    shutil.rmtree(settings, ignore_errors=True)
    leave(1 if problems else 0)                               # Qt's own shutdown is not part of the test


if __name__ == "__main__":
    main()
