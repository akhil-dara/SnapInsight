"""Use the views in the real window (off-screen) the way an examiner does: open chats, scroll, search, step, jump.

Run by test_view_behaviour.py in a process of its own, because the private page address has to be registered before
the first Qt object exists.  Prints one JSON object with what was on the screen at each step.  No network is used.
Usage: window_views_drill.py <case> <settings folder> <long conversation> <another conversation>
SI_DRILL_STEPS="long chat,far away" runs only the steps named.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
CASE, SETTINGS, LONG, OTHER = sys.argv[1:5]
ONLY = [x.strip() for x in os.environ.get("SI_DRILL_STEPS", "").split(",") if x.strip()]

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from snapinsight.desktop import app as desk  # noqa: E402
from tests_support_window import leave  # noqa: E402

seen, T0, LEFT = {}, time.time(), set(ONLY)
desk.portable_dir = lambda: SETTINGS            # settings and page storage of this drill, not the examiner's own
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
    QTimer.singleShot(60000, loop.quit)
    loop.exec()
    return out.get("v")


def until(code, seconds=90):
    end = time.time() + seconds
    while time.time() < end:
        v = js(code)
        if v:
            return v
        wait(60)
    print(json.dumps({"gave up waiting for": code, "seen": seen, "console": w.console_errors[:5]}, default=str))
    leave(3)


def do(name, body, seconds=90):
    """Run an async function in the page and keep what it returns."""
    if ONLY and name not in ONLY:
        return None
    js("window.__r = null; (async () => { " + body + " })().then(v => window.__r = JSON.stringify(v ?? null), e => window.__r = JSON.stringify({ failed: String(e && e.stack || e) }))")
    LEFT.discard(name)
    seen[name] = json.loads(until("window.__r", seconds))
    print(f"{time.time() - T0:6.1f} s  {name}", file=sys.stderr, flush=True)
    return seen[name]


HELPERS = r"""
window.sleep = ms => new Promise(r => setTimeout(r, ms));
window.frames = async (n = 2) => { for (let i = 0; i < n; i++) await new Promise(r => requestAnimationFrame(r)); };
window.shown = async hash => { location.hash = hash; const end = performance.now() + 60000; while (performance.now() < end) { if (LAST_HASH === location.hash && !document.getElementById('main').hasAttribute('aria-busy')) { await frames(); return true; } await sleep(15); } throw new Error('not shown: ' + hash); };
window.msgs = () => document.querySelector('.msgs');
window.inView = e => { if (!e) return false; const a = e.getBoundingClientRect(), b = msgs().getBoundingClientRect(); return a.bottom > b.top + 1 && a.top < b.bottom - 1; };
window.withText = t => [...msgs().querySelectorAll('.bubble')].find(b => b.innerText.includes(t));
window.firstInView = () => [...msgs().querySelectorAll('.bubble')].find(b => b.getBoundingClientRect().top >= msgs().getBoundingClientRect().top);
// the entries drawn now: list[from..to), and whether every row really is the entry that belongs there
window.stretch = () => {
  const list = CHATS.thread.win.list(), edge = [...msgs().children].filter(x => x.matches('.automore')), left = e => e.hidden ? 0 : +/^[\d,]+/.exec(e.textContent)[0].replace(/,/g, '');
  const rows = [...msgs().children].filter(x => x.matches('.row, .sysline')), from = left(edge[0]), to = list.length - left(edge[1]);
  const right = rows.length === to - from && rows.every((r, i) => { const m = list[from + i]; return r.textContent.includes(fmtTime(m.created_ts)) && (!m.text || r.textContent.includes(m.text.slice(0, 40))); });
  return { from, to, n: rows.length, right };
};
window.atBottom = () => msgs().scrollHeight - msgs().scrollTop - msgs().clientHeight < 4;
"""
w.open_case(CASE, "calls")
until("typeof LAST_HASH !== 'undefined' && LAST_HASH === '#/calls'")
js(HELPERS)

# 1. dates: the same text as the platform's own formatter, in every zone and on both sides of a clock change, without
#    building a new formatter for every date
do("dates", r"""
  const zones = ['UTC', 'Asia/Kolkata', 'America/New_York', 'Europe/London', 'Australia/Lord_Howe', 'Asia/Kathmandu', 'America/St_Johns'];
  const times = []; for (let t = Date.UTC(2013, 0, 1, 3, 7, 9); t < Date.UTC(2027, 0, 1); t += 41.37 * 864e5) times.push(Math.round(t));
  for (const c of [[2024, 2, 10, 7], [2024, 10, 3, 6], [2025, 2, 30, 1], [2025, 9, 26, 1], [2025, 3, 5, 15], [2025, 9, 4, 15]])
    for (const m of [-61, -31, -1, 0, 1, 29, 31, 61]) times.push(Date.UTC(c[0], c[1], c[2], c[3]) + m * 60000);
  const oldTZ = TZ, oldDev = DEVICE_TZ, wrong = [];
  const offs = (ms, z) => { const p = new Intl.DateTimeFormat('en-GB', { timeZone: z, timeZoneName: 'shortOffset' }).formatToParts(new Date(ms)).find(x => x.type === 'timeZoneName'); return ' ' + p.value.replace('GMT', 'UTC'); };
  for (const z of zones) {
    if (z === 'UTC') TZ = 'utc'; else { TZ = 'device'; DEVICE_TZ = z; }
    for (const ms of times) {
      const d = new Date(ms), base = { timeZone: z, year: 'numeric', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false };
      const suffix = z === 'UTC' ? ' UTC' : offs(ms, z);
      const want = [d.toLocaleString('en-GB', { ...base, second: '2-digit' }) + suffix, d.toLocaleString('en-GB', base) + suffix,
        d.toLocaleTimeString('en-GB', { timeZone: z, hour: '2-digit', minute: '2-digit', hour12: false }),
        d.toLocaleDateString('en-GB', { timeZone: z, weekday: 'short', year: 'numeric', month: 'long', day: 'numeric' }),
        d.toLocaleDateString('en-GB', { timeZone: z, year: 'numeric', month: 'short', day: '2-digit' })];
      const got = [fmtTs(ms), fmtTs(ms, false), fmtTime(ms), fmtDay(ms), fmtDate(ms)];
      got.forEach((g, i) => { if (g !== want[i] && wrong.length < 5) wrong.push([z, ms, g, want[i]]); });
    }
  }
  const nums = [0, 7, 999, 1000, 1234567, 12.5, -4321, null, undefined].filter(n => fmtN(n) !== (n ?? 0).toLocaleString('en-US')).map(String);
  // how many formatters does a page of dates build?
  TZ = 'device'; DEVICE_TZ = 'Asia/Dhaka';
  let built = 0; const D = Intl.DateTimeFormat, N = Intl.NumberFormat, keep = {};
  Intl.DateTimeFormat = new Proxy(D, { construct(t, a) { built++; return new t(...a); }, apply(t, _s, a) { built++; return t(...a); } });
  Intl.NumberFormat = new Proxy(N, { construct(t, a) { built++; return new t(...a); }, apply(t, _s, a) { built++; return t(...a); } });
  for (const [o, k] of [[Date.prototype, 'toLocaleString'], [Date.prototype, 'toLocaleTimeString'], [Date.prototype, 'toLocaleDateString'], [Number.prototype, 'toLocaleString']]) {
    const f = o[k]; keep[k + (o === Date.prototype ? 'd' : 'n')] = [o, k, f]; o[k] = function (...a) { built++; return f.apply(this, a); }; }
  for (const ms of times) { fmtTs(ms); fmtTs(ms, false); fmtTime(ms); fmtDay(ms); fmtDate(ms); fmtN(ms); }
  Intl.DateTimeFormat = D; Intl.NumberFormat = N; for (const [o, k, f] of Object.values(keep)) o[k] = f;
  TZ = oldTZ; DEVICE_TZ = oldDev;
  return { checked: times.length * zones.length * 5, wrong, nums, built, dates: times.length };
