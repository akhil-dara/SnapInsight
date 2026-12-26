"""Interface-flaw checks for SnapInsight, run inside the real desktop window.

Opens a case in the desktop app (no network, no server), visits every page at several window sizes, and
measures in the rendered page what makes an examiner stumble:

  error        script errors, a page that fails to load, an empty page, values squeezed to a few characters,
               text cut off with no way to read it, the page scrolling sideways, controls without a name
  warning      table cells one or two words wide, tiny text, images without a text alternative,
               a filter bar wrapping onto more than three rows
  WCAG 2.2     used as design rules, all at error level: text contrast under 4.5 to 1 (3 to 1 for large text, 1.4.3);
               a target under 24 by 24 px without room around it (2.5.8); a control that shows no focus (2.4.7) or is
               hidden behind a sticky bar when it has the focus (2.4.11)

Usage:  python tools/ux_audit.py <case folder> [--routes a,b,c] [--widths 1920x1080,1366x768,1100x760] [--out report.json] [--shots folder]
Exit code 1 when any error-level finding remains.
"""
from __future__ import annotations

import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DEFAULT_ROUTES = ["overview", "account", "chats", "@chat", "groups", "people", "@person", "calls", "calendar", "@calendar-day",
                  "timeline", "media", "links", "memories", "stories", "ai", "map", "traces", "list/saved", "list/unopened", "list/captures",
                  "vault", "recovery", "recovered", "artifacts", "@artifact", "evidence", "tagged"]