""")

# 1a. the activity chart: every day in its place, and one wrong date does not stretch it over decades of empty days
do("activity chart", r"""
  const look = days => { const e = heatmap(days), d = [...e.querySelectorAll('.d[title]')], used = d.filter(x => x.dataset.l !== '0').map(x => x.title);
    return { cells: d.length, used, columns: [...e.querySelectorAll('.wk')].every((w, i, all) => i === all.length - 1 || w.children.length === 7), gaps: [...e.querySelectorAll('.gap')].map(g => g.title) }; };
  const year = []; for (let t = Date.UTC(2025, 0, 1); t < Date.UTC(2026, 0, 1); t += 7 * 864e5) year.push({ d: new Date(t).toISOString().slice(0, 10), n: 2 });
  return { whole: look(year), wrong: look([{ d: '1970-01-01', n: 1 }, ...year]), pause: look([{ d: '2025-01-01', n: 1 }, { d: '2025-04-01', n: 1 }]) };
""")

# 1c. filter buttons stand apart and carry no browser border; the days of the small months stay inside their cards
do("filters and months", r"""
  await shown('#/links');
  const f = [...document.querySelectorAll('[aria-label="Site"] button')], at = f.map(x => x.getBoundingClientRect());
  const sites = { n: f.length, border: Math.max(...f.map(x => parseFloat(getComputedStyle(x).borderTopWidth))), height: Math.min(...at.map(r => r.height)),
    gap: Math.min(...at.slice(1).map((r, i) => r.top >= at[i].bottom ? 99 : r.left - at[i].right)) };
  await shown('#/calendar');
  const months = [...document.querySelectorAll('.cal-mini')].map(c => { const r = c.getBoundingClientRect(), d = [...c.querySelectorAll('.mg i')].map(i => i.getBoundingClientRect());
    return { over: Math.max(...d.map(x => x.right)) - r.right, width: d[0].width, height: d[0].height }; });
  return { sites, months: { n: months.length, over: Math.max(...months.map(m => m.over)), widths: Math.max(...months.map(m => m.width)) - Math.min(...months.map(m => m.width)),
    square: Math.max(...months.map(m => Math.abs(m.width - m.height))) } };
""")

# 1b. a day begins and ends where the wall clock says, also on the day the clocks change (in some zones at midnight)
do("days", r"""
  const zones = ['UTC', 'Asia/Kolkata', 'America/New_York', 'Europe/London', 'Australia/Lord_Howe', 'America/Havana', 'America/Sao_Paulo', 'Africa/Cairo', 'Asia/Beirut', 'Asia/Tehran'];
  const oldTZ = TZ, oldDev = DEVICE_TZ, wrong = []; let days = 0, changes = 0;
  for (const z of zones) {
    TZ = 'device'; DEVICE_TZ = z;
    const f = new Intl.DateTimeFormat('en-CA', { timeZone: z, year: 'numeric', month: '2-digit', day: '2-digit' });
    const rules = tzRules().split(',').map(x => x.split('@').map(Number)); changes += rules.length - 1;
    const near = rules.slice(1).filter((r, i) => i % 5 === 0).flatMap(r => [r[1] - 864e5, r[1], r[1] + 864e5]);
    for (const ms of [...near, Date.UTC(2023, 6, 15, 9), Date.UTC(2023, 11, 15, 9)]) {
      const key = f.format(ms), a = dayStartMs(key), b = dayEndMs(key); days++;
      const ok = msToDayKey(ms) === key && f.format(a) === key && f.format(a - 1) < key && f.format(b) === key && f.format(b + 1) > key;
      const by = rules.filter(r => r[1] <= ms).pop()[0];
      if (!ok || by !== tzOffsetMin(ms)) wrong.push([z, key, new Date(a).toISOString(), new Date(b).toISOString(), by, tzOffsetMin(ms)]);
    }
  }
  TZ = oldTZ; DEVICE_TZ = oldDev;
  return { days, changes, wrong: wrong.slice(0, 6) };
""")
do("long numbers", r"""
  const j = parseExact('{"a": 9007199254740993, "b": [12345678901234567890, 5, -98765432109876543], "c": "x: 12345678901234567, y", "d": 1.5, "e": 1734567890123}');
  return { a: String(j.a), b: j.b.map(String), c: j.c, d: j.d, e: j.e };
""")

# 2. a long conversation opens at its newest message, without drawing all of it
do("long chat", f"""
  await shown('#/chats/{LONG}');
  return {{ count: document.querySelector('.fcount').innerText, drawn: msgs().querySelectorAll('.bubble, .sysline').length, newest: inView(withText('the newest message')), bottom: atBottom(), below: msgs().scrollHeight - msgs().scrollTop - msgs().clientHeight }};