PROBE = r"""
(() => { try { return JSON.stringify((() => {
  const main = document.getElementById('main');
  const out = { errors: [], warnings: [], stats: {} };
  const vis = e => { if (e.closest('details:not([open]) > :not(summary)')) return false; const r = e.getBoundingClientRect(); const cs = getComputedStyle(e); return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0'; };
  const name = e => (e.getAttribute('aria-label') || e.getAttribute('title') || e.innerText || e.value || e.getAttribute('placeholder')
    || (e.labels && e.labels.length ? [...e.labels].map(l => l.innerText).join(' ') : '') || (e.closest('label') ? e.closest('label').innerText : '') || '').trim();
  const where = e => { const t = (e.innerText || e.getAttribute('aria-label') || e.className || e.tagName).toString().replace(/\s+/g, ' ').trim(); return e.tagName.toLowerCase() + (e.className && typeof e.className === 'string' ? '.' + e.className.split(' ')[0] : '') + ' "' + t.slice(0, 50) + '"'; };
  const add = (lvl, kind, e, extra) => { const list = out[lvl]; if (list.filter(x => x.kind === kind).length < 6) list.push({ kind, at: e ? where(e) : '', ...(extra || {}) }); out.stats[kind] = (out.stats[kind] || 0) + 1; };
  if (!main) { add('errors', 'no-main'); return out; }
  const err = main.querySelector('.err[role=alert], .err');
  if (err && vis(err)) add('errors', 'page-error', err);
  if ((main.innerText || '').trim().length < 30 && !main.querySelector('img,canvas,svg')) add('errors', 'empty-page', main);
  // values squeezed: label/value lists where the value got almost no room
  for (const dd of main.querySelectorAll('dl.kv > dd')) {
    if (!vis(dd)) continue;
    const t = (dd.innerText || '').trim(), w = dd.getBoundingClientRect().width;
    if (t.length > 10 && w < 110) add('errors', 'squeezed-value', dd, { width: Math.round(w) });
  }
  // text cut off (ellipsis or hidden overflow) without a title to read it
  for (const e of main.querySelectorAll('*')) {
    if (e.children.length || !vis(e)) continue;
    const t = (e.innerText || '').trim(); if (!t) continue;
    const cs = getComputedStyle(e);
    const clipX = (cs.textOverflow === 'ellipsis' || cs.overflowX === 'hidden' || cs.overflow === 'hidden') && e.scrollWidth > e.clientWidth + 2;
    const clamped = cs.webkitLineClamp && cs.webkitLineClamp !== 'none' && e.scrollHeight > e.clientHeight + 2;
    if ((clipX || clamped) && !e.closest('[title]') && !e.closest('.clamp') && !e.closest('.dd') && !e.closest('.conv .prev')) add(clamped ? 'warnings' : 'errors', 'text-cut-off', e);
  }
  // sideways scrolling of the page itself (tables may scroll inside their own box)
  for (const sc of [main, main.querySelector('.page'), main.querySelector('.split > .main'), main.querySelector('.thread')].filter(Boolean)) {
    if (sc.scrollWidth > sc.clientWidth + 4) add('errors', 'page-scrolls-sideways', sc, { by: sc.scrollWidth - sc.clientWidth });
  }
  for (const e of main.querySelectorAll('.page > *, .facets, .tools, .page-head')) {
    const r = e.getBoundingClientRect(); if (r.right > window.innerWidth + 2 && vis(e) && !e.closest('.tablewrap')) add('errors', 'off-screen-right', e, { by: Math.round(r.right - window.innerWidth) });
  }
  // controls must have a name
  for (const e of document.querySelectorAll('button, a[href], [role=button], input, select')) {
    if (!vis(e) || e.closest('.dd-native')) continue;
    if (!name(e) && !e.querySelector('img[alt]:not([alt=""])')) add('errors', 'control-without-name', e);
    // a checkbox or radio inside its label is clicked through the whole label, so the label is the target
    const r = ((e.type === 'checkbox' || e.type === 'radio') && e.closest('label') ? e.closest('label') : e).getBoundingClientRect();
  }
  // tables: cells crushed to a word or two
  for (const td of main.querySelectorAll('table.t td')) {
    if (!vis(td)) continue;
    const t = (td.innerText || '').trim(), r = td.getBoundingClientRect();
    if (t.length > 14 && !/\s/.test(t) === false && r.width < 60) add('warnings', 'crushed-cell', td, { width: Math.round(r.width) });
  }
  // filter bars wrapping onto many rows
  for (const bar of main.querySelectorAll('.facets, .thread .tools')) {
    if (!vis(bar)) continue;
    const mids = [...bar.children].filter(vis).map(c => { const r = c.getBoundingClientRect(); return r.top + r.height / 2; }).sort((a, b) => a - b);
    const tops = new Set(); let lastRow = -1e9; for (const y of mids) { if (y - lastRow > 16) { tops.add(Math.round(y)); lastRow = y; } }
    if (tops.size > 3) add('warnings', 'toolbar-many-rows', bar, { rows: tops.size });
  }
  // small text and contrast on a sample of text nodes
  const lum = c => { let m, scale = 255;
    if (/^color\(srgb/.test(c)) { m = c.replace(/^color\(srgb\s*/, '').match(/[\d.]+/g); scale = 1; } else m = c.match(/[\d.]+/g);
    if (!m || m.length < 3) return null;
    const [r, g, b] = m.slice(0, 3).map(Number).map(v => { v /= scale; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const bgOf = e => { for (let x = e; x; x = x.parentElement) { const c = getComputedStyle(x).backgroundColor; if (c && !/rgba\(0, 0, 0, 0\)|transparent/.test(c)) { const a = c.match(/rgba?\(([^)]+)\)/); if (a && a[1].split(',').length === 4 && parseFloat(a[1].split(',')[3]) < 0.9) continue; if (/color\(srgb [^)]*\/\s*0?\.[0-8]/.test(c)) continue; return c; } } return 'rgb(255,255,255)'; };
  let n = 0;
  for (const e of main.querySelectorAll('p, span, td, dd, dt, div, a, h1, h2, h3, h4, label, small, b')) {
    if (n > 600) break;
    if (![...e.childNodes].some(c => c.nodeType === 3 && c.textContent.trim())) continue;
    if (!vis(e) || e.closest('.vposter, .viewer, .mthumb, .tile .im, .imbadge')) continue;
    n++;
    const cs = getComputedStyle(e), fs = parseFloat(cs.fontSize);
    if (fs < 10.5) add('warnings', 'tiny-text', e, { px: fs });
    const L1 = lum(cs.color), L2 = lum(bgOf(e));
    if (L1 !== null && L2 !== null) {
      const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
      // WCAG 2.2, 1.4.3 Contrast (Minimum): 4.5 to 1, or 3 to 1 for large text
      const large = fs >= 24 || (fs >= 18.66 && parseInt(cs.fontWeight) >= 700);
      if (ratio < (large ? 3 : 4.5) && parseFloat(cs.opacity) > 0.5) add('errors', 'contrast-under-4.5', e, { ratio: Math.round(ratio * 100) / 100 });
    }
  }
  for (const img of main.querySelectorAll('img')) if (vis(img) && !img.hasAttribute('alt')) add('warnings', 'image-without-alt', img);
  out.stats.text_checked = n;
  // ---- WCAG 2.2 rules, used here as design rules -------------------------------------------------------------
  // 2.5.8 Target Size (Minimum): a target is 24 by 24 CSS px, or has room around it: a 24 px circle centred on it
  // touches no other target (and no other small target's circle).  A link inside a sentence is exempt.
  const inView = r => r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth;
  const box = e => ((e.type === 'checkbox' || e.type === 'radio') && e.closest('label') ? e.closest('label') : e).getBoundingClientRect();
  const inSentence = e => e.tagName === 'A' && getComputedStyle(e).display.startsWith('inline')
    && [...e.parentElement.childNodes].some(c => c.nodeType === 3 && c.textContent.trim().length > 1);
  const targets = [...document.querySelectorAll('button, a[href], [role=button], [role=tab], input:not([type=hidden]), select, summary, [tabindex]:not([tabindex="-1"])')]
    .filter(e => vis(e) && !e.disabled && !e.closest('.dd-native')).map(e => ({ e, r: box(e) })).filter(t => inView(t.r));
  for (const t of targets) {
    const { e, r } = t;
    if ((r.width >= 23.5 && r.height >= 23.5) || inSentence(e)) continue;
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    let near = null;
    for (const o of targets) {
      if (o === t || o.e.contains(e) || e.contains(o.e)) continue;
      const small = o.r.width < 23.5 || o.r.height < 23.5;
      const d = small ? Math.hypot(o.r.left + o.r.width / 2 - cx, o.r.top + o.r.height / 2 - cy)
        : Math.hypot(Math.max(o.r.left - cx, 0, cx - o.r.right), Math.max(o.r.top - cy, 0, cy - o.r.bottom));
      if (d < (small ? 24 : 12)) { near = o.e; break; }
    }
    if (near) add('errors', 'target-under-24px', e, { size: Math.round(r.width) + 'x' + Math.round(r.height), crowds: where(near) });
  }
  out.stats.targets_checked = targets.length;
  // 2.4.7 Focus Visible and 2.4.11 Focus Not Obscured (Minimum): a control that takes the focus shows it, and is not
  // wholly hidden behind a sticky bar or a panel when it has it.
  const look = e => { const c = getComputedStyle(e); return [c.outlineStyle !== 'none' && parseFloat(c.outlineWidth) >= 1 ? c.outlineWidth + c.outlineColor : '', c.boxShadow, c.borderColor, c.backgroundColor, c.color, c.textDecorationLine].join('|'); };
  const had = document.activeElement, sx = [...document.querySelectorAll('*')].filter(x => x.scrollTop || x.scrollLeft).map(x => [x, x.scrollTop, x.scrollLeft]);
  let focused = 0;
  for (const { e } of targets) {
    if (focused >= 80) break;
    if (e.tabIndex < 0) continue;
    const kids = [...e.querySelectorAll('*')].slice(0, 12), wraps = [e.parentElement, e.parentElement && e.parentElement.parentElement].filter(Boolean);
    const before = [e, ...kids, ...wraps].map(look);
    e.focus();
    if (document.activeElement !== e) continue;
    focused++;
    const after = [e, ...kids, ...wraps].map(look);
    if (before.every((v, i) => v === after[i])) add('errors', 'focus-not-visible', e);
    const r = e.getBoundingClientRect();
    if (r.width && r.height && inView(r)) {
      const pts = [[r.left + r.width / 2, r.top + r.height / 2], [r.left + 3, r.top + 3], [r.right - 3, r.bottom - 3], [r.left + 3, r.bottom - 3], [r.right - 3, r.top + 3]]
        .filter(([x, y]) => x >= 0 && y >= 0 && x < innerWidth && y < innerHeight);
      const shown = pts.some(([x, y]) => { const top = document.elementFromPoint(x, y); return top && (top === e || e.contains(top) || top.contains(e)); });
      if (pts.length && !shown) add('errors', 'focus-obscured', e);
    }
  }
  if (document.activeElement && document.activeElement !== had) document.activeElement.blur();
  for (const [x, t, l] of sx) { x.scrollTop = t; x.scrollLeft = l; }
  out.stats.focus_checked = focused;
  return out;
})()); } catch (e) { return JSON.stringify({ errors: [{ kind: 'probe-exception', at: String(e && e.stack || e).slice(0, 300) }], warnings: [], stats: {} }); } })()
"""


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    case_dir = os.path.abspath(argv[0])
    routes, widths, out_path, shots = DEFAULT_ROUTES, ["1920x1080", "1366x768", "1100x760"], None, None
    it = iter(argv[1:])
    for a in it:
        if a == "--routes":
            routes = next(it).split(",")
        elif a == "--widths":
            widths = next(it).split(",")
        elif a == "--out":
            out_path = next(it)
        elif a == "--shots":
            shots = next(it)
            os.makedirs(shots, exist_ok=True)
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
    from snapinsight.desktop import app as desk
    desk.register_scheme()
    qapp = QApplication.instance() or QApplication(sys.argv)
    w = desk.MainWindow()
    w.show()
    w.open_case(case_dir, "overview")

    def wait(ms):
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def js(code, timeout=20000):
        res = {"v": None, "done": False}
        loop = QEventLoop()

        def got(v):
            res["v"], res["done"] = v, True
            loop.quit()
        w.view.page().runJavaScript(code, 0, got)
        QTimer.singleShot(timeout, loop.quit)
        loop.exec()
        return res["v"]

    def settle(max_ms=45000):
        """Wait until the page that was asked for is the one shown: the router has finished with this address and
        nothing is marked busy.  (Looking only at the busy mark photographs the loading placeholder on a slow computer.)"""
        t0 = time.time()
        wait(400)
        while (time.time() - t0) * 1000 < max_ms:
            ready = js("(() => { const m = document.getElementById('main'); return !!m && !m.getAttribute('aria-busy') "
                       "&& typeof LAST_HASH !== 'undefined' && LAST_HASH === location.hash && !m.querySelector(':scope > .page > .skel'); })()")
            if ready:
                return fresh()
            wait(250)
        return False

    frame = {"n": 0}

    def fresh(max_ms=20000):
        """Wait until a picture of the window shows the page as it is now.

        The engine hands finished frames to the window some time after the page changed, and on a slow computer
        that takes long enough for a picture to show the page before.  A two-pixel mark in the corner of the page
        is given a new colour; the picture is current once that colour is in it."""
        from PySide6.QtCore import QPoint
        frame["n"] += 1
        rgb = (40 + frame["n"] * 67 % 180, 40 + frame["n"] * 131 % 180, 40 + frame["n"] * 29 % 180)
        js("(() => { let m = document.getElementById('__frame'); if (!m) { m = document.createElement('div'); m.id = '__frame'; "
           "m.style.cssText = 'position:fixed;left:0;top:0;width:2px;height:2px;z-index:2147483647;pointer-events:none'; "
           "document.documentElement.append(m); } m.style.background = 'rgb(%d,%d,%d)'; })()" % rgb)
        at = w.view.mapTo(w, QPoint(0, 0))
        t0 = time.time()
        while (time.time() - t0) * 1000 < max_ms:
            c = w.grab().toImage().pixelColor(at.x(), at.y())
            if max(abs(c.red() - rgb[0]), abs(c.green() - rgb[1]), abs(c.blue() - rgb[2])) <= 3:
                return True
            wait(120)
        return False

    wait(4000)
    # resolve the routes that need an example (a chat, a person, a day, a table)
    ex = {}
    if not ex:          # runJavaScript cannot await: run it, then read the result
        js("""window.__ex = null; (async () => { const c = (await (await fetch('/api/conversations')).json()).conversations.find(x => x.message_count > 20);
            const o = await (await fetch('/api/overview')).json(); const cal = await (await fetch('/api/calendar?tzmin=0')).json();
            const a = (await (await fetch('/api/artifacts')).json()).items.sort((x, y) => y.rows - x.rows)[0];
            window.__ex = JSON.stringify({ chat: c ? c.conv_id : '', person: o.meta.owner_user_id || '', day: cal.last || '', artifact: a ? a.name : '' }); })()""")
        for _ in range(60):
            v = js("window.__ex")
            if isinstance(v, str) and v.startswith("{"):
                ex = json.loads(v)
                break
            wait(250)
    resolved = []
    for r in routes:
        if r == "@chat":
            r = "chats/" + ex.get("chat", "")
        elif r == "@person":
            r = "person/" + ex.get("person", "")
        elif r == "@calendar-day":
            r = "calendar/" + ex.get("day", "")
        elif r == "@artifact":
            r = "artifacts/" + ex.get("artifact", "")
        resolved.append(r)
    report = {"case": case_dir, "when": time.strftime("%Y-%m-%d %H:%M:%S"), "results": []}
    for size in widths:
        wd, ht = (int(x) for x in size.split("x"))
        w.resize(wd, ht)
        wait(600)
        fresh()
        for r in resolved:
            w.console_errors.clear()
            js(f"location.hash = '#/{r}'")
            shown = settle()
            if r.startswith("chats/"):          # open a message so the record panel is measured too
                js("(() => { const b = document.querySelector('.bubble'); if (b) b.click(); })()")
                wait(2500)
            res = js(PROBE, 30000)
            if isinstance(res, str):
                try:
                    res = json.loads(res)
                except ValueError:
                    res = None
            if not isinstance(res, dict):
                res = {"errors": [{"kind": "probe-failed"}], "warnings": [], "stats": {}}
            for e in w.console_errors:
                res["errors"].append({"kind": "script-error", "at": e[:200]})
            if not shown:
                res["errors"].append({"kind": "page-did-not-finish-loading", "at": r})
            if shots:                           # one picture per page and size, to look at what the numbers describe
                fn = os.path.join(shots, f"{size}_{r.replace('/', '_')[:60]}.png")
                w.grab().save(fn)
                res["screenshot"] = fn
            report["results"].append({"route": r, "size": size, **res})
            mark = "FAIL" if res["errors"] else ("warn" if res["warnings"] else "ok")
            print(f"{mark:4}  {size:9}  {r[:40]:40}  errors {len(res['errors'])}  warnings {len(res['warnings'])}"
                  + ("  " + ", ".join(sorted({e['kind'] for e in res['errors']})) if res["errors"] else ""), flush=True)
    errs = sum(len(x["errors"]) for x in report["results"])
    warns = sum(len(x["warnings"]) for x in report["results"])
    report["summary"] = {"pages": len(report["results"]), "errors": errs, "warnings": warns}
    if out_path:
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=1)
    print(json.dumps(report["summary"]))
    w.close()
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