""")

# 2b. a picture has its place before it arrives, so nothing moves when it does, and the whole picture is shown
do("pictures", """
  const box = msgs(), out = { tried: 0, arrived: 0, grew: 0, cut: 0 }, address = thumbUrl; let n = 0;
  thumbUrl = rel => address(rel) + '&fresh=' + performance.now() + n++;            // never one the page has loaded before
  for (const m of CHATS.thread.win.list().filter(m => (m.media || []).some(x => x.file_relpath && x.file_type !== 'mp4')).slice(-8)) {
    const el = messageEl(m, false, ''), imgs = [...el.querySelectorAll('img')]; imgs.forEach(x => { x.loading = 'eager'; });
    box.append(el); const before = el.getBoundingClientRect().height;
    await Promise.all(imgs.map(x => new Promise(r => { x.onload = x.onerror = r; setTimeout(r, 8000); }))); await sleep(0);
    out.tried++; if (imgs.length && imgs.every(x => x.naturalWidth > 0)) out.arrived++; if (Math.abs(el.getBoundingClientRect().height - before) > 0.5) out.grew++;
    for (const x of imgs) { const r = x.getBoundingClientRect(); if (getComputedStyle(x).objectFit === 'cover' && Math.abs(r.width / r.height - x.naturalWidth / x.naturalHeight) > 0.02) out.cut++; }
    el.remove();
  }
  thumbUrl = address;
  box.scrollTop = box.scrollHeight; return out;
""")

# 3. scrolling up brings the older ones, and what is being read does not move
do("scroll up", """
  const box = msgs(); let moved = 0, steps = 0, start = box.querySelectorAll('.bubble, .sysline').length;
  for (let i = 0; i < 26; i++) {
    box.scrollTop -= 400; await frames(1);
    const e = firstInView(), y = e.getBoundingClientRect().top; await sleep(30); await frames(1);
    if (e.isConnected) { moved = Math.max(moved, Math.abs(e.getBoundingClientRect().top - y)); steps++; }
  }
  const days = [...box.querySelectorAll('.day')].map(d => d.innerText);
  return { before: start, after: box.querySelectorAll('.bubble, .sysline').length, moved, steps, repeated: days.filter((d, i) => i && d === days[i - 1]).length };
""")

# 3b. a long way up and back: only the entries around the reader stay drawn, each in its place, none left out; the
#     keyboard stays in the conversation, and text that is being selected is never taken away
do("far away", """
  const box = msgs(), all = CHATS.thread.win.list().length; let most = 0, wrong = 0, holes = 0, moved = 0, at = stretch();
  const look = () => { const s = stretch(); most = Math.max(most, s.n); if (!s.right) wrong++; if (s.from > at.to || s.to < at.from) holes++; at = s; };
  const go = async (up, times) => { for (let i = 0; i < times; i++) { box.scrollTop = up ? 0 : box.scrollHeight; const e = firstInView() || box.querySelector('.bubble'), y = e.getBoundingClientRect().top; await frames(2);
    if (e.isConnected) moved = Math.max(moved, Math.abs(e.getBoundingClientRect().top - y)); look(); } };
  box.scrollTop = box.scrollHeight; await frames(1); look();
  [...box.querySelectorAll('.bubble')].pop().focus({ preventScroll: true });
  await go(true, 8); const top = at.from, keyboard = box.contains(document.activeElement);
  const picked = [...box.querySelectorAll('.bubble .txt')].find(inView), range = document.createRange(); range.selectNodeContents(picked); getSelection().removeAllRanges(); getSelection().addRange(range);
  const words = String(getSelection()), before = most; most = 0; await go(true, 5); const kept = String(getSelection()) === words && !!words, whileSelecting = most;
  getSelection().removeAllRanges(); most = before; await go(false, 16);
  return { all, most, wrong, holes, moved, climbed: all - top, keyboard, kept, whileSelecting, back: at.to, atEnd: at.to === all };
""")

# 4. Home and End go to the real first and last message
do("home and end", """
  const box = msgs(), key = k => box.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }));
  key('Home'); await sleep(250); await frames();
  const home = inView(withText('the oldest message')), topDay = box.querySelector('.day')?.innerText;
  key('End'); await sleep(250); await frames();
  return { home, topDay, end: inView(withText('the newest message')), bottom: atBottom() };
""")

# 5. searching covers every message, drawn or not
do("find", f"await shown('#/chats/{LONG}');" + """
  const f = document.querySelector('.thread input[type=search]'); f.value = 'needle in the middle'; f.dispatchEvent(new Event('input', { bubbles: true })); await sleep(600); await frames();
  const hit = { count: document.querySelector('.fcount').innerText, found: inView(withText('needle in the middle')) };
  f.value = ''; f.dispatchEvent(new Event('input', { bubbles: true })); await sleep(600); await frames();
  return { ...hit, cleared: document.querySelector('.fcount').innerText, context: inView(withText('needle in the middle')), around: msgs().querySelectorAll('.bubble').length };
""")

# 6. the stepper visits every recovered message, drawn or not
do("recovered", """
  const next = document.querySelector('.stepper button[aria-label="Next recovered message"]'), texts = [], label = document.querySelector('.stepper span'); let away = 0, most = 0;
  const total = +(/of (\\d+)/.exec((next.click(), await sleep(120), label.innerText)) || [])[1];
  for (let i = 0; i < Math.min(total, 60); i++) { const e = document.activeElement; if (!e.matches('.recovered') || !inView(e)) away++; texts.push(e.innerText.slice(0, 60)); most = Math.max(most, stretch().n); next.click(); await sleep(20); }
  return { total, away, most, different: new Set(texts).size, label: label.innerText };
""")

# 7. a link to one message shows that message, wherever it is
do("link to a message", f"""
  const all = (await api('/api/messages', {{ conv: '{LONG}' }})).messages, m = all.find(x => (x.text || '').includes('needle in the middle'));
  await shown('#/calls'); CHAT.msg = m.id; await shown('#/chats/{LONG}'); await sleep(200);
  const e = msgs().querySelector('[aria-selected="true"]');
  const got = {{ selected: !!e && e.innerText.includes('needle in the middle'), inView: inView(e), record: !!document.querySelector('.drawer h3') }};
  await sleep(600); got.stored = String(m.created_ts); got.panel = document.querySelector('.recsum')?.innerText || '';
  provSheet(m.source); for (let i = 0; i < 100 && !document.querySelector('.rawrow'); i++) await sleep(60);
  got.trace = [...document.querySelectorAll('.rawrow tr')].map(r => r.innerText).find(t => /creation_timestamp/.test(t)) || ''; got.iso = isoTs(m.created_ts); got.traceIso = isoTs(+(/\\d{{13}}/.exec(got.trace) || [0])[0]); document.querySelectorAll('.sheet').forEach(x => x.remove());
  document.querySelector('.drawer .dh .iconbtn[aria-label="Close"]')?.click(); return got;
""")

# 8. the page refreshes itself (after a download, a new time zone): the reader stays where they were
do("refresh", """
  const box = msgs(); box.scrollTop -= 700; await sleep(120); await frames();
  const e = firstInView(), text = e.innerText.slice(0, 80), y = Math.round(e.getBoundingClientRect().top);
  await route(); await sleep(200); await frames();
  const again = [...msgs().querySelectorAll('.bubble')].find(b => b.innerText.slice(0, 80) === text);
  return { found: !!again, moved: again ? Math.abs(Math.round(again.getBoundingClientRect().top) - y) : null };
""")

# 9. opening another conversation keeps the list: the same rows, the same place, one selection, the keyboard still in it
do("switch", f"""
  const items = document.querySelector('.convlist .items'), row = items.querySelector('.conv');
  items.scrollTop = 90; await frames(); const top = items.scrollTop;
  const target = [...items.querySelectorAll('.conv')].find(c => c.dataset.id === '{OTHER}');
  target.focus({{ preventScroll: true }}); target.click();
  const instantly = target.getAttribute('aria-selected');
  await shown('#/chats/{OTHER}');
  const now = document.querySelector('.convlist .items'), sel = [...now.querySelectorAll('[aria-selected="true"]')];
  return {{ sameList: now === items && row.isConnected, top, after: now.scrollTop, instantly, selected: sel.map(x => x.dataset.id), focus: document.activeElement === target,
    shown: document.querySelector('.convid').innerText.includes('{OTHER}'), find: document.querySelector('.thread input[type=search]').value }};
""")

# 10. many conversations clicked faster than they load: the last one is shown, once
do("fast clicks", f"""
  const ids = [...document.querySelectorAll('.conv')].map(c => c.dataset.id).slice(0, 8); ids.push('{LONG}');
  for (const id of ids) {{ location.hash = '#/chats/' + id; await sleep(12); }}
  await shown('#/chats/{LONG}'); await sleep(300);
  return {{ shown: document.querySelector('.convid').innerText, threads: document.querySelectorAll('.thread').length, lists: document.querySelectorAll('.convlist').length,
    selected: [...document.querySelectorAll('.conv[aria-selected="true"]')].map(x => x.dataset.id) }};
""")

# 11. filtering the list, then clearing it: every row comes back
do("list filter", """
  const f = document.querySelector('.convlist input[type=search]'), n = document.querySelectorAll('.conv').length;
  f.value = 'zzz-nobody'; f.dispatchEvent(new Event('input', { bubbles: true })); await frames();
  const none = document.querySelectorAll('.conv').length, said = document.querySelector('.convlist .empty-state')?.innerText || '';
  f.value = ''; f.dispatchEvent(new Event('input', { bubbles: true })); await frames();
  return { before: n, none, said, after: document.querySelectorAll('.conv').length };
""")

# 12. a page saved as a file holds every message, not only what was drawn
do("saved page", """
  let blob = null; const make = URL.createObjectURL; URL.createObjectURL = b => { blob = b; return 'about:blank#'; };
  const click = HTMLAnchorElement.prototype.click; HTMLAnchorElement.prototype.click = function () {};
  await exportPageHtml(); URL.createObjectURL = make; HTMLAnchorElement.prototype.click = click;
  const doc = new DOMParser().parseFromString(await blob.text(), 'text/html');
  const days = [...doc.querySelectorAll('.day')].map(d => d.textContent);
  return { bubbles: doc.querySelectorAll('.bubble, .sysline').length, oldest: doc.body.textContent.includes('the oldest message'), newest: doc.body.textContent.includes('the newest message'),
    repeated: days.filter((d, i) => i && d === days[i - 1]).length, controls: doc.querySelectorAll('button').length };
""")
do("data", f"const all = (await api('/api/messages', {{ conv: '{LONG}' }})).messages; return {{ all: all.length, items: bundleParts(all).length, recovered: bundleParts(all).filter(m => m.recovery_status !== 'live').length }};")

# 12b. choosing days in a page's date filter shows what happened on those days, counted in the zone shown on the page
do("day filters", """
  const oldTZ = TZ, oldDev = DEVICE_TZ, make = dateRange, out = {}; let range = null;
  dateRange = o => { range = o; return make(o); };
  const utcKey = ms => new Date(ms).toISOString().slice(0, 10);
  const zoneFor = ms => { for (const z of ['Pacific/Kiritimati', 'Pacific/Pago_Pago']) { TZ = 'device'; DEVICE_TZ = z; if (msToDayKey(ms) !== utcKey(ms)) return z; } throw new Error('no zone'); };
  const rows = async () => { await sleep(30); await route(); await frames(); return document.querySelectorAll('#main table.t tbody tr.clickable, #main table.people tbody tr').length; };
  const mem = (await api('/api/memories')).rows.filter(r => r.captured_ts), m = mem[0];
  zoneFor(m.captured_ts); const day = msToDayKey(m.captured_ts);
  await shown('#/memories'); await route(); range.onchange({ from: day, to: day }); 
  out.memories = await rows(); out.memoriesWanted = mem.filter(r => msToDayKey(r.captured_ts) === day).length;
  Object.assign(MEM, { from: null, to: null });
  const st = (await api('/api/stories', { limit: 300 })).stories.filter(s => s.latest_post_time_from_seq), ms = s => Date.parse(s.latest_post_time_from_seq.replace(' ', 'T').slice(0, 19) + 'Z');
  zoneFor(ms(st[0])); const sday = msToDayKey(ms(st[0]));
  await shown('#/stories'); await route(); range.onchange({ from: sday, to: sday });
  await rows(); out.stories = document.querySelectorAll('#main table.people tbody tr').length; out.storiesWanted = st.filter(s => msToDayKey(ms(s)) === sday).length;
  Object.assign(STORY, { from: '', to: '' }); TZ = oldTZ; DEVICE_TZ = oldDev; dateRange = make; return out;
""")

# 14. a long table draws the rows near the reader; the rest joins as they scroll, and at once for Ctrl+F, Ctrl+A and a file
do("long tables", """
  const rows = Array.from({ length: 1000 }, (_, i) => h('tr', { class: 'clickable' }, h('td', null, 'row number ' + i), h('td', null, String(i))));
  const keep = VIEWS.calls; VIEWS.calls = async () => page(head('Many rows'), h('div', { class: 'tablewrap' }, h('table', { class: 't' }, h('tbody', null, rows))));
  await shown('#/groups'); await shown('#/calls'); const main = document.getElementById('main'), n = () => main.querySelectorAll('tbody tr').length, out = { first: n() };
  out.said = main.querySelector('.automore')?.innerText || '';
  const frame = () => main.querySelector('.tablewrap'); for (let i = 0; i < 3; i++) { frame().scrollTop = frame().scrollHeight; await sleep(60); await frames(3); } out.scrolled = n();
  const top = frame().scrollTop, order = [...main.querySelectorAll('tbody tr')].every((r, i) => r.lastChild.textContent === String(i)); out.order = order;
  await shown('#/groups'); history.back(); for (let i = 0; i < 200 && !(LAST_HASH === '#/calls' && main.querySelector('tbody tr')); i++) await sleep(20); await frames();
  out.back = { rows: n(), moved: Math.abs(frame().scrollTop - top) };
  out.whole = await wholePage(); out.all = n();
  // "Load all": the window gets a turn between the portions
  await shown('#/groups'); await shown('#/calls'); await sleep(50); const left = 1000 - n(); let turns = 0; const other = new MessageChannel(); other.port1.onmessage = () => { turns++; other.port2.postMessage(0); }; other.port2.postMessage(0);
  const button = [...main.querySelectorAll('.automore button')].find(b => b.textContent === 'Load all'); const before = turns; let drawn = []; const see = new MutationObserver(() => drawn.push(turns)); see.observe(main.querySelector('tbody'), { childList: true });
  button.click(); for (let i = 0; i < 300 && n() < 1000; i++) await sleep(10); await sleep(20); see.disconnect(); other.port1.close();
  out.loadAll = { rows: n(), left, portions: drawn.length, turns: new Set(drawn).size }; VIEWS.calls = keep; return out;
""")

# 16. Places: a place far down the list opens where it stands, and only the rows near the reader are ever made
do("places", """
  const real = window.fetch, places = Array.from({ length: 400 }, (_, i) => ({ id: i + 1, name: 'Place number ' + i, name_from: 'x', name_basis: 'DATA', lat: 1, lon: 2, n: 1, kinds: { Test: 1 }, first_ts: 1.6e12, last_ts: 1.6e12, point_ids: [i] }));
  window.fetch = (u, o) => new URL(u, location.origin).pathname === '/api/locations' ? Promise.resolve(new Response(JSON.stringify({ total: 400, items: places.map((p, i) => ({ id: i, lat: 1, lon: 2, kind: 'Test', ts: 1.6e12, source: '' })), places, kinds: [{ kind: 'Test', n: 400 }] }))) : real(u, o);
  let made = 0; const make = document.createElement; document.createElement = function (t) { if (t === 'tr') made++; return make.apply(this, arguments); };
  try {
    PLC.open.clear(); await shown('#/map'); const main = document.getElementById('main'), rowOf = i => [...main.querySelectorAll('tr.clickable')].find(r => new RegExp('Place number ' + i + '\\\\b').test(r.textContent));
    const out = { first: main.querySelectorAll('tr.clickable').length, made }; const frame = main.querySelector('.tablewrap table.t tr.clickable').closest('.tablewrap');
    for (let i = 0; i < 40 && !rowOf(200); i++) { frame.scrollTop = frame.scrollHeight; main.querySelector('.page').scrollTop = 1e6; await sleep(30); await frames(2); }
    if (!rowOf(200)) return { ...out, rows: main.querySelectorAll('tr.clickable').length, more: main.querySelector('.automore')?.outerHTML, text: main.querySelector('tr.clickable')?.textContent.slice(0, 80), frame: [frame.scrollTop, frame.scrollHeight, frame.clientHeight] };
    const row = rowOf(200); row.scrollIntoView({ block: 'center' }); await frames(); const y = row.getBoundingClientRect().top, before = main.querySelectorAll('tr.clickable').length;
    row.focus({ preventScroll: true }); row.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })); await frames();
    const again = rowOf(200); out.opened = !!again && again.getAttribute('aria-expanded') === 'true' && !!again.nextElementSibling?.classList.contains('sub'); out.moved = again ? Math.abs(again.getBoundingClientRect().top - y) : null;
    out.kept = main.querySelectorAll('tr.clickable').length >= before; out.focus = document.activeElement === again; again?.click(); await frames(); out.closed = !main.querySelector('tr.sub');
    return out;
  } finally { window.fetch = real; document.createElement = make; }
""")

# 17. a page that is left while it is still loading, or whose data could not be read once, opens normally the next time
do("left while loading", """
  const real = window.fetch, main = document.getElementById('main'), seen = () => ({ error: main.querySelector('.err')?.innerText || '', days: main.querySelectorAll('[data-day], .cal td, .calday, .mday').length, text: main.innerText.length });
  await shown('#/calls'); for (const k of Object.keys(CAL_CACHE)) delete CAL_CACHE[k];
  window.fetch = (u, o) => new URL(u, location.origin).pathname !== '/api/calendar' ? real(u, o) : new Promise((res, rej) => { o?.signal?.addEventListener('abort', () => rej(o.signal.reason)); setTimeout(() => res(real(u)), 250); });
  const out = {};
  try {
    location.hash = '#/calendar'; await sleep(60); location.hash = '#/calls'; await sleep(30); await shown('#/calendar'); await frames(); out.left = seen();
    await shown('#/calls'); for (const k of Object.keys(CAL_CACHE)) delete CAL_CACHE[k];
    window.fetch = (u, o) => new URL(u, location.origin).pathname !== '/api/calendar' ? real(u, o) : Promise.reject(new Error('not now'));
    await shown('#/calendar'); out.refused = seen().error; window.fetch = real; await shown('#/calls'); await shown('#/calendar'); await frames(); out.again = seen();
  } finally { window.fetch = real; }
  return out;
""")
w.console_errors[:] = [e for e in w.console_errors if "not now" not in e]       # the failure this step made on purpose

# 13. Ctrl+F: a conversation is searched with its own field, which covers what is not drawn; other pages by their text
from PySide6.QtWidgets import QInputDialog  # noqa: E402
if not ONLY or "find keys" in ONLY:
    asked = []
    QInputDialog.getText = staticmethod(lambda *a, **k: (asked.append(1), ("", False))[1])
    js(f"location.hash = '#/chats/{LONG}'")
    until(f"LAST_HASH === '#/chats/{LONG}' && !!msgs()")
    w.find_in_page()
    for _ in range(100):
        field = js("document.activeElement === document.querySelector('.thread input[type=search]')")
        if field or asked:
            break
        wait(100)
    in_chat = len(asked)
    do("calls", "await shown('#/calls'); return 1;") if not ONLY else js("location.hash = '#/calls'")
    until("LAST_HASH === '#/calls' && !msgs()")
    w.find_in_page()
    for _ in range(100):
        if len(asked) > in_chat:
            break
        wait(100)
    LEFT.discard("find keys")
    seen["find keys"] = {"field": field, "asked in the chat": in_chat, "asked elsewhere": len(asked) - in_chat}

# 15. a PDF and Ctrl+A hold the whole page, not only what is drawn on the screen (here: the newest 400 or so messages)
if not ONLY or "whole page" in ONLY:
    js("window.__r = null; (async () => { await shown('#/chats/" + LONG + "'); const l = CHATS.thread.win.list(); CHAT.from = msToDayKey(l[l.length - 400].created_ts); await route(); await frames();"
       " return CHATS.thread.win.list().length; })().then(n => window.__r = String(n), e => window.__r = 'failed ' + e)")
    listed = int(until("window.__r"))
    pdf = os.path.join(SETTINGS, "page.pdf")
    from PySide6.QtWidgets import QFileDialog  # noqa: E402
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (pdf, ""))
    drawn = js("stretch().n")
    w.save_pdf()
    end = time.time() + 200
    while "written" not in w.statusBar().currentMessage() and time.time() < end:
        wait(100)
    from PySide6.QtPdf import QPdfDocument  # noqa: E402
    doc = QPdfDocument()
    doc.load(pdf)
    text = " ".join(" ".join(doc.getAllText(n).text().split()) for n in range(doc.pageCount()))
    after = js("stretch().n")
    w.select_all() if hasattr(w, "select_all") else w.view.page().triggerAction(w.view.page().WebAction.SelectAll)
    until("String(getSelection()).includes('the newest message')", 60)
    LEFT.discard("whole page")
    days = json.loads(js("JSON.stringify(CHATS.thread.win.list().map(m => fmtDay(m.created_ts)))"))
    seen["whole page"] = {"listed": listed, "drawn": drawn, "drawn after": after, "pages": doc.pageCount(),
                          "newest": text.count("the newest message"), "days missing": sum(d not in text for d in set(days)), "days": len(set(days)),
                          "filter named": "From " in text and "Filters in effect" in text,
                          "selected": js("[...msgs().querySelectorAll('.bubble, .sysline')].filter(b => getSelection().containsNode(b, true)).length")}
    print(f"{time.time() - T0:6.1f} s  whole page", file=sys.stderr, flush=True)

seen["console errors"] = w.console_errors[:5]
seen["steps that do not exist"] = sorted(LEFT)
print(json.dumps(seen, ensure_ascii=True))
leave()
