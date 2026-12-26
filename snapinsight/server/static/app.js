/* SnapInsight front-end. Vanilla JS, no dependencies, no network beyond 127.0.0.1.
   Every piece of evidence is inserted as text (never innerHTML). */
"use strict";

// ------------------------------------------------------------------ icons
const ICONS = {
  logo: '<path d="M6 19V5h6.5a4.5 4.5 0 0 1 0 9H6"/><path d="M13 14l5 5"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  overview: '<rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/><rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/>',
  chat: '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/>',
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0"/><path d="M12 17.5V21"/>',
  people: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.5a3.5 3.5 0 0 1 0 7"/><path d="M18 14a6 6 0 0 1 3.5 6"/>',
  media: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 16-5-5-9 9"/>',
  memories: '<path d="M4 7h3l2-3h6l2 3h3v12H4z"/><circle cx="12" cy="13" r="3.5"/>',
  play: '<path d="M7 5v14l12-7z" fill="currentColor" stroke="none"/>',
  calendar: '<rect x="3.5" y="5" width="17" height="15" rx="2"/><path d="M3.5 10h17M8 3v4M16 3v4"/>',
  right: '<path d="m10 6 6 6-6 6"/>',
  filter: '<path d="M4 5h16l-6 7.5V19l-4 1.5v-8z"/>',
  spark: '<path d="M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5 18 18M6 18l2.5-2.5M15.5 8.5 18 6"/>',
  pause: '<path d="M8 5v14M16 5v14"/>',
  map: '<path d="M9 4 3 6v14l6-2 6 2 6-2V4l-6 2z"/><path d="M9 4v14M15 6v14"/>',
  timeline: '<path d="M12 3v18"/><circle cx="12" cy="7" r="2"/><circle cx="12" cy="17" r="2"/><path d="M14 7h6M4 17h6"/>',
  recover: '<path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v5h5"/><path d="M12 8v4l3 2"/>',
  stack: '<path d="m12 3 9 5-9 5-9-5z"/><path d="m3 13 9 5 9-5"/>',
  shield: '<path d="M12 3 4 6v6c0 4.5 3.4 8.2 8 9 4.6-.8 8-4.5 8-9V6z"/><path d="m9 12 2 2 4-4"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
  x: '<path d="M18 6 6 18M6 6l12 12"/>',
  bookmark: '<path d="M6 3h12v18l-6-4-6 4z"/>',
  eye: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  camera: '<path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/>',
  image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 16-5-5-9 9"/>',
  video: '<rect x="3" y="6" width="13" height="12" rx="2"/><path d="m16 10 5-3v10l-5-3"/>',
  share: '<circle cx="18" cy="5" r="2.5"/><circle cx="6" cy="12" r="2.5"/><circle cx="18" cy="19" r="2.5"/><path d="m8.2 10.8 7.6-4.6M8.2 13.2l7.6 4.6"/>',
  sticker: '<path d="M14 3H6a3 3 0 0 0-3 3v12a3 3 0 0 0 3 3h8l7-7V6a3 3 0 0 0-3-3z"/><path d="M14 21v-4a3 3 0 0 1 3-3h4"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/>',
  bell: '<path d="M6 16V11a6 6 0 1 1 12 0v5l2 2H4z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
  flame: '<path d="M12 3c3 4 6 6 6 11a6 6 0 0 1-12 0c0-3 2-5 3-7 1 2 2 3 3 3 0-3-1-5 0-7z"/>',
  file: '<path d="M14 3H6v18h12V7z"/><path d="M14 3v4h4"/>',
  check: '<path d="m5 12 5 5 9-10"/>',
  alert: '<path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17v.5"/>',
  download: '<path d="M12 4v11M7 10l5 5 5-5M5 20h14"/>',
  link: '<path d="M10 14a4 4 0 0 0 6 0l3-3a4 4 0 0 0-6-6l-1 1"/><path d="M14 10a4 4 0 0 0-6 0l-3 3a4 4 0 0 0 6 6l1-1"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 9-9M17 6l3 3"/>',
  lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
  clock: '<circle cx="12" cy="13" r="7.5"/><path d="M12 9v4l2.5 2M9.5 3h5"/>',
  smile: '<circle cx="12" cy="12" r="9"/><path d="M8.5 14.5a4.5 4.5 0 0 0 7 0M9 9.5h.01M15 9.5h.01"/>',
  user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
  reply: '<path d="M10 8 4 13l6 5"/><path d="M4 13h10a6 6 0 0 1 6 6"/>',
  ghost: '<path d="M6 20V10a6 6 0 0 1 12 0v10l-2-2-2 2-2-2-2 2-2-2z"/><path d="M10 10v1M14 10v1"/>',
  game: '<rect x="2" y="7" width="20" height="11" rx="5"/><path d="M7 11v3M5.5 12.5h3M16 12h.01M18 14h.01"/>',
  group: '<circle cx="8" cy="9" r="3"/><circle cx="16.5" cy="9" r="3"/><path d="M2 20a6 6 0 0 1 10.5-4"/><path d="M11 20a5.5 5.5 0 0 1 11 0"/>',
  phone: '<path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2z"/>',
  down: '<path d="m6 9 6 6 6-6"/>',
  left: '<path d="m14 6-6 6 6 6"/>', right: '<path d="m10 6 6 6-6 6"/>', retry: '<path d="M4 12a8 8 0 1 0 2.5-5.8"/><path d="M4 4v4h4"/>',
  cloud: '<path d="M7 18a4.5 4.5 0 0 1-.6-8.96A6 6 0 0 1 18 10.5a3.8 3.8 0 0 1-.5 7.5z"/><path d="M12 11v6M9.5 14.5 12 17l2.5-2.5"/>',
  pin: '<path d="M12 21s-7-6.5-7-12a7 7 0 0 1 14 0c0 5.5-7 12-7 12z"/><circle cx="12" cy="9" r="2.5"/>',
};
const ICON_EL = new Map();               // each drawing is parsed once and copied from then on
function icon(name, cls = "i") {
  let s = ICON_EL.get(name);
  if (!s) {
    s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true");
    s.innerHTML = ICONS[name] || ICONS.info; // static, authored SVG only
    ICON_EL.set(name, s);
  }
  const c = s.cloneNode(true); c.setAttribute("class", cls);
  return c;
}

// ------------------------------------------------------------------ dom helpers
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "style") el.style.cssText = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat(Infinity)) {
    if (k === null || k === undefined || k === false) continue;
    el.append(k instanceof Node ? k : document.createTextNode(String(k)));
  }
  return el;
}
const $ = (s, r = document) => r.querySelector(s);
const NUM = new Intl.NumberFormat("en-US");
const fmtN = n => typeof n === "number" ? NUM.format(n) : String(n ?? 0);
const fmtBytes = b => { if (!b) return "0 B"; const u = ["B", "KB", "MB", "GB"]; let i = 0; while (b >= 1024 && i < 3) { b /= 1024; i++; } return b.toFixed(i ? 1 : 0) + " " + u[i]; };
let TZ = localStorage.getItem("si.tz") || "utc";
let DEVICE_TZ = null; // IANA zone recorded by the device itself (set from the case overview)
function tzName() { return TZ === "utc" ? "UTC" : (TZ === "device" && DEVICE_TZ ? DEVICE_TZ : undefined); }
function tzOpt(o) { const z = tzName(); if (z) o.timeZone = z; return o; }
// Building a date formatter is slow (it loads the time zone); using one is fast.  Each kind is built once per zone.
const DATE_KINDS = {
  sec: { year: "numeric", month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false },
  min: { year: "numeric", month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false },
  time: { hour: "2-digit", minute: "2-digit", hour12: false },
  day: { weekday: "short", year: "numeric", month: "long", day: "numeric" },
  date: { year: "numeric", month: "short", day: "2-digit" },
  offset: { timeZoneName: "shortOffset" },
  parts: { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false },
  zoned: { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" },
};
const DATE_FMT = new Map();
function dateFmt(kind, zone = tzName()) {
  const key = kind + " " + (zone || "");
  let f = DATE_FMT.get(key);
  if (!f) DATE_FMT.set(key, f = new Intl.DateTimeFormat("en-GB", zone ? { ...DATE_KINDS[kind], timeZone: zone } : DATE_KINDS[kind]));
  return f;
}
const SUFFIX = new Map();                // zone and quarter of an hour -> " UTC+5:30" (clocks change on a quarter)
function tzSuffix(ms) {                  // the numeric offset, so a time can never be mistaken for UTC
  if (TZ === "utc") return " UTC";
  const key = (tzName() || "") + " " + Math.floor(ms / 900000);
  let t = SUFFIX.get(key);
  if (t === undefined) {
    try { const part = dateFmt("offset").formatToParts(new Date(ms)).find(p => p.type === "timeZoneName"); t = part ? " " + part.value.replace("GMT", "UTC") : ""; }
    catch (e) { t = ""; }
    if (SUFFIX.size > 50000) SUFFIX.clear();
    SUFFIX.set(key, t);
  }
  return t;
}
function fmtTs(ms, withSec = true) { return !ms || ms < 1e11 ? "—" : dateFmt(withSec ? "sec" : "min").format(new Date(ms)) + tzSuffix(ms); }
function fmtTime(ms) { return dateFmt("time").format(new Date(ms)); }
function fmtDay(ms) { return dateFmt("day").format(new Date(ms)); }
function fmtDate(ms) { return !ms || ms < 1e11 ? "—" : dateFmt("date").format(new Date(ms)); }
function isoTs(ms) { return ms && ms > 1e11 ? new Date(ms).toISOString() : ""; }
// The number the phone stored, under the time it means, so that anyone can repeat the conversion.
function epochNote(ms) { return ms && ms > 1e11 ? h("div", { class: "mono faint epoch", title: "The number as stored: Unix time in milliseconds" }, `${ms} · ${isoTs(ms)}`) : null; }
// Reads a stored number as a time: only in a column about time, and only if it falls in the years a phone can hold.
function storedTime(col, v) {
  const n = typeof v === "number" ? v : /^\d{10,17}$/.test(v) ? Number(v) : NaN;
  if (!(n > 0) || !/time|date|stamp|expir|since|until|created|latest|last|_ts$|^ts$|_at$|At$|_utc$|_ms$/i.test(col)) return null;
  const units = [[n, "Unix time in milliseconds"], [n * 1000, "Unix time in seconds"], [n / 1000, "Unix time in microseconds"], [n / 1000 - 11644473600000, "microseconds since 1601"]];
  const hit = units.find(([ms]) => ms > 1262304000000 && ms < 2082758400000);          // 2010 to 2035
  return hit ? { ms: Math.round(hit[0]), unit: hit[1] } : null;
}
const PALETTE = ["#1d3d8f", "#2b7149", "#8f5a06", "#7a2e8e", "#0f6f78", "#9b2f4f", "#4b5a12", "#5b4636"];
function avatar(name, id, size, rel) {
  // size: falsy = 34px, true/"lg" = 64px, "xl" = 104px.  rel = picture found on the device (never fetched from the network).
  const s = (id || name || "?"); let x = 0; for (const c of s) x = (x * 31 + c.charCodeAt(0)) >>> 0;
  const ini = (name || "?").replace(/[^\p{L}\p{N} ]/gu, "").trim().split(/\s+/).map(w => w[0]).slice(0, 2).join("").toUpperCase() || "?";
  const cls = "avatar" + (size === "xl" ? " xl" : size ? " lg" : "");
  const el = h("div", { class: cls, style: `background:${PALETTE[x % PALETTE.length]}`, "aria-hidden": "true" }, ini);
  if (rel) {
    const img = h("img", { src: size === "xl" ? fileUrl(rel) : thumbUrl(rel), alt: "", loading: "lazy" });
    img.addEventListener("error", () => { img.remove(); el.classList.remove("pic"); });
    el.classList.add("pic"); el.append(img);
  }
  return el;
}
function toast(msg) { const t = h("div", { class: "toast", role: "status" }, msg); document.body.append(t); setTimeout(() => t.remove(), 2200); }
// Copy text to the clipboard: the clipboard API where the page has it, otherwise the classic route.
async function copyText(text, what = "Copied") {
  text = String(text ?? "");
  let ok = false;
  // The direct route first: it is synchronous and works in the desktop app.  The clipboard API is the
  // fallback, raced against a timer because an embedded engine may leave its permission request unanswered.
  const ta = document.createElement("textarea");
  ta.value = text; ta.setAttribute("readonly", ""); ta.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
  document.body.append(ta); ta.select(); ta.setSelectionRange(0, text.length);
  try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
  ta.remove();
  if (!ok && navigator.clipboard && window.isSecureContext) {
    try { ok = await Promise.race([navigator.clipboard.writeText(text).then(() => true), new Promise(r => setTimeout(() => r(false), 1500))]); } catch (_) { ok = false; }
  }
  toast(ok ? what : "Could not copy. Select the text and press Ctrl+C.");
  return ok;
}
function copyBtn(text, label = "Copy") {
  return h("button", { class: "iconbtn", title: label, "aria-label": label, onclick: e => { e.stopPropagation(); copyText(text); } }, icon("copy"));
}
// The readable text of an element, without the small tags and buttons that sit beside a value.
function plainText(el) {
  if (!el) return "";
  const c = el.cloneNode(true);
  c.querySelectorAll("button, .provbtn, .basis, .stamp, svg, .k, .iconbtn").forEach(x => x.remove());
  return (c.innerText || c.textContent || "").replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
}
// Every <select> gets the app's own list.  The <select> itself stays (hidden) and remains the source of
// truth: choosing an item sets its value and fires its normal "change" event, so no page code changes.
function initSelects() {
  let pop = null, owner = null;
  const close = (focus) => { if (pop) { pop.remove(); pop = null; if (owner) { owner.setAttribute("aria-expanded", "false"); if (focus) owner.focus(); } owner = null; } };
  const label = sel => (sel.selectedOptions[0] || sel.options[0] || {}).textContent || "";
  const open = (btn, sel) => {
    close();
    const items = [];
    pop = h("div", { class: "ddpop", role: "listbox", "aria-label": sel.getAttribute("aria-label") || "" });
    for (const node of sel.children) {
      const opts = node.tagName === "OPTGROUP" ? (pop.append(h("div", { class: "grp" }, node.label)), [...node.children]) : [node];
      for (const o of opts) {
        if (o.tagName !== "OPTION" || o.hidden) continue;
        const it = h("div", { role: "option", "aria-selected": String(o.selected), "aria-disabled": o.disabled ? "true" : null }, o.textContent);
        it.addEventListener("mousedown", e => e.preventDefault());
        it.addEventListener("click", () => { if (!o.disabled) choose(o); });
        it.addEventListener("mousemove", () => mark(items.indexOf(it)));
        pop.append(it); items.push(it); it._o = o;
      }
    }
    let act = Math.max(0, items.findIndex(i => i._o.selected));
    const mark = i => { if (i < 0 || i >= items.length) return; items[act]?.classList.remove("act"); act = i; items[act].classList.add("act"); items[act].scrollIntoView({ block: "nearest" }); };
    const choose = o => { const changed = sel.value !== o.value; sel.value = o.value; btn.firstChild.textContent = label(sel); btn.title = label(sel); close(true); if (changed) sel.dispatchEvent(new Event("change", { bubbles: true })); };
    document.body.append(pop);
    const r = btn.getBoundingClientRect();
    const below = innerHeight - r.bottom - 8, above = r.top - 8;
    const maxH = Math.min(420, Math.max(160, below >= 220 || below >= above ? below : above));
    pop.style.maxHeight = maxH + "px";
    pop.style.minWidth = r.width + "px"; pop.style.maxWidth = Math.min(520, innerWidth - 16) + "px";
    const ph = Math.min(pop.scrollHeight + 2, maxH), pw = pop.offsetWidth;
    pop.style.left = Math.max(8, Math.min(r.left, innerWidth - pw - 8)) + "px";
    pop.style.top = (below >= ph || below >= above ? r.bottom + 4 : Math.max(8, r.top - ph - 4)) + "px";
    owner = btn; btn.setAttribute("aria-expanded", "true");
    if (items.length) mark(act);
    let typed = "", timer = 0;
    pop._key = e => {
      if (e.key === "ArrowDown") { e.preventDefault(); mark(Math.min(items.length - 1, act + 1)); }
      else if (e.key === "ArrowUp") { e.preventDefault(); mark(Math.max(0, act - 1)); }
      else if (e.key === "Home") { e.preventDefault(); mark(0); }
      else if (e.key === "End") { e.preventDefault(); mark(items.length - 1); }
      else if (e.key === "PageDown") { e.preventDefault(); mark(Math.min(items.length - 1, act + 8)); }
      else if (e.key === "PageUp") { e.preventDefault(); mark(Math.max(0, act - 8)); }
      else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); if (items[act] && !items[act]._o.disabled) choose(items[act]._o); }
      else if (e.key === "Escape" || e.key === "Tab") { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); } close(true); }
      else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey) {
        typed += e.key.toLowerCase(); clearTimeout(timer); timer = setTimeout(() => typed = "", 700);
        const i = items.findIndex(it => it.textContent.toLowerCase().startsWith(typed)); if (i >= 0) mark(i);
      }
    };
  };
  const enhance = sel => {
    if (sel.dataset.dd || sel.multiple || sel.size > 1) return;
    sel.dataset.dd = "1";
    const btn = h("button", { type: "button", class: (sel.className || "field") + " dd", "aria-haspopup": "listbox", "aria-expanded": "false",
      "aria-label": sel.getAttribute("aria-label") || null, title: label(sel), disabled: sel.disabled || null },
      h("span", { class: "dl" }, label(sel)), h("svg", null));
    btn.lastChild.outerHTML = '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 4.5 6 8l3.5-3.5"/></svg>';
    if (sel.style.cssText) btn.style.cssText = sel.style.cssText;
    btn.addEventListener("click", e => { e.stopPropagation(); if (owner === btn) close(true); else open(btn, sel); });
    btn.addEventListener("keydown", e => {
      if (pop && owner === btn) { pop._key(e); return; }
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); open(btn, sel); }
    });
    sel.addEventListener("change", () => { btn.firstChild.textContent = label(sel); btn.title = label(sel); });
    sel.classList.add("dd-native"); sel.tabIndex = -1; sel.setAttribute("aria-hidden", "true");
    sel.after(btn);
  };
  const scan = root => root.querySelectorAll && root.querySelectorAll("select").forEach(enhance);
  scan(document);
  new MutationObserver(ms => { for (const m of ms) for (const n of m.addedNodes) if (n.nodeType === 1) { if (n.tagName === "SELECT") enhance(n); else scan(n); } })
    .observe(document.body, { childList: true, subtree: true });
  document.addEventListener("mousedown", e => { if (pop && !pop.contains(e.target) && e.target !== owner && !owner?.contains(e.target)) close(); }, true);
  document.addEventListener("scroll", e => { if (pop && !pop.contains(e.target)) close(); }, true);
  window.addEventListener("resize", () => close()); window.addEventListener("blur", () => close()); window.addEventListener("hashchange", () => close());
}
function initCopy() {
  // 1. Dragging across text selects it; that must not also "click" the row, bubble or card under it.
  document.addEventListener("click", e => {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.toString().trim()) return;
    const t = e.target instanceof Element ? e.target : null;
    if (!t || t.closest("button, a.btn, .btn, .iconbtn, .provbtn, input, select, textarea, .ctx")) return;
    if (t.closest("tr.clickable, [role='button'], .tile, .conv, a")) { e.stopPropagation(); e.preventDefault(); }
  }, true);
  // 2. Right-click: copy the selection, the value under the pointer, or the whole row / record.
  let menu = null;
  const close = () => { if (menu) { menu.remove(); menu = null; } };
  document.addEventListener("contextmenu", e => {
    const t = e.target instanceof Element ? e.target : null;
    if (!t || t.closest("input, textarea, [contenteditable]")) return;       // keep the normal menu in text fields
    e.preventDefault(); close();
    const sel = (window.getSelection() || "").toString();
    const cell = t.closest("td, dd, .txt, .sub, .de, .ti, .ref, .prov, .hex, .name, h1, h2, h3, li, p, .chip");
    const row = t.closest("tr");
    const kv = t.closest("dl.kv");
    const link = t.closest("a[href]");
    const items = [];
    const short = s => s.replace(/\s+/g, " ").slice(0, 40);
    if (sel.trim()) items.push(["Copy selection", sel, short(sel)]);
    const cv = plainText(cell);
    if (cv && cv !== sel.trim()) items.push(["Copy this value", cv, short(cv)]);
    if (cell && cell.tagName === "DD" && cell.previousElementSibling && cell.previousElementSibling.tagName === "DT")
      items.push(["Copy label and value", plainText(cell.previousElementSibling) + ": " + cv, ""]);
    if (row && row.cells && row.cells.length > 1) {
      items.push(["Copy this row", [...row.cells].map(plainText).join("\t"), row.cells.length + " cells, tab-separated"]);
      const table = row.closest("table");
      if (table && table.tHead) items.push(["Copy row with column names", [...table.tHead.rows[0].cells].map(plainText).join("\t") + "\n" + [...row.cells].map(plainText).join("\t"), ""]);
    }
    if (kv) items.push(["Copy this whole record", [...kv.querySelectorAll(":scope > dt")].map(dt => plainText(dt) + ": " + plainText(dt.nextElementSibling)).join("\n"), kv.querySelectorAll(":scope > dt").length + " fields"]);
    if (link && link.getAttribute("href").startsWith("#/")) items.push(["Copy a link to this item", link.getAttribute("href"), ""]);
    const prov = (cell && cell.querySelector(".provbtn")) || (row && row.querySelector(".provbtn")) || (t.closest(".bubble, .sysline, .cal-ev") || document.createElement("i")).querySelector(".provbtn");
    if (!items.length && !prov) return;
    menu = h("div", { class: "ctx", role: "menu" }, prov ? [h("button", { role: "menuitem", onclick: () => { close(); prov.click(); } }, "Trace where this comes from"), h("hr")] : null,
      items.map(([label, value, hint]) =>
      h("button", { role: "menuitem", onclick: () => { close(); copyText(value); } }, label, hint ? h("small", null, hint) : null)),
      h("hr"), h("button", { role: "menuitem", onclick: () => { close(); const r = document.createRange(); r.selectNodeContents($("#main") || document.body); const s = window.getSelection(); s.removeAllRanges(); s.addRange(r); } }, "Select everything on this page"));
    document.body.append(menu);
    const w = menu.offsetWidth, hh = menu.offsetHeight;
    menu.style.left = Math.max(4, Math.min(e.clientX, innerWidth - w - 6)) + "px";
    menu.style.top = Math.max(4, Math.min(e.clientY, innerHeight - hh - 6)) + "px";
    menu.querySelector("button").focus();
  });
  document.addEventListener("mousedown", e => { if (menu && !menu.contains(e.target)) close(); }, true);
  document.addEventListener("keydown", e => { if (e.key === "Escape") close(); }, true);
  window.addEventListener("blur", close); window.addEventListener("hashchange", close);
  document.addEventListener("scroll", close, true);
}
// ---- video.  The desktop app's page engine cannot decode H.264 (every Snapchat video), so there a video
// is shown as its first frame and played in the app's own player window.  A browser plays it in place.
const NATIVE_VIDEO = (() => { try { return !document.createElement("video").canPlayType('video/mp4; codecs="avc1.42E01E"'); } catch (_) { return false; } })();
function playVideo(url, title) {
  return fetch("/__native/play?u=" + encodeURIComponent(url) + "&title=" + encodeURIComponent(title || ""))
    .then(r => { if (!r.ok) toast("This video could not be opened."); }, () => toast("This video could not be opened."));
}
function videoPoster(url) {
  if (!NATIVE_VIDEO) return h("video", { src: url, preload: "metadata", muted: true });
  const img = h("img", { src: "/__native/poster?u=" + encodeURIComponent(url), alt: "First frame of the video", loading: "lazy" });
  const box = h("span", { class: "vposter" }, img, h("span", { class: "vplay", "aria-hidden": "true" }, icon("play")));
  img.addEventListener("error", () => { img.remove(); box.classList.add("noframe"); box.prepend(icon("video")); });
  return box;
}
// A video that can be played where it stands: a thumbnail that opens the player, or an in-place player in a browser.
function videoThumb(url, title) {
  if (!NATIVE_VIDEO) return h("video", { src: url, preload: "metadata", controls: true });
  const b = h("button", { class: "vbtn", type: "button", title: "Play this video", "aria-label": "Play this video", onclick: e => { e.stopPropagation(); playVideo(url, title); } }, videoPoster(url));
  return b;
}
// The box of a picture in a chat has its final shape before the picture arrives, so nothing moves when it does.  A snap is
// 9:16, whatever size its message gives (see sizeNote); gallery media have the size stored with them.
function mediaShape(m, md) {
  const r = m.kind !== "snap" && md.width > 0 && md.height > 0 ? Math.min(3, Math.max(0.4, md.width / md.height)) : 9 / 16;
  return `aspect-ratio:${r.toFixed(4)}` + (r > 1.1 ? ";--tile:1.5" : "");
}
// An iPhone writes the size of its screen in points into the message of a snap, not the size of the picture.
const IPHONE_POINTS = new Set(["320x568", "375x667", "414x736", "375x812", "414x896", "390x844", "428x926", "393x852", "430x932", "402x874", "440x956", "420x912"]);
function sizeNote(m, md) {
  return m.kind === "snap" && (IPHONE_POINTS.has(`${md.width}x${md.height}`) || IPHONE_POINTS.has(`${md.height}x${md.width}`))
    ? h("div", { class: "faint", style: "font-size:11.5px" }, "The size of an iPhone screen in points, so this snap was most likely taken on an iPhone. It is not the size of the picture. ", basis("INFER")) : null;
}
function videoBox(url, title) {
  if (!NATIVE_VIDEO) return h("video", { src: url, controls: true });
  return h("div", { class: "vbox" }, videoThumb(url, title), h("button", { class: "btn primary", onclick: () => playVideo(url, title) }, icon("play"), "Play video"),
    h("p", { class: "faint", style: "font-size:12px;margin:0;color:#b8bcc6" }, "Opens in the video player window: Space to play or pause, comma and period to step one frame."));
}
function basis(b) { return b ? h("span", { class: "basis " + b, title: BASIS_HELP[b] || "" }, b) : null; }
const BASIS_HELP = {
  SCHEMA: "The meaning is the app's own column name; nothing beyond the name is claimed.",
  APK: "Read from the decompiled Snapchat app (unobfuscated class).",
  DATA: "Established by comparison with an independent record of the same fact in Snapchat's own data, or by unambiguous content.",
  PRIOR: "Published by earlier research; not established independently.",
  INFER: "Best interpretation; treat with caution.",
};

// What a page asks for while it is being opened is dropped when the examiner has already gone on to another page, so the
// page they want never waits behind the ones they left.
let OPENING = null;
async function api(path, params = {}, signal = OPENING?.signal) {
  const u = new URL(path, location.origin);
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.searchParams.set(k, v);
  const r = await fetch(u, signal ? { signal } : undefined);
  const j = parseExact(await r.text());
  if (!r.ok || j.error) throw new Error(j.error || r.statusText);
  return j;
}
// A number in JavaScript is exact up to 2^53; IDs and counters in the evidence can be longer.  Those are kept as text,
// digit for digit.  (The slower reading is used only when the answer holds such a number.)
function parseExact(text) {
  if (!/[:[,] ?-?\d{16,}[,\]}]/.test(text)) return JSON.parse(text);
  return JSON.parse(text, (k, v, at) => typeof v === "number" && !Number.isSafeInteger(v) && at && /^-?\d+$/.test(at.source) ? at.source : v);
}
let TOKEN = null;
async function post(path, body) {
  if (!TOKEN) TOKEN = (await api("/api/session")).token;
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-SI-Token": TOKEN }, body: JSON.stringify(body) });
  const j = await r.json(); if (!r.ok || j.error) throw new Error(j.error || r.statusText);
  LEFT.clear();                                        // the case may have changed
  return j;
}
const TAG_LABELS = ["Evidence", "Of interest", "Exculpatory", "Needs review"];
function tagEditor(targetType, targetId, current, onSaved) {
  const label = h("select", { class: "field", "aria-label": "Tag label" }, TAG_LABELS.map(l => h("option", { selected: current && current.label === l }, l)));
  const note = h("textarea", { class: "field", rows: 2, placeholder: "Examiner note (optional)", "aria-label": "Examiner note", style: "width:100%;height:auto;padding:6px 10px;resize:vertical" }, current ? current.note : "");
  const status = h("span", { class: "faint", style: "font-size:12px" }, current ? "Tagged " + current.updated_utc.replace("T", " ").replace("Z", " UTC") : "Not tagged");
  const save = h("button", { class: "btn primary", onclick: async () => { try { await post("/api/tag", { target_type: targetType, target_id: targetId, label: label.value, note: note.value }); toast("Tag saved"); status.textContent = "Tagged just now"; onSaved && onSaved(); } catch (e) { status.textContent = "The tag was not saved: " + e.message; status.className = "err"; } } }, icon("bookmark"), current ? "Update tag" : "Tag");
  const del = current ? h("button", { class: "btn", onclick: async () => { try { await post("/api/tag", { target_type: targetType, target_id: targetId, delete: true }); toast("Tag removed"); status.textContent = "Not tagged"; del.remove(); } catch (e) { status.textContent = "The tag was not removed: " + e.message; status.className = "err"; } } }, "Remove") : null;
  return h("div", { style: "display:grid;gap:8px" }, h("div", { style: "display:flex;gap:8px;align-items:center;flex-wrap:wrap" }, label, save, del, status), note);
}
function fileUrl(rel) { return "/file?rel=" + encodeURIComponent(rel); }
function thumbUrl(rel) { return "/thumb?rel=" + encodeURIComponent(rel); }

// ------------------------------------------------------------------ shell
const NAV = [
  ["Case", [["overview", "Dashboard", "overview"], ["account", "Account & settings", "people"], ["tagged", "Tagged items", "bookmark"], ["evidence", "Evidence & integrity", "shield"]]],
  ["Communications", [["chats", "Chats", "chat"], ["groups", "Groups", "group"], ["people", "People", "people"], ["calls", "Calls", "phone"], ["calendar", "Calendar", "calendar"], ["timeline", "Timeline", "timeline"]]],
  ["Content", [["media", "Media", "media"], ["links", "Links", "link"], ["memories", "Memories", "memories"], ["vault", "My Eyes Only", "lock"], ["stories", "Stories", "eye"], ["ai", "Bitmoji & AI", "spark"], ["map", "Places", "map"]]],
  ["Forensics", [["traces", "Deleted & traces", "ghost"], ["list/saved", "Message lists", "bookmark"], ["recovery", "Media recovery", "download"],
    ["recovered", "Recovered records", "recover"], ["artifacts", "All artifacts", "stack"]]],
];
let OV = null;
// The section list folds to an icon rail (button at its top, or Ctrl+B); the choice is remembered.
function setNavCollapsed(on) {
  document.body.classList.toggle("nav-collapsed", on);
  localStorage.setItem("si.nav", on ? "collapsed" : "open");
  const t = document.getElementById("navtoggle");
  if (t) { t.title = on ? "Expand the section list (Ctrl+B)" : "Collapse the section list (Ctrl+B)"; t.setAttribute("aria-label", t.title); t.setAttribute("aria-expanded", String(!on)); }
}
function buildShell() {
  $("#brandmark").append(h("img", { src: "/icon.svg", alt: "", width: 26, height: 26 }));
  $("#searchicon").append(icon("search"));
  const nav = $("#nav");
  nav.append(h("button", { class: "navtoggle", type: "button", id: "navtoggle", onclick: () => setNavCollapsed(!document.body.classList.contains("nav-collapsed")) },
    icon("left"), h("span", null, "Collapse")));
  setNavCollapsed(localStorage.getItem("si.nav") === "collapsed");
  for (const [grp, items] of NAV) {
    nav.append(h("h6", null, grp));
    for (const [id, label, ic] of items) nav.append(h("a", { href: "#/" + id, "data-id": id, title: label }, icon(ic), h("span", null, label), h("span", { class: "n", id: "n-" + id.replace("/", "-") })));
  }
  const tz = $("#tzseg");
  for (const [v, l, t] of [["utc", "UTC", "Show every time in UTC"], ["device", "Device", "Show times in the time zone the phone itself recorded"], ["local", "This PC", "Show times in this computer's time zone"]]) {
    tz.append(h("button", { "data-tz": v, title: t, "aria-pressed": String(TZ === v), onclick: e => { TZ = v; LEFT.clear(); localStorage.setItem("si.tz", v); [...tz.children].forEach(b => b.setAttribute("aria-pressed", String(b === e.currentTarget))); route(); } }, l));
  }
  const th = $("#theme");
  const setTheme = t => { document.documentElement.dataset.theme = t; localStorage.setItem("si.theme", t); th.replaceChildren(icon(t === "dark" ? "sun" : "moon")); };
  setTheme(localStorage.getItem("si.theme") || "light");
  th.onclick = () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
  const q = $("#q");
  q.addEventListener("keydown", e => { if (e.key === "Enter" && q.value.trim()) location.hash = "#/search/" + encodeURIComponent(q.value.trim()); });
  document.addEventListener("keydown", e => {
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "b") { e.preventDefault(); setNavCollapsed(!document.body.classList.contains("nav-collapsed")); return; }
    if (e.key === "/" && document.activeElement !== q && !/input|textarea|select/i.test(document.activeElement.tagName)) { e.preventDefault(); q.focus(); q.select(); }
    if (e.key === "Escape") { const all = document.querySelectorAll(".sheet"); const s = $(".sheet.over") || all[all.length - 1]; if (s) s.querySelector(".dh .iconbtn").click(); else { const d = $(".drawer .dh .iconbtn[aria-label='Close']"); if (d) { d.click(); $('.msgs [tabindex="0"]')?.focus(); } } }
  });
  $("#help").append(icon("info")); $("#help").onclick = helpSheet;
  document.addEventListener("keydown", e => { if (e.key === "F1") { e.preventDefault(); helpSheet(); } });
  initCopy(); initSelects();
  window.addEventListener("hashchange", route);
}
function setNav(id) { document.querySelectorAll("#nav a").forEach(a => a.toggleAttribute("aria-current", a.dataset.id === id) || a.removeAttribute("aria-current")); document.querySelectorAll("#nav a").forEach(a => { if (a.dataset.id === id) a.setAttribute("aria-current", "page"); }); }
function page(...kids) { return h("div", { class: "page" }, ...kids); }
function head(title, desc, ...actions) {
  return h("div", { class: "page-head" }, h("div", null, h("h1", null, title), desc ? h("p", null, desc) : null), actions.length ? h("div", { class: "actions" }, ...actions) : null);
}
function loading() { return page(h("div", { class: "skel", style: "width:40%;height:22px" }), h("div", { class: "skel" }), h("div", { class: "skel", style: "width:80%" }), h("div", { class: "skel", style: "width:60%" })); }
function errorBox(e) { return page(h("div", { class: "err", role: "alert" }, "This view could not be loaded: " + e.message + ". The case and the evidence are unaffected."), h("div", { style: "margin-top:12px" }, h("button", { class: "btn", onclick: () => { LAST_HASH = null; route(); } }, icon("retry"), "Try again"))); }

let ROUTE_SEQ = 0, LAST_HASH = null, ENTRY = null;
const SMOOTH = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
function scrollState(main) { const o = {}; for (const sel of [".page", ".items", ".split > .main", ".split > .list"]) { const el = main.querySelector(sel); if (el) o[sel] = el.scrollTop; } return o; }
// Back and Forward show a page as it was left: the same rows, the same place, at once.  A page is made anew when its filters
// were changed somewhere else, and anything that may change the case or how it is shown (a tag, a download, another time
// zone) empties this store.
const LEFT = new Map();                                // history entry -> the page that was left there
function historyEntry() {
  if (!history.state?.si) history.replaceState({ si: Date.now().toString(36) + Math.random().toString(36).slice(2, 8) }, "");
  return history.state.si;
}
const filtersNow = () => JSON.stringify([MEDIA, MEM, PLC, [...PLC.open], LNK, TL, PEOPLE, CALLS, LIST, STORY, ART_Q]);
function keepPage(el) {
  if (!ENTRY || !el || el._shown || el._passing || LEFT.has(ENTRY)) return;       // conversations keep their own place
  const held = document.activeElement;
  LEFT.set(ENTRY, { el, hash: LAST_HASH, filters: el._filters, focus: el.contains(held) ? held : null,
    places: [el, ...el.querySelectorAll(".tablewrap, .items, .main, .list")].filter(x => x.scrollTop || x.scrollLeft).map(x => [x, x.scrollTop, x.scrollLeft]) });
  while (LEFT.size > 8) LEFT.delete(LEFT.keys().next().value);
}
async function route() {
  const my = ++ROUTE_SEQ;   // a slower, older view must never replace a newer one
  const parts = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  const id = parts[0] || "overview";
  setNav(id === "search" ? "" : id === "person" ? "people" : id === "list" ? "list/saved" : id);
  document.querySelectorAll(".sheet").forEach(x => x.remove());
  const main = $("#main");
  const sameHash = LAST_HASH === location.hash, sameView = main.dataset.view === id;
  const keep = sameView ? scrollState(main) : null;
  const entry = historyEntry(), old = main.firstElementChild;
  let known = null;
  if (entry !== ENTRY) {
    keepPage(old);
    known = LEFT.get(entry);
    if (known) { LEFT.delete(entry); if (known.hash !== location.hash || known.filters !== filtersNow()) known = null; }
  } else LEFT.delete(entry);
  if (!sameView) old?._leaving?.();
  main.setAttribute("aria-busy", "true");
  main.querySelector(".busybar")?.remove();
  main.append(h("div", { class: "busybar", role: "progressbar", "aria-label": "Loading" }));
  const passing = () => { const el = loading(); el._passing = true; main.replaceChildren(el); };
  let skel = null;
  if (!main.dataset.view) passing();
  else if (!sameView && !known) skel = setTimeout(() => { if (my === ROUTE_SEQ) passing(); }, 350);
  const view = VIEWS[id] || VIEWS.overview;
  OPENING?.abort(); OPENING = new AbortController();
  let el;
  if (known) el = known.el;
  else {
    try { el = await view(parts.slice(1)); }
    catch (e) { if (my === ROUTE_SEQ) { console.error(e); el = errorBox(e); el._passing = true; } }
  }
  clearTimeout(skel);
  if (my !== ROUTE_SEQ) return;
  OPENING = null;
  if (!known) { if (!el._shown) holdBack(el); el._filters = filtersNow(); }
  if (el.parentNode === main) for (const x of [...main.children]) { if (x !== el) x.remove(); }     // the page stayed; only its content changed
  else main.replaceChildren(el);
  main.dataset.view = id;
  main.removeAttribute("aria-busy");
  if (known) { for (const [x, top, left] of known.places) { x.scrollTop = top; x.scrollLeft = left; } known.focus?.focus({ preventScroll: true }); }
  else if (keep) for (const [sel, top] of Object.entries(keep)) { if (sameHash || sel === ".items" || sel === ".split > .list") { const x = main.querySelector(sel); if (x) x.scrollTop = top; } }
  if (el._shown) el._shown();                          // the view sets its own place, before the first paint
  if (!sameHash && !main.contains(document.activeElement)) main.focus({ preventScroll: true });
  LAST_HASH = location.hash; ENTRY = entry;
}

// ------------------------------------------------------------------ overview
async function vOverview() {
  const o = OV = await api("/api/overview");
  const m = o.messages, c = o.counts;
  const owner = o.owner || {};
  const acct = Object.fromEntries((o.account || []).map(r => [r.key, r.value]));
  const asrc = Object.fromEntries((o.account || []).map(r => [r.key, r.source]));
  const idBlock = h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, "Account owner")),
    h("div", { class: "pb idcard" }, h("a", { href: "#/person/" + (owner.id || ""), title: "Open the owner's profile" }, avatar(owner.name, owner.id, true, owner.avatar)),
      h("dl", { class: "kv" },
        h("dt", null, "Display name"), h("dd", null, acct.display_name || owner.name || "—"),
        h("dt", null, "Username"), h("dd", null, acct.username || owner.username || "—"),
        h("dt", null, "User ID"), h("dd", { class: "mono" }, o.meta.owner_user_id || "—"),
        acct.phone ? [h("dt", null, "Phone"), h("dd", null, acct.phone)] : null,
        acct.email ? [h("dt", null, "Email"), h("dd", null, acct.email, " ", provBtn(asrc.email))] : null,
        acct.date_of_birth ? [h("dt", null, "Date of birth"), h("dd", null, acct.date_of_birth, " ", provBtn(asrc.date_of_birth))]
          : (acct.birthday ? [h("dt", null, "Birthday"), h("dd", null, acct.birthday, h("span", { class: "faint" }, " (day and month only)"))] : null),
        acct.country_code ? [h("dt", null, "Country"), h("dd", null, acct.country_code, " ", provBtn(asrc.country_code))] : null,
        acct.account_created ? [h("dt", null, "Account created"), h("dd", null, acct.account_created)] : null)));
  const seal = h("div", { class: "panel" }, h("div", { class: "ph" }, icon("shield"), h("h3", null, "Evidence seal"), h("span", { class: "spacer", style: "flex:1" }), h("a", { href: "#/evidence" }, "Integrity details")),
    h("div", { class: "pb" }, h("dl", { class: "kv" },
      o.archive ? [h("dt", null, "Source archive"), h("dd", { class: "mono" }, o.archive.archive || ""),
        h("dt", null, "Archive SHA-256"), h("dd", { class: "mono" }, o.archive.sha256 || ""),
        h("dt", null, "Taken from the archive"), h("dd", null, h("span", { class: "mono" }, o.archive.app_folder_in_archive || ""), ` · ${fmtN(+o.archive.files_extracted)} files, extracted into the case folder`)] : null,
      h("dt", null, o.archive ? "Working folder" : "Source folder"), h("dd", { class: "mono" }, o.meta.evidence_root || ""),
      h("dt", null, "Files hashed"), h("dd", null, fmtN(+o.meta.evidence_file_count), " files · ", fmtBytes(+o.meta.evidence_total_bytes)),
      h("dt", null, "Folder seal (SHA-256)"), h("dd", { class: "mono" }, o.meta.evidence_seal_sha256 || ""),
      h("dt", null, "Ingested"), h("dd", null, (o.meta.ingest_finished || "").replace("T", " ").slice(0, 19) + " UTC"),
      h("dt", null, "Tool"), h("dd", null, "SnapInsight " + (o.meta.tool_version || "")))));
  const L = (label, val, href, small) => h("div", null, h("a", { href: href || "#" }, h("dt", null, label), h("dd", null, val, small ? h("small", null, small) : null)));
  const ledger = h("dl", { class: "ledger" },
    L("Messages (live)", fmtN(m.live), "#/chats"),
    L("Recovered messages", fmtN(m.deleted), "#/recovered", "no longer in live DB"),
    L("Snaps", fmtN(m.snaps), "#/chats"),
    L("Chat texts", fmtN(m.texts), "#/chats"),
    L("Saved in chat", fmtN(m.saved), "#/chats"),
    L("Conversations", fmtN(c.conversations), "#/chats"),
    L("People known", fmtN(c.users), "#/people"),
    L("Media files", fmtN(c.media_files), "#/media"),
    L("Places", fmtN(c.locations), "#/map"),
    L("Timeline events", fmtN(c.events + (m.live || 0)), "#/timeline"),
    L("Artifacts", fmtN(o.artifacts.length), "#/artifacts", "tables"),
    L("First message", fmtDate(m.first_ts), "#/timeline"),
    L("Last message", fmtDate(m.last_ts), "#/timeline"));
  // heatmap
  const heat = heatmap(o.days);
  const top = h("div", { class: "tablewrap" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, h("th", null, "Conversation"), h("th", null, "Type"), h("th", { class: "num" }, "Messages"), h("th", { class: "num" }, "Recovered"), h("th", null, "Last activity"))),
    h("tbody", null, o.top_conversations.map(t => h("tr", { class: "clickable", onclick: () => location.hash = "#/chats/" + t.conv_id },
      h("td", null, t.display), h("td", null, t.kind), h("td", { class: "num" }, fmtN(t.message_count)),
      h("td", { class: "num" }, t.recovered_count ? h("span", { class: "chip tape" }, fmtN(t.recovered_count)) : "0"), h("td", { class: "nowrap" }, fmtTs(t.last_msg_ts, false)))))));
  const stages = h("div", { class: "tablewrap" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, h("th", null, "Parser stage"), h("th", null, "Result"), h("th", { class: "num" }, "Seconds"))),
    h("tbody", null, Object.entries(o.stages).map(([k, v]) => h("tr", null, h("td", null, k),
      h("td", null, v.ok ? h("span", { class: "chip ok" }, icon("check"), "Completed") : h("span", { class: "chip tape", title: v.error || "" }, icon("alert"), "Failed: " + (v.error || "").slice(0, 60))),
      h("td", { class: "num" }, v.seconds))))));
  updateNavCounts(o);
  return page(head("Case overview", "What this extraction contains, who it belongs to, and how much was recovered from deleted space."),
    h("div", { class: "cols" }, idBlock, seal),
    h("h2", null, "At a glance"), ledger,
    h("h2", null, "Message activity by day"), h("div", { class: "panel" }, h("div", { class: "pb" }, heat)),
    h("div", { class: "cols", style: "margin-top:8px" }, h("div", null, h("h2", null, "Most active conversations"), top), h("div", null, h("h2", null, "Parser stages"), stages)));
}
function updateNavCounts(o) {
  const set = (id, v, tape) => { const el = $("#n-" + id); if (el) { el.textContent = v ? fmtN(v) : ""; el.classList.toggle("tape", !!tape); } };
  set("chats", o.counts.conversations); set("people", o.counts.users); set("media", o.counts.media_files);
  // the count beside "Recovered records" is what was recovered about the person; app state and downloaded content are on the page
  set("recovered", (o.messages.deleted || 0) + (o.counts.recovered_account ?? o.counts.recovered ?? 0), true); set("artifacts", o.artifacts.length); set("map", o.counts.locations);
  const x = o.extra || {};
  set("calls", x.calls, !!x.calls); set("groups", x.groups); set("stories", x.stories); set("memories", x.memories);
  set("list-saved", o.messages.saved);
  set("recovery", x.media_on_device);
}
function heatmap(days) {
  if (!days || !days.length) return h("p", { class: "muted" }, "No dated messages.");
  const map = new Map(days.map(d => [d.d, d]));
  const first = new Date(days[0].d + "T00:00:00Z"), last = new Date(days[days.length - 1].d + "T00:00:00Z");
  const start = new Date(first); start.setUTCDate(start.getUTCDate() - start.getUTCDay());
  const max = Math.max(...days.map(d => d.n));
  const wrap = h("div", { class: "heat", role: "img", "aria-label": `Message activity from ${days[0].d} to ${days[days.length - 1].d}` });
  const iso = t => new Date(t).toISOString().slice(0, 10), DAY = 864e5, HALF_YEAR = 26 * 7 * DAY;
  let wk = null, next = 0;                                   // days[next]: the first day with messages that is not drawn yet
  for (let d = new Date(start); d <= last; d.setUTCDate(d.getUTCDate() + 1)) {
    if (d.getUTCDay() === 0) {
      // half a year or more without a message (a pause, or one wrong date) is one narrow column instead of empty weeks
      const to = Date.parse(days[next].d);
      if (next && to - d >= HALF_YEAR) {
        wrap.append(h("div", { class: "gap", title: `No messages from ${iso(Date.parse(days[next - 1].d) + DAY)} to ${iso(to - DAY)}` }, "⋯"));
        d.setTime(to - new Date(to).getUTCDay() * DAY);
      }
      wk = h("div", { class: "wk" }); wrap.append(wk);
    }
    const key = iso(d); const v = map.get(key);
    if (v) next++;
    const lvl = v ? Math.min(4, 1 + Math.floor(3.999 * Math.sqrt(v.n / max))) : 0;
    wk.append(h("div", { class: "d" + (v && v.rec ? " rec" : ""), "data-l": lvl, title: `${key}: ${v ? v.n : 0} message${v && v.n === 1 ? "" : "s"}${v && v.rec ? ` (${v.rec} recovered)` : ""}` }));
  }
  requestAnimationFrame(() => { wrap.scrollLeft = wrap.scrollWidth; });
  return h("div", null, wrap, h("div", { class: "heat-legend" }, h("span", null, days[0].d + " to " + days[days.length - 1].d),
    h("span", null, "Darker = more messages"), h("span", null, h("span", { class: "d rec", style: "display:inline-block;width:11px;height:11px;border-radius:2px;vertical-align:-1px;box-shadow:inset 0 0 0 1.5px var(--tape)" }), " day includes recovered messages")));
}

// ------------------------------------------------------------------ chats
let CHAT = { list: null, filter: "all", q: "", conv: null, msg: null, show: "all", kind: "", places: new Map() };      // places: where each conversation was left
let CHATS = null;      // the list on screen: its rows, its place and the keyboard stay in it while conversations are opened
function chatList() {
  const root = h("div", { class: "chats" }), rows = new Map(), data = CHAT.list, zone = tzName();
  let open = null;
  const items = h("div", { class: "items", role: "listbox", "aria-label": "Conversations" });
  const search = h("input", { class: "field", type: "search", placeholder: "Filter by name or username", value: CHAT.q, "aria-label": "Filter conversations", oninput: e => { CHAT.q = e.target.value; render(); } });
  const seg = h("div", { class: "seg", role: "group", "aria-label": "Conversation filter" });
  for (const [v, l] of [["all", "Active"], ["unopened", "Unopened"], ["recovered", "Recovered"], ["groups", "Groups"], ["empty", "Empty"]]) {
    seg.append(h("button", { "aria-pressed": String(CHAT.filter === v), onclick: e => { CHAT.filter = v; [...seg.children].forEach(b => b.setAttribute("aria-pressed", String(b === e.currentTarget))); render(); } }, l));
  }
  const row = c => {
    const last = c.last;
    const prev = last ? ((last.sender?.owner ? "You: " : "") + (last.text || last.summary || kindLabel(last.kind))) : "No messages on device";
    return h("div", { class: "conv" + (c._empty ? " empty" : ""), role: "option", tabindex: 0, "aria-selected": String(c.conv_id === open), title: c.display, "data-id": c.conv_id,
      onclick: () => { select(c.conv_id); location.hash = "#/chats/" + c.conv_id; } },
      avatar(c.display, c.conv_id, false, convPic(c)),
      h("div", { class: "cbody" },
        h("div", { class: "cl1" }, h("span", { class: "name" }, c.display), h("span", { class: "date" }, c.last_msg_ts ? fmtDate(c.last_msg_ts) : "")),
        h("div", { class: "cl2" }, h("span", { class: "prev", title: prev }, prev),
          h("span", { class: "badges" }, c.unopened ? h("span", { class: "chip unopened", title: `${fmtN(c.unopened)} snaps from them the owner has not opened` + (c.oldest_unopened ? ", the oldest from " + fmtDate(c.oldest_unopened) : "") }, icon("camera"), fmtN(c.unopened)) : null,
            c.pinned ? h("span", { class: "chip", title: "Pinned to the top of the chat list" }, icon("pin")) : null,
            c.recovered_count ? h("span", { class: "chip tape", title: "Recovered messages" }, "+" + fmtN(c.recovered_count)) : null,
            c.streak_count ? h("span", { class: "chip warn", title: "Current streak" }, icon("flame"), c.streak_count) : null))));
  };
  const rowOf = c => { let r = rows.get(c.conv_id); if (!r) rows.set(c.conv_id, r = row(c)); return r; };
  const render = () => {
    const q = CHAT.q.toLowerCase();
    const some = data.conversations.filter(c => {
      if (q && !c.display.toLowerCase().includes(q) && !c.participants.some(p => (p.username || "").toLowerCase().includes(q))) return false;
      const has = c.message_count || c.recovered_count;
      if (CHAT.filter === "all" && !has) return false;
      if (CHAT.filter === "recovered" && !c.recovered_count) return false;
      if (CHAT.filter === "unopened" && !c.unopened) return false;
      if (CHAT.filter === "groups" && c.kind !== "Group") return false;
      if (CHAT.filter === "empty" && has) return false;
      return true;
    });
    items.replaceChildren(...some.map(rowOf));
    if (!some.length) items.append(h("div", { class: "empty-state", style: "margin:14px" }, h("h3", null, "No conversation matches"), "Clear the filter or choose another view above."));
  };
  const select = id => { rows.get(open)?.setAttribute("aria-selected", "false"); open = id; rows.get(id)?.setAttribute("aria-selected", "true"); };
  const el = h("aside", { class: "convlist" }, h("div", { class: "head" }, search, seg), items);
  root.append(el);
  let top = 0;
  root._leaving = () => { if (root.isConnected) { top = items.scrollTop; view.remember(); } };
  const view = { root, render, select, thread: null, fresh: true, usable: () => data === CHAT.list && zone === tzName(),
    remember: () => { const t = view.thread, at = t && t.win.place(); if (at) CHAT.places.set(t.conv, { ...at, filters: t.filters, n: t.n }); },
    settle: () => { if (items.scrollTop !== top && !items.scrollTop) items.scrollTop = top; if (view.fresh) { view.fresh = false; rows.get(open)?.scrollIntoView({ block: "nearest" }); } },
    put: (...kids) => { for (const x of [...root.children]) if (x !== el) x.remove(); root.append(...kids.filter(Boolean)); } };
  return view;
}

// ------------------------------------------------------------ a conversation, drawn a stretch at a time
// One of fifty thousand messages opens as fast as one of fifty: only the part around the reader is drawn, more is added
// before they reach its edge, and what they have left far behind is let go.  Searching, counting, stepping and exporting
// work on the messages themselves, never on what happens to be drawn.
function messageWindow(make) {
  const STEP = 60, KEEP = 240, AHEAD = 1600;           // messages added at a time; how many stay; how far ahead of the reader, in pixels
  let list = [], days = [], els = [], a = 0, b = 0;    // list[a..b) is drawn, and els[i - a] is the element of list[i]
  let whole = false;                                   // everything is being drawn, for a page saved as a file
  const box = h("div", { class: "msgs", tabindex: 0 });
  const edge = (label, go) => { const text = h("span", null); const el = h("div", { class: "automore edge" }, text, h("button", { type: "button", class: "btn sm", onclick: go }, label)); el._text = text; return el; };
  const older = edge("Go to the first message", () => first()), newer = edge("Go to the newest message", () => last());
  const day = k => days[k] ??= list[k].created_ts ? fmtDay(list[k].created_ts) : "Undated";
  const paint = () => {
    older.hidden = a === 0; newer.hidden = b >= list.length;
    older._text.textContent = `${fmtN(a)} older ${a === 1 ? "entry loads" : "entries load"} as you scroll up`;
    newer._text.textContent = `${fmtN(list.length - b)} newer ${list.length - b === 1 ? "entry loads" : "entries load"} as you scroll down`;
  };
  // The rows of list[i..j), each day named once; the first row names its day unless the row before it is on screen.
  const dayEl = k => h("div", { class: "day", "data-cont": k && day(k) === day(k - 1) ? "1" : null }, day(k));
  const build = (i, j, named) => {
    const f = document.createDocumentFragment(), made = [];
    for (let k = i; k < j; k++) {
      if (k === i ? named : day(k) !== day(k - 1)) f.append(dayEl(k));
      made.push(make(list[k])); f.append(made[made.length - 1]);
    }
    return [f, made];
  };
  const draw = (i, j) => { a = Math.max(0, i); b = Math.min(list.length, j); const [f, made] = build(a, b, true); els = made; box.replaceChildren(older, f, newer); paint(); };
  // How many of the drawn entries to let go when `more` are added.  None while text in the conversation is being selected.
  const spare = more => { const sel = getSelection(); return whole || (sel.type === "Range" && box.contains(sel.anchorNode)) ? 0 : Math.max(0, b - a + more - KEEP); };
  const cut = (after, before) => {
    const r = document.createRange(); r.setStartAfter(after); r.setEndBefore(before);
    const held = document.activeElement, lost = held !== box && box.contains(held) && r.intersectsNode(held);
    r.deleteContents(); if (lost) box.focus({ preventScroll: true });      // the keyboard stays in the conversation
  };
  const up = () => {                                   // older ones, without moving what is being read
    if (!a) return 0;
    const from = Math.max(0, a - STEP), n = spare(a - from);
    if (n) { cut(els[els.length - n - 1], newer); els.length -= n; b -= n; paint(); }      // far below the reader: moves nothing
    const below = box.scrollHeight - box.scrollTop, head = older.nextElementSibling;
    if (head && head.dataset.cont) head.remove();
    const [f, made] = build(from, a, true);
    older.after(f); els = made.concat(els); a = from; paint();
    box.scrollTop = box.scrollHeight - below;
    return made.length;
  };
  const down = () => {                                 // newer ones, likewise
    if (b >= list.length) return 0;
    const to = Math.min(list.length, b + STEP), n = spare(to - b);
    if (n) {                                           // above the reader: their place is measured from the end
      const below = box.scrollHeight - box.scrollTop;
      cut(older, els[n]); els.splice(0, n); a += n; els[0].before(dayEl(a)); paint();
      box.scrollTop = box.scrollHeight - below;
    }
    const [f, made] = build(b, to, day(b) !== day(b - 1));
    newer.before(f); els.push(...made); b = to; paint();
    return made.length;
  };
  const near = el => !el.hidden && (el === older ? box.scrollTop < AHEAD : box.scrollHeight - box.scrollTop - box.clientHeight < AHEAD);
  const fill = el => { if (box.isConnected && near(el) && (el === older ? up : down)()) requestAnimationFrame(() => fill(el)); };
  const io = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) fill(e.target); }), { root: box, rootMargin: AHEAD + "px 0px" });
  io.observe(older); io.observe(newer);
  const last = () => { if (b < list.length) draw(list.length - STEP, list.length); box.scrollTop = box.scrollHeight; };
  const first = () => { if (a) draw(0, STEP); box.scrollTop = 0; };
  const need = k => {                                  // make sure list[k] is drawn, and return its element
    if (k < a - STEP || k >= b + STEP) draw(k - (STEP >> 1), k + (STEP >> 1));
    else if (k < a) up();
    else if (k >= b) down();
    return els[k - a];
  };
  const index = id => id == null ? -1 : list.findIndex(m => m.id === id || (m._parts || []).some(p => p.id === id));
  box.addEventListener("keydown", e => { if (e.ctrlKey || e.altKey || e.metaKey || (e.key !== "Home" && e.key !== "End")) return; e.preventDefault(); e.key === "Home" ? first() : last(); });
  // Everything, up to a cap: on the screen for Ctrl+A, or apart from it for a file.
  const rows = async cap => {
    const n = Math.min(cap, list.length), i = Math.min(a, list.length - n), f = document.createDocumentFragment(), made = [];
    for (let k = i; k < i + n; k += 200) {
      const [part, m] = build(k, Math.min(i + n, k + 200), k === i || day(k) !== day(k - 1));
      f.append(part); made.push(...m); await new Promise(r => setTimeout(r));
    }
    return { f, made, i };
  };
  older.everything = async cap => { const { f, made } = await rows(cap); return { rows: f, all: made.length === list.length }; };
  older.loadAll = async cap => { const keep = place(), { f, made, i } = await rows(cap); whole = true; a = i; b = i + made.length; els = made; box.replaceChildren(older, f, newer); paint(); back(keep); return made.length; };
  older.isDone = () => a === 0 && b >= list.length;
  // Where the reader is: the entry at the top edge and how far it is from it; at the end also the last entry, which they
  // stay with as long as it is the last one.  back() returns there after a redraw.
  const newest = () => list.length ? list[list.length - 1].id : null;
  const place = () => {
    if (!els.length || !box.isConnected) return null;
    const end = box.scrollHeight - box.scrollTop - box.clientHeight < 4 ? newest() : null;
    const top = box.getBoundingClientRect().top; let lo = 0, hi = els.length - 1;
    while (lo < hi) { const m = (lo + hi) >> 1; if (els[m].getBoundingClientRect().bottom > top) hi = m; else lo = m + 1; }
    return { id: list[a + lo].id, off: els[lo].getBoundingClientRect().top - top, end };
  };
  const back = p => {
    const k = p && !(p.end && p.end === newest()) ? index(p.id) : -1;
    if (k < 0) { last(); return false; }
    const el = need(k); box.scrollTop += el.getBoundingClientRect().top - box.getBoundingClientRect().top - p.off;
    return true;
  };
  return { box, first, last, place, back, index, set: l => { list = l; days = []; els = []; a = b = 0; whole = false; draw(l.length - STEP, l.length); },
    list: () => list, show: k => { const el = need(k); el.scrollIntoView({ block: "center" }); return el; } };
}

async function vChats(args) {
  const convId = args[0] || null, my = ROUTE_SEQ;
  if (CHATS && CHATS.usable()) CHATS.select(convId);    // the list answers at once; the messages follow
  const [, data] = await Promise.all([CHAT.list ? null : api("/api/conversations").then(l => { CHAT.list = l; }), convId ? api("/api/messages", { conv: convId }) : null]);
  if (my !== ROUTE_SEQ) return null;                    // another page was asked for in the meantime
  const view = CHATS && CHATS.usable() ? CHATS : (CHATS = chatList());
  view.select(convId);
  if (view.fresh) view.render();
  if (view.root.isConnected) view.remember();
  const root = view.root;
  root.classList.toggle("no-conv", !convId);
  if (!convId) {
    view.thread = null; root.classList.remove("with-drawer", "list-hidden");
    view.put(h("section", { class: "thread" }, h("div", { class: "page" }, h("div", { class: "empty-state" },
      h("h3", null, "Choose a conversation"),
      h("p", null, "Messages appear as the account owner saw them. Bubbles with a dashed, hatched outline were recovered from deleted database space (WAL frames, freelist pages or free blocks) and no longer exist in the live database."),
      h("p", null, "Select any bubble to open its forensic record: identifiers, timestamps, who saw or saved it, media keys, and the exact byte location it was read from.")))));
    root._shown = view.settle;
    return root;
  }
  const all = data.messages;
  const recN = all.filter(m => m.recovery_status !== "live").length;
  const conv = data.conversation;
  const owner = data.owner;
  const isGroup = conv.kind === "Group" || (conv.participants || []).length > 2;
  const thread = h("section", { class: "thread", "aria-label": "Messages" });
  const parts = (conv.participants || []).filter(p => !p.owner).map(p => p.username ? `${p.name} (@${p.username})` : p.name).join(", ");
  const peer = convPeer(conv);
  const listOn = localStorage.getItem("si.chatlist") !== "hidden";
  root.classList.toggle("list-hidden", !listOn);
  const listBtn = h("button", { class: "iconbtn listtoggle", type: "button", title: listOn ? "Hide the conversation list" : "Show the conversation list",
    "aria-label": listOn ? "Hide the conversation list" : "Show the conversation list", "aria-expanded": String(listOn),
    onclick: e => { const hide = !root.classList.contains("list-hidden"); root.classList.toggle("list-hidden", hide); localStorage.setItem("si.chatlist", hide ? "hidden" : "shown");
      const b = e.currentTarget; b.title = hide ? "Show the conversation list" : "Hide the conversation list"; b.setAttribute("aria-label", b.title); b.setAttribute("aria-expanded", String(!hide)); } }, icon("left"));
  thread.append(h("div", { class: "th" }, listBtn, peer ? h("a", { href: "#/person/" + peer.id, title: "Open profile" }, avatar(conv.display, conv.conv_id, false, peer.avatar)) : avatar(conv.display, conv.conv_id),
    h("div", { style: "min-width:0" }, h("div", { class: "t" }, peer ? h("a", { class: "plain", href: "#/person/" + peer.id }, conv.display || "Conversation") : (conv.display || "Conversation")),
      h("div", { class: "s" }, [conv.kind, parts, `${fmtN(conv.message_count)} live`, conv.recovered_count ? `${fmtN(conv.recovered_count)} recovered` : null].filter(Boolean).join(" · "))),
    h("span", { style: "flex:1" }), h("span", { class: "mono faint convid", title: "Conversation ID " + conv.conv_id }, conv.conv_id), copyBtn(conv.conv_id, "Copy conversation ID")));
  if (CHAT.fconv !== convId) Object.assign(CHAT, { fconv: convId, find: "", sender: "", saved: false, media: false, reacted: false, unopened: false, from: "", to: "" });
  const kinds = [...new Set(all.map(m => m.kind))];
  const senders = [...new Map(all.filter(m => m.sender_id).map(m => [m.sender_id, m.sender])).entries()];
  const win = messageWindow(m => messageEl(m, isGroup, owner)), box = win.box;
  const count = h("span", { class: "fcount" });
  let shown = all, recs = [];
  let from = null, to = null;                           // the chosen days, as moments in the zone shown
  const pass = m => (!CHAT.kind || m.kind === CHAT.kind) && (CHAT.show === "all" || (CHAT.show === "live") === (m.recovery_status === "live"))
    && (!CHAT.sender || m.sender_id === CHAT.sender) && (!CHAT.saved || m.is_saved) && (!CHAT.media || (m.media || []).length > 0)
    && (!CHAT.reacted || (m.reactions || []).length > 0) && (!CHAT.unopened || (["snap", "media"].includes(m.kind) && !m.opened && m.sender_id !== owner))
    && (from === null || m.created_ts >= from) && (to === null || m.created_ts <= to)
    && (!CHAT.find || ((m.text || "") + " " + (m.summary || "") + " " + ((m.details && m.details.captions) || []).join(" ")).toLowerCase().includes(CHAT.find.toLowerCase()));
  const filterKey = () => JSON.stringify([CHAT.kind, CHAT.show, CHAT.sender, CHAT.saved, CHAT.media, CHAT.reacted, CHAT.unopened, CHAT.from, CHAT.to, CHAT.find]);
  const active = () => !!(CHAT.kind || CHAT.show !== "all" || CHAT.sender || CHAT.saved || CHAT.media || CHAT.reacted || CHAT.unopened || CHAT.from || CHAT.to || CHAT.find);
  let recI = -1;
  const stepLabel = h("span", null, "");
  const step = dir => {                                 // every recovered entry, whether it is drawn yet or not
    if (!recs.length) return;
    recI = recI < 0 ? (dir > 0 ? 0 : recs.length - 1) : (recI + dir + recs.length) % recs.length;
    const el = win.show(recs[recI]); (el.matches(".sysline") ? el : el.querySelector(".bubble")).focus({ preventScroll: true });
    stepLabel.textContent = `${recI + 1} of ${recs.length} recovered`;
  };
  const clearSlot = h("span", null);
  const none = h("div", { class: "empty-state" });
  // Draws what passes the filters.  When a filter is taken away, the message that was being read stays where it is, now
  // with its context; when one is added, the newest match is shown.
  const draw = () => {
    const had = shown.length, chosen = win.index(CHAT.msg), el = chosen >= 0 && box.isConnected ? box.querySelector('[aria-selected="true"]') : null;
    const p = win.place();
    const at = el && el.getBoundingClientRect().bottom > box.getBoundingClientRect().top && el.getBoundingClientRect().top < box.getBoundingClientRect().bottom
      ? { id: CHAT.msg, off: (el.closest(".row") || el).getBoundingClientRect().top - box.getBoundingClientRect().top } : p;
    from = CHAT.from ? dayStartMs(CHAT.from) : null; to = CHAT.to ? dayEndMs(CHAT.to) : null;
    shown = all.filter(pass);
    win.set(bundleParts(shown));
    recs = []; win.list().forEach((m, i) => { if (m.recovery_status !== "live") recs.push(i); });
    none.remove();
    if (!shown.length) { none.replaceChildren(h("h3", null, all.length ? "No message matches these filters" : "No messages stored for this conversation"),
      all.length ? "Clear a filter to see more of the conversation." : "Snapchat deletes chats according to the conversation's retention setting; nothing for this conversation survived in the live database or in recoverable free space."); box.append(none); }
    const rec = shown.filter(m => m.recovery_status !== "live").length;
    count.textContent = shown.length === all.length ? `${fmtN(all.length)} messages` : `${fmtN(shown.length)} of ${fmtN(all.length)} messages`;
    stepLabel.textContent = rec ? `${fmtN(rec)} recovered` : ""; recI = -1;
    clearSlot.replaceChildren(...[clearFilters(active(), () => { Object.assign(CHAT, { kind: "", show: "all", find: "", sender: "", saved: false, media: false, reacted: false, unopened: false, from: "", to: "" }); route(); })].filter(Boolean));
    if (box.isConnected) { if (shown.length > had && at) win.back(at); else win.last(); }
  };
  const kindSel = h("select", { class: "field", "aria-label": "Message type", onchange: e => { CHAT.kind = e.target.value; draw(); } },
    h("option", { value: "" }, "All types"), ...["text", "snap", "media", "voice_note", "share", "sticker", "status", "notification_item", "story_reply"].filter(k => kinds.includes(k) || k === CHAT.kind).map(k => h("option", { value: k, selected: CHAT.kind === k }, `${kindLabel(k)} (${fmtN(all.filter(m => m.kind === k).length)})`)));
  const senderSel = senders.length > 2 ? h("select", { class: "field", "aria-label": "Sender", onchange: e => { CHAT.sender = e.target.value; route(); } },
    h("option", { value: "" }, "Anyone"), senders.map(([id, w]) => h("option", { value: id, selected: CHAT.sender === id }, (w.owner ? "Owner" : w.name) + ` (${fmtN(all.filter(m => m.sender_id === id).length)})`))) : null;
  const showSeg = segControl([["all", "All"], ["live", "Live"], ["recovered", "Recovered", recN || null]], CHAT.show, v => { CHAT.show = v; draw(); }, "Which messages to show");
  const stepper = recN ? h("span", { class: "stepper" }, h("button", { class: "iconbtn", "aria-label": "Previous recovered message", title: "Previous recovered message", onclick: () => step(-1) }, icon("left")), stepLabel,
    h("button", { class: "iconbtn", "aria-label": "Next recovered message", title: "Next recovered message", onclick: () => step(1) }, icon("right"))) : null;
  const meta = [];
  const fs = conv.feed_state || {};
  const PREF = { SILENT: "Muted", MENTION_ONLY: "Mentions only" };
  if (fs.pinned) meta.push(h("span", { class: "chip", title: "feed_entry.pinned_timestamp_ms is set; the app's own schema: “if set, the feed entry is pinned to the feed”" },
    icon("pin"), fs.pinned.is_time ? "Pinned " + fmtTs(fs.pinned.value, false) : "Pinned", " ", basis("SCHEMA")));
  if (fs.cleared_ts) meta.push(h("span", { class: "chip", title: "feed_entry.clear_conversation_timestamp_ms: when the chat was last cleared from the chat list" }, "Cleared " + fmtTs(fs.cleared_ts, false), " ", basis("SCHEMA")));
  if (fs.chat_notifications) meta.push(h("span", { class: "chip", title: "feed_entry.chat_notification_preference (the app's NotificationPreference: " + fs.chat_notifications + ")" }, "Chat notifications: " + (PREF[fs.chat_notifications] || fs.chat_notifications)));
  if (fs.call_notifications) meta.push(h("span", { class: "chip", title: "feed_entry.calling_notification_preference" }, "Call notifications: " + (PREF[fs.call_notifications] || fs.call_notifications)));
  if (fs.chat_muted_until) meta.push(h("span", { class: "chip" }, "Muted until " + fmtTs(fs.chat_muted_until)));
  if (fs.locked) meta.push(h("span", { class: "chip warn", title: "feed_entry.is_locked" }, "Locked chat"));
  if (fs.streak_frozen) meta.push(h("span", { class: "chip", title: "feed_entry.is_streak_frozen" }, "Streak frozen"));
  for (const x of fs.history || []) {
    const label = x.what === "pinned" ? "Was pinned" + (x.value > 1e12 ? " " + fmtTs(x.value, false) : "")
      : x.what === "cleared" ? "Was cleared " + fmtTs(x.value, false) : "Was set to " + (PREF[x.value] || x.value);
    meta.push(h("span", { class: "chip", title: `An ${x.status === "deleted" ? "deleted" : "earlier"} copy of this chat's feed record` + (x.record_ts ? `, current around ${fmtTs(x.record_ts)}` : "") + ", holds this. " + x.source },
      label, x.record_ts ? h("span", { class: "faint" }, " · copy from " + fmtDate(x.record_ts)) : null, " ", provBtn(x.source)));
  }
  if (conv.streak_count) meta.push(h("span", { class: "chip warn" }, icon("flame"), `Streak ${conv.streak_count}`));
  if (conv.last_expired_streak) meta.push(h("span", { class: "chip", title: "feed_entry.latest_expired_streak_count" }, `Last lost streak: ${conv.last_expired_streak} days`));
  const sr = conv.streak_history?.restores || [];
  if (sr.length) meta.push(h("button", { class: "chip warn", type: "button", title: "How the evidence shows the streak was restored",
    onclick: () => streakRestoreSheet(conv.streak_history) }, icon("flame"), `Streak restored ${sr.length === 1 ? "once" : sr.length + " times"}`, " ", basis("INFER")));
  const op = conv.opens || {};
  const pct = (a, b) => b ? Math.round(100 * a / b) + "%" : "";
  if (op.recv_snaps || op.sent_snaps) {
    const theirs = convPeer(conv) ? (convPeer(conv).name || "them") : "others";
    meta.push(h("span", { class: "openstat", title: "From the read time and seen-by list stored in each message" },
      op.recv_snaps ? [h("b", null, `Owner opened ${fmtN(op.recv_snaps_open)} of ${fmtN(op.recv_snaps)}`), ` snaps from ${theirs}`, op.recv_snaps_median_s != null ? ` · usually ${durShort(op.recv_snaps_median_s)} after` : ""] : null,
      op.recv_snaps && op.sent_snaps ? h("span", { class: "sep" }, "·") : null,
      op.sent_snaps ? [h("b", null, `${theirs.split(" ")[0]} opened ${fmtN(op.sent_snaps_open)} of ${fmtN(op.sent_snaps)}`), " of the owner's", op.sent_snaps_median_s != null ? ` · usually ${durShort(op.sent_snaps_median_s)} after` : ""] : null));
    if (op.recv_snaps_pending_live) meta.push(h("button", { class: "chip unopened", title: "Show only the snaps the owner has not opened", onclick: () => { CHAT.unopened = true; route(); } }, icon("camera"), `${fmtN(op.recv_snaps_pending_live)} not opened` + (op.oldest_pending ? ` since ${fmtDate(op.oldest_pending)}` : "")));
  }
  if (conv.retention && conv.retention.durations_s) meta.push(h("span", { class: "chip", title: "Conversation retention policy from conversation_metadata" }, "Retention: " + conv.retention.durations_s.map(s => s >= 86400 ? (s / 86400) + " d" : s + " s").join(" / ")));
  const exportBtn = h("button", { class: "btn sm", title: "Export the messages shown as CSV",
    onclick: () => exportCsv(["created_utc", "created_ms", "sender", "sender_id", "kind", "content_type", "text_or_summary", "saved", "saved_by", "seen_by", "recovery_status", "origin", "source"],
      shown.map(m => ({ created_utc: isoTs(m.created_ts), created_ms: m.created_ts, sender: m.sender?.name, sender_id: m.sender_id, kind: m.kind,
        content_type: m.content_type, text_or_summary: m.text || m.summary || "", saved: m.is_saved ? "yes" : "", saved_by: (m.saved_by_who || []).map(w => w.name).join("; "), seen_by: (m.seen_by_who || []).map(w => w.name).join("; "),
        recovery_status: m.recovery_status, origin: m.origin, source: m.source || "" })),
      "conversation_" + conv.conv_id) }, icon("download"), "CSV");
  const missing = all.reduce((n, m) => n + (m.media || []).filter(md => !md.file_relpath && !(md.remote && md.remote.status)).length, 0);
  const allMedia = all.reduce((n, m) => n + (m.media || []).length, 0);
  const fetchBtn = allMedia ? h("button", { class: "btn sm", disabled: !missing, title: missing ? "Download and decrypt the media of this conversation that is not on the phone, from Snapchat's servers. Uses the network; asks first." : "Every media item of this conversation is already on the device or was already asked for.",
    onclick: () => startFetch({ scope: "missing", conv: conv.conv_id, label: conv.display || "" }, `the ${fmtN(missing)} media item${missing === 1 ? "" : "s"} of this conversation that are not on the phone`) }, icon("cloud"), missing ? `Download media (${fmtN(missing)})` : "Media complete") : null;
  const chk = (label, key, title) => h("label", { class: "mfrow", title: title || null }, h("input", { type: "checkbox", checked: !!CHAT[key], onchange: e => { CHAT[key] = e.target.checked; route(); } }), label);
  const more = moreFilters([
    { el: chk("Saved in chat", "saved"), active: CHAT.saved }, { el: chk("With media", "media"), active: CHAT.media }, { el: chk("With reactions", "reacted"), active: CHAT.reacted },
    op.recv_snaps_pending_live ? { el: chk(`Not opened by the owner (${fmtN(op.recv_snaps_pending_live)})`, "unopened", "Snaps from them the owner never opened"), active: CHAT.unopened } : null,
    senderSel ? { el: h("label", { class: "mfrow col" }, "Sender", senderSel), active: !!CHAT.sender } : null]);
  thread.append(h("div", { class: "tools" }, searchBox(CHAT.find, v => { CHAT.find = v; draw(); }, "Find in this conversation", 200), kindSel, showSeg, stepper,
      dateRange({ value: { from: CHAT.from, to: CHAT.to }, onchange: v => { CHAT.from = v.from; CHAT.to = v.to; draw(); } }), more,
      clearSlot, h("span", { style: "flex:1" }), count, fetchBtn,
      menuButton("Export", "download", [
        { label: "HTML package of this conversation…", sub: "pages, media, records, SHA-256 manifest", onclick: () => exportDialog({ convs: [conv.conv_id] }) },
        { label: "CSV of the messages shown", sub: "with the filters applied now", onclick: () => exportBtn.click() }], "Export this conversation")),
    meta.length ? h("div", { class: "tools meta" }, ...meta) : "", accountNote(conv.account, { compact: true, key: conv.conv_id }) || "");
  draw();
  thread.append(box);
  const jump = CHAT.msg && CHAT.msg !== CHAT.onscreen;  // a message was asked for (a link, a search hit), not merely still selected
  const drawer = CHAT.msg && all.some(x => x.id === CHAT.msg) ? h("aside", { class: "drawer", "aria-label": "Forensic record" }) : null;
  if (!drawer) CHAT.msg = null;
  CHAT.onscreen = CHAT.msg;
  root.classList.toggle("with-drawer", !!drawer);
  view.put(thread, drawer);
  const left = CHAT.places.get(convId);
  view.thread = { conv: convId, win, filters: filterKey(), n: shown.length };
  if (drawer) openMessage(CHAT.msg, drawer, root);
  root._shown = () => {
    view.settle();
    const k = win.index(CHAT.msg);
    if (k >= 0 && (jump || !left)) win.show(k);
    // The same messages again (after a download, another time zone, a look at another page), or more of them because a
    // filter was taken away: the reader stays where they were.  Otherwise the newest message is shown.
    else if (left && (left.filters === filterKey() || left.n < shown.length)) win.back(left);
    else win.last();
  };
  return root;
}
// A long video is stored as several message records (a bundle).  The phone shows one video, so the chat does too:
// the parts are folded into the first one, which then carries every part's media.  Each part keeps its own record.
function bundleParts(list) {
  const out = [];
  for (const m of list) {
    const p = out[out.length - 1];
    const head = p && (p._parts ? p._parts[0] : p);
    const same = head && (m.bundle_size || 0) > 1 && head.bundle_size === m.bundle_size && head.sender_id === m.sender_id
      && (head.bundle_key && m.bundle_key ? head.bundle_key === m.bundle_key : Math.abs((m.created_ts || 0) - (head.created_ts || 0)) < 15000)
      && !(p._parts || [p]).some(x => x.bundle_index === m.bundle_index);
    if (same) {
      const parts = (p._parts || [p]).concat(m).sort((a, b) => (a.bundle_index || 0) - (b.bundle_index || 0));
      const first = parts[0];
      out[out.length - 1] = { ...first, _parts: parts, media: parts.flatMap(x => x.media || []), is_saved: parts.some(x => x.is_saved) ? 1 : 0,
        recovery_status: parts.every(x => x.recovery_status === "live") ? "live" : parts.find(x => x.recovery_status !== "live").recovery_status,
        origin: (parts.find(x => x.recovery_status !== "live") || first).origin, sent_to: Math.max(...parts.map(x => x.sent_to || 1)) };
    } else out.push(m);
  }
  return out;
}
function durShort(sec) {
  sec = Math.round(sec);
  if (sec < 60) return sec + " s";
  if (sec < 3600) return Math.round(sec / 60) + " min";
  if (sec < 86400) { const h = Math.floor(sec / 3600), mm = Math.round((sec % 3600) / 60); return h + " h" + (mm ? " " + mm + " min" : ""); }
  const d = Math.floor(sec / 86400), hh = Math.round((sec % 86400) / 3600); return d + (d === 1 ? " day" : " days") + (hh ? " " + hh + " h" : "");
}
function sameDay(a, b) { return a && b && fmtDay(a) === fmtDay(b); }
function convPeer(c) { const o = (c.participants || []).filter(p => !p.owner); return c.kind !== "Group" && o.length === 1 && o[0].id ? o[0] : null; }
function convPic(c) { const p = convPeer(c); return p ? p.avatar : null; }
function kindLabel(k) {
  return ({ text: "Chat", snap: "Snap", media: "Gallery media", share: "Share", sticker: "Sticker", status: "Status event",
    notification_item: "Team Snapchat notification", story_reply: "Reply to a story", creative_tool_item: "Creative tool item",
    voice_note: "Voice note", ad: "Sponsored", map_reaction: "Map reaction", empty: "Empty" })[k] || k;
}
function kindIcon(k) { return ({ snap: "camera", media: "image", voice_note: "mic", share: "share", sticker: "sticker", status: "info", notification_item: "bell", story_reply: "reply" })[k] || "chat"; }
// What one media item is, from field 8 of its media reference (the app's MediaReferenceType; 9 follows from the files).
const MTYPE = { image: "Photo", video: "Video", video_no_sound: "Video, no sound", audio: "Voice note", animated_image: "GIF", overlay: "Overlay" };
function mtypeLabel(t) { return MTYPE[t] || (t ? t.replace(/_/g, " ") : "Media"); }
function mediaKindNote(m) {          // "Video", "Photo", "2 photos, video": only when every item says what it is
  const ts = (m.media || []).map(x => x.media_type).filter(Boolean);
  if (!ts.length || ts.length !== (m.media || []).length) return "";
  const n = {}; ts.forEach(t => { n[t] = (n[t] || 0) + 1; });
  return Object.entries(n).map(([t, c]) => c > 1 ? `${c} × ${mtypeLabel(t).toLowerCase()}` : mtypeLabel(t)).join(", ");
}
// How long the sender let a snap be looked at (snap record, playback fields).  The record holds the playing time in
// seconds (field 8) or, instead of it, a mark for no time limit (field 6).  Whether the snap is a photo or a video
// comes from its media reference.  A record with neither, or with a setting nobody has decoded, is given no reading.
function playbackNote(m) {
  const p = m.details && m.details.playback;
  if (!p || m.kind !== "snap") return null;
  const len = p.kind === "video" && p.ms ? (p.ms / 1000).toFixed(p.ms % 1000 ? 1 : 0) + " s" : "";
  if (p.kind === "video") {
    if (p.no_limit) return { text: (len ? len + ", " : "") + "loops", long: (len ? len + " long, " : "") + "plays again until closed", basis: "INFER",
      why: "The snap record carries the no-limit mark (playback field 6). On a photo that mark means no time limit; on a video it is read as the setting that repeats it until closed." };
    if (p.seconds || (p.label === "Plays once")) return { text: (len ? len + ", " : "") + "plays once", long: (len ? len + " long, " : "") + "plays once", basis: "INFER",
      why: "The snap record stores a playing time (playback field 8) instead of the no-limit mark, read as a video that plays once." };
    return len ? { text: len, long: len + " long", basis: null, why: "The length of the video (media record). How it plays is not decoded for this record." } : null;
  }
  if (p.seconds) return { text: `${p.seconds} s timer`, long: `Shown for ${p.seconds} second${p.seconds === 1 ? "" : "s"}`, basis: "DATA",
    why: "The sender set this snap to close after that many seconds (snap record, playback field 8). Where the same capture is also a Memory with a timer, the two are equal." };
  if (p.no_limit) return { text: "no time limit", long: "No time limit", basis: "DATA",
    why: "The snap record carries the no-limit mark (playback field 6) instead of a number of seconds. Where the same capture is also a Memory whose record stores this, the two agree." };
  return { text: "", long: "No timer stored", basis: null, quiet: true, why: "The snap record holds neither a number of seconds nor the no-limit mark, so nothing is read into it." };
}
// The objects Snapchat's servers hold for a saved snap (media, thumbnail, overlay) and what a fetch found of each.
function storedObjects(objects) {
  return h("div", { class: "tablewrap" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, h("th", null, "Stored object"), h("th", null, "Server copy"), h("th", null, "Key from"), h("th", null, ""))),
    h("tbody", null, objects.map(o => h("tr", null, h("td", null, o.role, o.size ? h("span", { class: "faint" }, " · " + fmtBytes(o.size)) : null),
      h("td", null, o.status === "recovered" ? h("span", { class: "chip ok" }, "fetched and decrypted") : h("span", { class: "chip" }, o.status)),
      h("td", { class: "faint" }, o.key_basis || ""),
      h("td", null, o.path ? h("a", { class: "btn sm", href: remoteUrl(o.path), target: "_blank" }, o.type === "mp4" ? "Play" : "Open") : null))))));
}
// A picture of a saved snap from its fetched objects: the thumbnail, or the media itself when it is a picture.
function fetchedPicture(objects) {
  return (objects || []).find(o => o.role === "thumbnail" && o.path) || (objects || []).find(o => o.role === "media" && o.path && ["jpeg", "png", "webp", "gif"].includes(o.type)) || null;
}
// A saved photo's viewing time as its Memories record holds it.  "No limit" is the app's own mark.  Three seconds is
// what the app stores when no timer was chosen, so by itself it does not show that one was.
function memTimer(r) {
  if (r.no_limit) return { text: "no limit", why: "Marked as having no time limit in the Memories record (is_infinite_duration)." };
  const s = +r.duration;
  if (!(s > 0)) return null;
  return s === 3
    ? { text: "3 s (default)", why: "The record holds 3 seconds, the value the app stores when no timer was chosen. It does not show that a timer was set." }
    : { text: `${s} s timer`, why: "The timer held in the Memories record (duration)." };
}
const KIND_HELP = { media: "Sent in the chat from the phone's gallery or files, not taken as a snap (content type 2, EXTERNAL_MEDIA)",
  voice_note: "Chat media whose item is audio (media type AUDIO in the app's own list)", snap: "Taken with the Snapchat camera (content type 0)" };

function messageEl(m, isGroup, owner) {
  const me = m.sender_id === owner;
  const rec = m.recovery_status !== "live";
  const sel = CHAT.msg === m.id;
  const open = e => { e.stopPropagation(); CHAT.msg = CHAT.onscreen = m.id; document.querySelectorAll('.msgs [aria-selected="true"]').forEach(x => x.setAttribute("aria-selected", "false")); e.currentTarget.setAttribute("aria-selected", "true"); const root = $(".chats"); let d = $(".drawer"); if (!d) { d = h("aside", { class: "drawer", "aria-label": "Forensic record" }); root.append(d); } root.classList.add("with-drawer"); openMessage(m.id, d, root); };
  if (m.kind === "status" || m.kind === "notification_item") {
    const who = m.sender?.name || "";
    const text = m.kind === "notification_item" ? (m.summary || "Notification") : `${who}: ${m.summary || "Status event"}`;
    return h("div", { class: "sysline" + (rec ? " recovered" : ""), role: "button", tabindex: 0, "aria-selected": String(sel), onclick: open },
      icon(m.kind === "notification_item" ? "bell" : (m.details?.status_type === "STREAK" ? "flame" : "info")), " ", text, " · ", fmtTime(m.created_ts), rec ? [" ", h("span", { class: "stamp" }, "RECOVERED")] : null);
  }
  const b = h("div", { class: "bubble" + (rec ? " recovered" : ""), role: "button", tabindex: 0, "aria-selected": String(sel), onclick: open });
  if (isGroup && !me) b.append(h("a", { class: "who", href: "#/person/" + (m.sender_id || ""), onclick: e => e.stopPropagation() }, m.sender?.name || "Unknown"));
  if (m.quoted) b.append(h("div", { class: "quote" }, h("strong", null, m.quoted.sender + ": "), m.quoted.text));
  else if (m.quoted_server_id) b.append(h("div", { class: "quote" }, "Reply to message #" + m.quoted_server_id + " (not stored on device)"));
  const mk = m.kind === "snap" || m.kind === "media" ? mediaKindNote(m) : "";
  const pb = playbackNote(m);
  if (m.kind !== "text") b.append(h("div", { class: "kindline", title: KIND_HELP[m.kind] || null }, icon(kindIcon(m.kind)), kindLabel(m.kind), mk ? h("span", { class: "mkind" }, " · " + mk) : "",
    pb && pb.text ? h("span", { class: "mkind timer", title: pb.why }, " · ", icon("clock"), pb.text) : "", m.media_count > 1 && !m._parts && !mk ? ` · ${m.media_count} items` : "",
    (m.bundle_size || 0) > 1 ? (() => { const n = (m._parts || [m]).length, miss = m.bundle_size - n, known = (m.parts_elsewhere || []).length;
      return ` · one recording in ${m.bundle_size} parts` + (miss ? ` · ${n} stored for this chat` + (known ? `, ${known} known from other chats` : "") + (miss - known > 0 ? `, ${miss - known} not found` : "") : ""); })() : ""));
  const sc = shareCard(m, owner);
  if (sc) b.append(sc);
  if (m.text) b.append(h("div", { class: "txt" }, m.kind === "snap" ? h("span", { class: "faint", style: "font-size:11.5px;display:block" }, "Caption on the snap") : null, linkify(m.text)));
  else if (m.summary && !["snap", "media", "voice_note"].includes(m.kind) && !sc) b.append(h("div", { class: "sub" }, m.summary));
  if ((m.details?.links || []).length) b.append(linkRow(m.details.links));
  if (m.kind === "snap" && m.details && (m.details.place_stickers || m.details.lenses)) b.append(h("div", { class: "users", style: "margin-top:4px" },
    (m.details.place_stickers || []).map(p => h("span", { class: "chip", title: "Place sticker on the snap" }, icon("map"), " ", p.name)),
    (m.details.lenses || []).filter(l => l.name).slice(0, 1).map(l => h("span", { class: "chip", title: "Lens used, lens ID " + l.id }, "Lens: " + l.name))));
  if (m.media && m.media.length) {
    const cached = m.media.filter(md => md.file_relpath);
    if (cached.length) {
      const g = h("div", { class: "medias" });
      for (const md of cached) {
        const isVid = md.file_type === "mp4";
        g.append(h("div", { class: "mthumb", style: mediaShape(m, md) }, isVid ? videoThumb(fileUrl(md.file_relpath), md.file_relpath.split("/").pop()) : h("img", { src: thumbUrl(md.file_relpath), alt: "Cached media for this message", loading: "lazy" }),
          h("span", { class: "badge" }, icon(isVid ? "video" : "image"), "on device")));
      }
      b.append(g);
    }
    const srv = m.media.filter(md => !md.file_relpath && md.remote && md.remote.status === "recovered");
    if (srv.length) b.append(h("div", { class: "medias" }, srv.map(md => serverThumb(md.remote, null, mediaShape(m, md)))));
    const gone = m.media.filter(md => !md.file_relpath && md.remote && md.remote.status === "not on server").length;
    const miss = m.media.length - cached.length - srv.length - gone;
    if (gone) b.append(h("div", { class: "nocache" }, `${gone === 1 ? "Media" : gone + " media items"} not on the device and no longer on Snapchat's servers`));
    if (miss > 0) { const one = m.media.find(md => !md.file_relpath && !(md.remote && ["recovered", "not on server"].includes(md.remote.status)));
      b.append(h("div", { class: "nocache", title: "Media ids: " + m.media.filter(md => !md.file_relpath && !md.remote).map(md => md.media_id || "?").join(", ") },
        `${miss === 1 ? mtypeLabel(one && one.media_type) : miss + " media items"} not cached on device`)); }
  }
  if ((m.parts_elsewhere || []).length) {
    const tiles = m.parts_elsewhere.flatMap(pe => pe.media.map(md => h("div", { class: "mthumb elsewhere", style: mediaShape(m, md) },
      md.file_relpath ? (md.file_type === "mp4" ? videoThumb(fileUrl(md.file_relpath), md.file_relpath.split("/").pop()) : h("img", { src: thumbUrl(md.file_relpath), alt: "", loading: "lazy" }))
        : (md.remote && md.remote.status === "recovered" ? serverThumb(md.remote, null, mediaShape(m, md)) : h("div", { class: "nofile" }, icon("video"), "not on the device")),
      h("span", { class: "badge" }, `part ${pe.bundle_index + 1} · from another chat`))));
    b.append(h("div", { class: "elsewhere-note" }, `Part ${m.parts_elsewhere.map(pe => pe.bundle_index + 1).join(", ")} of this recording has no record in this chat. It is the same recording sent at the same moment to ${fmtN(Math.max(...m.parts_elsewhere.map(pe => pe.conversations)))} other chats, shown here from one of those records.`),
      h("div", { class: "medias" }, tiles));
  }
  if (m.reactions && m.reactions.length) b.append(reactionChips(m.reactions));
  const foot = h("div", { class: "foot" });
  if (rec) foot.append(h("span", { class: "stamp", title: "Recovered from " + m.origin }, m.recovery_status === "earlier-version" ? "EARLIER VERSION" : "RECOVERED"));
  if (["snap", "media", "text"].includes(m.kind) && m.recovery_status === "live" || m.opened) {
    const o = m.opened;
    foot.append(h("span", { title: "Sent " + fmtTs(m.created_ts) }, fmtTime(m.created_ts)));
    if (o) foot.append(h("span", { class: "opened", title: `First opened ${fmtTs(o.ts)} (read time stored in the message)` }, icon("eye"),
      (o.by === "owner" ? "opened " : o.by === "them" ? "they opened " : "first opened ") + (sameDay(o.ts, m.created_ts) ? fmtTime(o.ts) : fmtTs(o.ts, false)) + (o.lag_s >= 60 ? `, ${durShort(o.lag_s)} later` : "")));
    else if (["snap", "media"].includes(m.kind)) foot.append(me
      ? h("span", { class: "unopened-mark soft", title: "No read time is stored and the recipient is not in the seen-by list. The phone records an open only when it learns of it, so this does not prove the recipient never opened it." }, "no open recorded")
      : h("span", { class: "unopened-mark", title: "No read time is stored and the owner is not in the seen-by list: not opened on this account" }, "not opened"));
  } else foot.append(h("span", { title: "Sent " + fmtTs(m.created_ts) }, fmtTime(m.created_ts)));
  b.append(foot);
  // Who did what with this message, in words (the lists are stored in the message itself).
  const names = list => { const n = (list || []).map(w => w.owner ? "the owner" : (w.name || "unknown")); return n.length > 4 ? n.slice(0, 4).join(", ") + ` and ${n.length - 4} more` : n.join(", "); };
  const lines = [];
  if (m.sent_to > 1) lines.push(h("div", null, icon("share"), "Sent to ", h("b", null, `${fmtN(m.sent_to)} conversations`), " at once"));
  if ((m.saved_by_who || []).length) lines.push(h("div", null, icon("bookmark"), "Saved by ", h("b", null, names(m.saved_by_who))));
  else if (m.is_saved) lines.push(h("div", null, icon("bookmark"), "Saved in chat (who saved it is not recorded)"));
  if ((m.replayed_who || []).length) lines.push(h("div", null, icon("reply"), "Replayed by ", h("b", null, names(m.replayed_who))));
  const seen = (m.seen_by_who || []).filter(w => w.id !== m.sender_id);
  if (seen.length && isGroup) lines.push(h("div", null, icon("eye"), "Seen by ", h("b", null, names(seen))));
  else if (seen.length && !m.opened) foot.prepend(h("span", { title: "Seen by " + names(seen) }, icon("eye"), " seen"));
  if (lines.length) b.append(h("div", { class: "people" }, lines));
  return h("div", { class: "row" + (me ? " me" : "") }, b);
}

async function openMessage(id, drawer, root) {
  drawer.replaceChildren(h("div", { class: "dh" }, h("h3", { tabindex: -1 }, "Forensic record"), h("button", { class: "iconbtn", "aria-label": "Close", onclick: () => { CHAT.msg = CHAT.onscreen = null; drawer.remove(); root.classList.remove("with-drawer"); document.querySelectorAll(".msgs [aria-selected='true']").forEach(x => x.setAttribute("aria-selected", "false")); } }, icon("x"))),
    h("section", null, h("div", { class: "skel" }), h("div", { class: "skel" })));
  let m;
  try { m = await api("/api/message", { id }); } catch (e) { drawer.append(h("div", { class: "err" }, e.message)); return; }
  const d = m.details || {};
  const sec = (title, ...kids) => h("section", null, h("h4", null, title), ...kids);
  const users = list => list && list.length ? h("div", { class: "users" }, list.map(u => h("span", { class: "chip" + (u.owner ? " accent" : ""), title: u.id }, u.owner ? "Owner" : u.name))) : h("span", { class: "faint" }, "none");
  const els = [];
  const fold = (title, open, ...kids) => h("details", { class: "sec", open }, h("summary", null, title), h("div", null, ...kids));
  const tagSec = fold(m.tag ? "Examiner tag: " + m.tag.label : "Examiner tag", !!m.tag, tagEditor("message", m.id, m.tag));
  // At a glance: what it is, who sent it, when, and what happened to it. The full record follows.
  const replayed = (m.other_lists || {}).replayed_by || [];
  const gist = m.text || (m.summary && m.summary !== kindLabel(m.kind) ? m.summary : "") || "";
  els.push(h("section", { class: "recsum" },
    h("div", { class: "rs-kind" }, icon(kindIcon(m.kind)), kindLabel(m.kind)),
    h("div", { class: "rs-from" }, m.sender_id ? h("a", { href: "#/person/" + m.sender_id }, m.sender.name) : m.sender.name, m.sender.username ? h("span", { class: "faint" }, ` @${m.sender.username}`) : null),
    gist ? h("div", { class: "rs-text" }, gist.length > 280 ? gist.slice(0, 280) + "…" : gist) : null,
    h("dl", { class: "kv" },
      h("dt", null, "Sent"), h("dd", null, fmtTs(m.created_ts), epochNote(m.created_ts)),
      h("dt", null, "Opened"), h("dd", null, m.read_ts ? [fmtTs(m.read_ts), epochNote(m.read_ts)] : h("span", { class: "faint" }, "no read time stored")),
      (m.saved_by || []).length ? [h("dt", null, "Saved by"), h("dd", null, users(m.saved_by))] : null,
      replayed.length ? [h("dt", null, "Replayed by"), h("dd", null, users(replayed))] : null,
      mediaKindNote(m) ? [h("dt", null, "Media"), h("dd", null, mediaKindNote(m), d.video_ms ? ` · ${(d.video_ms / 1000).toFixed(1)} s` : "", " ",
        basis((m.media || []).some(x => x.media_type === "video_no_sound") ? "DATA" : "APK"))] : null,
      playbackNote(m) ? (pb => [h("dt", null, "Viewing time"), h("dd", null, pb.long, " ", basis(pb.basis))])(playbackNote(m)) : null,
      m.captured_ts ? [h("dt", null, "Captured"), h("dd", null, fmtTs(m.captured_ts), " ", basis("DATA"), epochNote(m.captured_ts))] : null)));
  if ((m.memories || []).length) {
    const mm = m.memories;
    els.push(sec("Saved to Memories as well",
      h("p", { class: "note", style: "margin:0 0 8px" }, mm.length === 1
        ? "A Memory was captured at the same moment as this snap, to the millisecond, so it is the same capture, also kept in Memories."
        : `${fmtN(mm.length)} Memories were captured at the same moment as this snap, to the millisecond: one recording kept in parts. The part with the same length as this snap is listed first.`, " ", basis("DATA")),
      mm.map(x => h("dl", { class: "kv memlink" },
        h("dt", null, "Captured"), h("dd", null, fmtTs(+x.captured_ts), x.time_zone ? h("span", { class: "faint" }, " · " + x.time_zone) : null, epochNote(+x.captured_ts)),
        x.saved_ts && Math.abs(+x.saved_ts - +x.captured_ts) > 60000 ? [h("dt", null, "Saved to Memories"), h("dd", null, fmtTs(+x.saved_ts), epochNote(+x.saved_ts))] : null,
        +x.duration > 0 && +x.media_type !== 0 ? [h("dt", null, "Length"), h("dd", null, (+x.duration).toFixed(1) + " s", x.same_length ? h("span", { class: "chip ok", style: "margin-left:6px" }, "same as this snap") : null)] : null,
        x.latitude ? [h("dt", null, "Location"), h("dd", null, x.place ? [x.place, " ", basis("INFER")] : null,
          h("div", { class: "mono faint", style: "font-size:11.5px" }, `${(+x.latitude).toFixed(4)}, ${(+x.longitude).toFixed(4)}`))] : null,
        x.my_eyes_only ? [h("dt", null, "My Eyes Only"), h("dd", null, h("span", { class: "chip warn" }, "Yes"))] : null,
        h("dt", null, "Record"), h("dd", null, provBtn(x.source), " ", h("a", { href: "#/memories", onclick: () => { MEM.focus = x.snap_id; } }, "Open in Memories"))))));
  }
  els.push(fold("Message record", false, h("dl", { class: "kv" },
    h("dt", null, "Type"), h("dd", null, kindLabel(m.kind), " · content_type ", h("span", { class: "mono" }, m.content_type), " ", h("span", { class: "mono" }, m.type_code), " ", basis(d.content_type_basis)),
    d.content_type_note ? [h("dt", null, "Why"), h("dd", { class: "faint" }, d.content_type_note)] : null,
    h("dt", null, "Sender"), h("dd", null, m.sender_id ? h("a", { href: "#/person/" + m.sender_id }, m.sender.name) : m.sender.name, m.sender.username ? ` (@${m.sender.username})` : "", h("div", { class: "mono faint" }, m.sender_id || "")),
    h("dt", null, "Created"), h("dd", null, fmtTs(m.created_ts), epochNote(m.created_ts)),
    h("dt", null, "First read"), h("dd", null, m.read_ts ? [fmtTs(m.read_ts), epochNote(m.read_ts)] : "—", h("div", { class: "faint", style: "font-size:11.5px" }, "read_timestamp: first read by any participant")),
    h("dt", null, "State"), h("dd", null, m.state || "—", m.release_policy ? " · release " + m.release_policy : ""),
    playbackNote(m) ? (pb => [h("dt", null, "Viewing time"), h("dd", null, pb.long, " ", basis(pb.basis), h("div", { class: "faint", style: "font-size:11.5px" }, pb.why))])(playbackNote(m)) : null,
    m.encryption ? [h("dt", null, "E2E envelope"), h("dd", null, h("span", { class: "mono" }, m.encryption), h("div", { class: "faint", style: "font-size:11.5px" }, "Content is stored decrypted; envelope kept for reference."))] : null,
    m.text ? [h("dt", null, "Text"), h("dd", null, m.text)] : (m.summary ? [h("dt", null, "Summary"), h("dd", null, m.summary)] : null))));
  if (m.recovery_status !== "live") {
    els.push(sec("Recovery", h("p", { class: "note" }, m.recovery_status === "deleted" ? "This record no longer exists in the live database. It was rebuilt from deleted SQLite space." : "An earlier stored copy of a message whose row still exists: its content was later replaced (a deleted message leaves an empty record in its place). The words below are what the row held before."),
      h("dl", { class: "kv" }, h("dt", null, "Found in"), h("dd", null, originLabel(m.origin), h("div", { class: "mono faint", style: "font-size:11.5px" }, m.origin)), h("dt", null, "Confidence"), h("dd", null, m.confidence, h("div", { class: "faint", style: "font-size:11.5px" }, CONF_HELP[m.confidence] || "")),
        d.recovery?.versions ? [h("dt", null, "Copies found"), h("dd", null, d.recovery.versions)] : null,
        d.recovery?.states?.length ? [h("dt", null, "Copies found"), h("dd", null, `${d.recovery.copies} with these words, in ${d.recovery.states.length} state${d.recovery.states.length > 1 ? "s" : ""} of the row`,
          h("ul", { class: "copylist" }, d.recovery.states.map(c => h("li", null, h("span", null, String(c.state || "").toLowerCase(), c.created_ts ? " · " + fmtTs(+c.created_ts) : "", c.server_message_id ? ` · server number ${c.server_message_id}` : " · not yet numbered by the server"), " ", provBtn(c.location)))))] : null,
        d.recovery?.live_text !== undefined ? [h("dt", null, "Live text now"), h("dd", null, d.recovery.live_text || "(none)")] : null)));
  }
  if (m.removal) {
    const x = m.removal, dur = sec => sec >= 86400 ? (sec / 86400) + (sec === 86400 ? " day" : " days") : (sec / 3600) + " hours";
    const tot = x.same_class.live + x.same_class.gone;
    const why = x.verdict === "after_view" ? `Consistent with this conversation's retention setting. The message was opened and not saved, and the latest activity in the evidence is ${x.since_read_days} days after it was opened, which is longer than the ${dur(x.retention_s[0])} the conversation keeps an opened message.`
      : x.verdict === "expired" ? `Consistent with this conversation's retention setting. It was never opened, and it is ${x.age_days} days older than the latest activity in the evidence, which is longer than the ${dur(x.retention_s[x.retention_s.length - 1])} the conversation keeps an unopened message.`
      : x.verdict === "saved" ? "Not explained by the retention setting: the message was saved in chat, and saved messages are normally kept."
      : "Not explained by the retention setting: by its age and read state the conversation would still be keeping it.";
    els.push(sec("Why it is not in the live database", h("p", { style: "margin:0 0 8px" }, why, " ", basis("INFER")),
      h("dl", { class: "kv" },
        h("dt", null, "Retention stored for this conversation"), h("dd", null, x.retention_s.length ? x.retention_s.map(dur).join(" and ") : "not stored"),
        h("dt", null, "Opened"), h("dd", null, x.read ? "Yes, first read " + fmtTs(m.read_ts) : "No read time stored"),
        h("dt", null, "Saved in chat"), h("dd", null, x.saved ? "Yes" : "No"),
        tot ? [h("dt", null, "Same kind of message in this case"), h("dd", null, `${fmtN(x.same_class.gone)} of ${fmtN(tot)} are gone from the live database`, h("div", { class: "faint", style: "font-size:11.5px" }, `${kindLabel(m.kind).toLowerCase()}, ${x.read ? "opened" : "not opened"}, ${x.saved ? "saved" : "not saved"}, ${x.same_class.age}`))] : null,
        x.erase_notice ? [h("dt", null, "“Deleted a chat” notice"), h("dd", null, `${x.erase_notice.who.owner ? "The owner" : x.erase_notice.who.name} left one in this conversation on ${fmtTs(x.erase_notice.ts)}. It does not say which message.`)] : null),
      h("p", { class: "faint", style: "font-size:11.5px;margin:8px 0 0" }, "The phone keeps no record of when or why a message was removed. This sets the message beside the retention setting and beside comparable messages; it is context, not proof of who or what removed it.")));
  }
  if ((m.parts || []).length > 1 || (m.bundle_size || 0) > 1) {
    const have = (m.parts || []).map(p => p.bundle_index);
    els.push(sec("One recording, stored in parts", h("p", { style: "margin:0 0 8px" }, `Snapchat stores a long video as a bundle of segments. This record is part ${(m.bundle_index ?? 0) + 1} of ${m.bundle_size}; the phone shows the bundle as one video.`, " ", basis("SCHEMA")),
      h("div", { class: "users" }, Array.from({ length: m.bundle_size }, (_, i) => { const p = (m.parts || []).find(q => q.bundle_index === i);
        return p ? h("button", { class: "chip" + (p.id === m.id ? " accent" : ""), onclick: () => { CHAT.msg = p.id; openMessage(p.id, drawer, root); } }, `Part ${i + 1}` + (p.recovery_status !== "live" ? " · recovered" : "")) : h("span", { class: "chip", title: "No record of this part in this conversation" }, `Part ${i + 1} · ` + ((m.parts_elsewhere || []).some(pe => pe.bundle_index === i) ? "in other chats only" : "not found")); })),
      m.bundle_id ? h("div", { class: "mono faint", style: "font-size:11.5px;margin-top:6px" }, "bundle " + m.bundle_id)
        : m.bundle_id_inferred ? h("div", { class: "faint", style: "font-size:11.5px;margin-top:6px" }, "The bundle ID was in the overwritten part of this record. It was restored from the media ID, which belongs to exactly one bundle in the other conversations: ", h("span", { class: "mono" }, m.bundle_id_inferred), " ", basis("DATA"))
        : h("div", { class: "faint", style: "font-size:11.5px;margin-top:6px" }, "The bundle ID was in the overwritten part of this record; the parts were matched by sender, size of the bundle and time."),
      (m.parts_elsewhere || []).length ? h("dl", { class: "kv", style: "margin-top:10px" }, m.parts_elsewhere.map(pe => [h("dt", null, `Part ${pe.bundle_index + 1}`),
        h("dd", null, "No record in this conversation. The same part of the same bundle is stored in ", h("b", null, `${fmtN(pe.conversations)} other conversation${pe.conversations === 1 ? "" : "s"}`), ". ",
          h("a", { href: "#/chats/" + pe.example_conv, onclick: () => { CHAT.msg = pe.example_message; } }, "Open one of them"), " ", basis("DATA"),
          pe.expected_number != null ? h("div", { class: "faint", style: "font-size:11.5px;margin-top:3px" }, pe.number_free
            ? `Message number ${fmtN(pe.expected_number)} is missing from this conversation, which is where this part would sit` + (m.bundle_order_stats ? `: in ${fmtN(m.bundle_order_stats[0])} of ${fmtN(m.bundle_order_stats[1])} cases in this evidence the parts of a recording are numbered one after another.` : ".")
            : `Message number ${fmtN(pe.expected_number)}, where this part would normally sit, belongs to another message here, so the numbering does not confirm that the part was sent to this conversation.`, " ", basis("INFER")) : null)])) : null));
  }
  if ((m.also_in || []).length) {
    const live = m.also_in.filter(o => o.recovery_status === "live").length;
    els.push(sec(`Same snap in ${fmtN(m.also_in.length)} other conversation${m.also_in.length === 1 ? "" : "s"}`,
      h("p", { style: "margin:0 0 8px" }, `The same media item was sent to ${fmtN(m.also_in.length + 1)} conversations. In ${fmtN(live)} of the others its record is still live; in ${fmtN(m.also_in.length - live)} it was recovered.`, " ", basis("DATA")),
      h("div", { class: "alsoin" }, m.also_in.map(o => h("a", { href: "#/chats/" + o.conv_id, onclick: () => { CHAT.msg = o.id; } }, h("span", null, o.name),
        h("span", { class: "faint" }, fmtTime(o.created_ts)), o.recovery_status !== "live" ? h("span", { class: "stamp" }, "RECOVERED") : (o.is_saved ? h("span", { class: "chip" }, "saved") : o.read_ts ? h("span", { class: "chip" }, "opened") : h("span", { class: "chip" }, "not opened")))))));
  }
  // Each list is stored in the message's own record as bare user IDs, so the source of "saved by" is this
  // message row and the field named beside it.  The message holds two times only (created, first read).
  const whoRow = (label, list, field, how) => [h("dt", null, label), h("dd", null, users(list), " ", basis("DATA"), " ", provBtn(m.source),
    h("div", { class: "faint", style: "font-size:11.5px" }, `message record, field ${field}` + ((list || []).length ? ` · ${list.length} user ID${list.length === 1 ? "" : "s"}` : " · empty") + (how ? " · " + how : "")))];
  els.push(sec("Who interacted", h("dl", { class: "kv" },
    whoRow("Saved by", m.saved_by, "6.6", m.is_saved ? null : "the message is not marked saved"),
    whoRow("Seen by", m.seen_by, "6.4"),
    whoRow("Released by", m.released_by, "6.5", "participants whose app has finished with the message and released it, so it can be removed under the chat's retention setting (the app's MessageReleasePolicy decides when)"),
    ...(m.other_lists ? Object.entries(m.other_lists).map(([k, v]) => [h("dt", null, k === "replayed_by" ? "Replayed by" : k), h("dd", null, users(v), " ", basis("INFER"), " ", provBtn(m.source),
      h("div", { class: "faint", style: "font-size:11.5px" }, k === "replayed_by" ? "message record, field 6.18 (user and replay count)" : "message record, metadata list"))]) : [])),
    h("p", { class: "faint", style: "font-size:11.5px;margin:10px 0 0" }, "These lists come from the message itself, not from a separate log. Each entry is a user ID with no time attached: the record says who saved or saw the message, not when. ",
      "Trace opens the message row itself, so the field can be read there.")));
  if (m.reactions && m.reactions.length) els.push(sec(`Reactions (${m.reactions.length})`, reactionTable(m.reactions, m.source)));
  if (d.share) els.push(sec(d.share.type === "story_reply" ? "Story reply" : "What was shared", shareFacts(d.share, m.source)));
  if ((d.links || []).length) els.push(sec("Links", linkRow(d.links, true)));
  if (d.status_type) els.push(sec("Status event", h("dl", { class: "kv" },
    d.capture ? [h("dt", null, "Notice"), h("dd", null, (d.capture.type || "Screen capture") + " by the sender of this notice ", basis(d.status_basis || "DATA")),
      h("dt", null, "What was captured"), h("dd", null, "Not decoded. ", h("span", { class: "faint" }, d.capture.target_note)),
      h("dt", null, "Stored fields"), h("dd", { class: "mono" }, JSON.stringify(d.capture.fields))] : null,
    d.save ? [h("dt", null, "Notice"), h("dd", null, "Saved to Camera Roll by the sender of this notice ", basis(d.status_basis || "DATA")),
      h("dt", null, "User named"), h("dd", null, d.save.user_who ? h("a", { href: "#/person/" + d.save.user }, d.save.user_who.owner ? "Owner" : d.save.user_who.name) : (d.save.user || "")),
      h("dt", null, "Item counts"), h("dd", { class: "mono" }, (d.save.counts || []).map(c => `type ${c.type}: ${c.count}`).join(" · "), " ", basis("INFER")),
      h("dt", null, "Number (meaning unknown)"), h("dd", { class: "mono" }, String(d.save.number ?? ""))] : null,
    d.status_type === "MESSAGE_ERASE" ? [h("dt", null, "Notice"), h("dd", null, "Deleted a chat ", basis(d.status_basis || "DATA")),
      h("dt", null, "Who deleted"), h("dd", null, d.user_who ? h("a", { href: "#/person/" + d.user }, d.user_who.owner ? "Owner" : d.user_who.name) : (d.user || "")),
      h("dt", null, "Code (meaning unknown)"), h("dd", { class: "mono" }, String(d.value ?? ""))] : null,
    d.group_created ? [h("dt", null, "Notice"), h("dd", null, "Group chat created ", basis(d.status_basis || "DATA")),
      h("dt", null, "Created by"), h("dd", null, d.group_created.creator_who ? h("a", { href: "#/person/" + d.group_created.creator }, d.group_created.creator_who.name) : ""),
      h("dt", null, `Members listed (${(d.group_created.members || []).length})`), h("dd", null, h("div", { class: "users" }, (d.group_created.members_who || []).map((w, i) => h("a", { class: "chip", href: "#/person/" + d.group_created.members[i] }, w.owner ? "Owner" : w.name))))] : null,
    Object.entries(d).filter(([k]) => /^status_|^streak|changed_by|durations/.test(k) || (/^user$|^value$/.test(k) && d.status_type !== "MESSAGE_ERASE")).map(([k, v]) => [h("dt", null, k), h("dd", { class: "mono" }, JSON.stringify(v))]))));
  if (d.captions || d.place_stickers || d.lenses) els.push(sec("On the snap", h("dl", { class: "kv" },
    d.captions ? [h("dt", null, "Caption"), h("dd", null, d.captions.map(c => h("div", null, c)), basis("DATA"))] : null,
    d.place_stickers ? [h("dt", null, "Place sticker"), h("dd", null, d.place_stickers.map(p => h("div", null, p.name, p.place_ref ? h("span", { class: "mono faint", style: "font-size:11px" }, "  ref " + p.place_ref) : null)), basis("DATA"))] : null,
    d.lenses ? [h("dt", null, "Lens"), h("dd", null, d.lenses.map(l => h("div", null, l.name ? l.name + " " : "", h("span", { class: "mono faint" }, "ID " + l.id))), basis("DATA"))] : null),
    h("p", { class: "faint", style: "font-size:11.5px;margin:8px 0 0" }, "Read from the snap's own message record, so it is available even when the picture is not. A place sticker is what the sender chose to show, not a measured position.")));
  if (d.category || d.title) els.push(sec("Notification item", h("dl", { class: "kv" }, ["category", "title", "body", "link"].filter(k => d[k]).map(k => [h("dt", null, k), h("dd", null, d[k])]))));
  if (d.strings && d.strings.length) els.push(sec("Payload strings", h("ul", { style: "margin:0;padding-left:18px;font-size:12.5px" }, d.strings.map(s => h("li", { style: "overflow-wrap:anywhere" }, s)))));
  for (const md of m.media || []) {
    els.push(sec("Media " + (md.idx + 1), h("dl", { class: "kv" },
      h("dt", null, "Media ID"), h("dd", { class: "mono" }, md.media_id || "—"),
      md.url ? [h("dt", null, "CDN URL"), h("dd", { class: "mono", style: "font-size:11px" }, md.url)] : null,
      md.width ? [h("dt", null, "Size in the message"), h("dd", null, md.width + " × " + md.height, sizeNote(m, md))] : null,
      md.key_b64 ? [h("dt", null, "AES key"), h("dd", null, h("span", { class: "mono secret", title: "Click to reveal", onclick: e => e.currentTarget.classList.toggle("shown") }, md.key_b64))] : null,
      md.iv_b64 ? [h("dt", null, "IV"), h("dd", null, h("span", { class: "mono secret", onclick: e => e.currentTarget.classList.toggle("shown") }, md.iv_b64))] : null,
      h("dt", null, "On device"), h("dd", null, md.file_relpath ? [h("a", { href: fileUrl(md.file_relpath), target: "_blank", rel: "noopener" }, md.file_relpath.split("/").pop()), " ", h("span", { class: "chip" }, md.file_type || ""),
        h("div", { class: "mono faint", style: "font-size:11px" }, "sha256 " + (md.file_sha256 || "")), md.link_basis ? h("div", { class: "faint", style: "font-size:11.5px" }, "Linked via " + md.link_basis) : null] : h("span", { class: "faint" }, "not cached")),
      h("dt", null, "Snapchat server"), h("dd", null, serverRecord(md, m)))));
  }
  const provSecs = [fold("Source and identifiers", false, provLine(m.source), h("dl", { class: "kv", style: "margin-top:8px" },
    h("dt", null, "Conversation"), h("dd", { class: "mono" }, m.conv_id), h("dt", null, "Client msg ID"), h("dd", { class: "mono" }, m.client_message_id),
    h("dt", null, "Server msg ID"), h("dd", { class: "mono" }, m.server_message_id ?? "—"), h("dt", null, "Blob size"), h("dd", null, fmtN(m.raw_size) + " bytes")))];
  if (m.versions && m.versions.length) provSecs.push(sec("Other stored versions", h("ul", { style: "margin:0;padding-left:18px;font-size:12.5px" }, m.versions.map(v => h("li", null, h("strong", null, v.recovery_status), " · ", v.origin, " · ", v.text || "(no text)", provLine(v.source))))));
  const tail = [fold("Decoded message structure (protobuf)", false, h("div", { class: "tree" }, pbTree(m.protobuf || []))),
    fold("Raw bytes (first 4 KB)", false, h("div", { class: "hex" }, (m.raw_hex || "").replace(/(.{2})/g, "$1 ").trim()))];
  tail.unshift(...provSecs);
  const dh = drawer.firstChild;
  if (m.recovery_status !== "live") dh.insertBefore(h("span", { class: "stamp" }, m.recovery_status === "earlier-version" ? "EARLIER VERSION" : "RECOVERED"), dh.firstChild);
  dh.insertBefore(provBtn(m.source, "Trace"), dh.lastChild);
  drawer.replaceChildren(dh, ...els, tagSec, ...tail);
  const hd = dh.querySelector("h3"); hd.tabIndex = -1; hd.focus({ preventScroll: true });
}
function pbTree(nodes) {
  return nodes.map(n => {
    if (n.t === "message") return h("details", { open: n.c && n.c.length < 6 }, h("summary", null, h("span", { class: "f" }, n.n), ` { ${n.c.length} }`), pbTree(n.c));
    let v;
    if (n.t === "string") v = h("span", { class: "s" }, JSON.stringify(n.v));
    else if (n.t === "bytes") v = h("span", { class: "h" }, (n.uuid ? "uuid " + n.uuid : "0x" + n.hex) + (n.truncated ? "…" : ""), ` (${n.len} B)`);
    else v = h("span", null, String(n.v), n.hint === "epoch-ms?" ? h("span", { class: "faint" }, "  ← " + isoTs(n.v)) : null, n.double !== undefined ? h("span", { class: "faint" }, "  double " + n.double) : null);
    return h("div", { class: "leaf" }, h("span", { class: "f" }, n.n), ": ", v);
  });
}

// ------------------------------------------------------------------ people: see features.js (vPeople, vPerson)
function personSheet(uid) { location.hash = "#/person/" + encodeURIComponent(uid); }
function kvTable(obj) {
  const rows = Object.entries(obj || {}).filter(([, v]) => v !== null && v !== "" && v !== undefined);
  return h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("tbody", null, rows.map(([k, v]) => h("tr", null, h("td", { class: "mono", style: "width:40%" }, k), h("td", { class: "wrap" }, typeof v === "object" ? JSON.stringify(v) : String(v)))))));
}
function streakRestoreSheet(sh) {
  const goTo = id => { CHAT.msg = id; route(); };
  sheet("Streak restores", h("p", { class: "faint", style: "margin-top:0" }, sh.note, " A restore shows in the numbers instead: the streak ended at one length and later ran, or ended again, at a length a new streak could not have reached in the time since. Snapchat allows a restore only within 48 hours of the end, which bounds when it happened."),
    ...sh.restores.map(r => h("div", { class: "panel", style: "margin:10px 0;padding:12px 14px" },
      h("dl", { class: "kv" },
        h("dt", null, "Streak ended"), h("dd", null, `${fmtN(r.lost_count)} days · ${fmtTs(r.lost_at)}`, " ", basis("DATA")),
        h("dt", null, r.later_kind === "ended again" ? "Ended again" : "Running now"), h("dd", null, `${fmtN(r.later_count)} days · ${fmtTs(r.later_at)}`, " ", basis("DATA")),
        h("dt", null, "A new streak could be at most"), h("dd", null, `${fmtN(Math.floor(r.longest_new_streak))} days`),
        h("dt", null, "Restored"), h("dd", null, `between ${fmtTs(r.restored_from)} and ${fmtTs(r.restored_by)}`, " ", basis("INFER")),
        h("dt", null, "Restored by"), h("dd", null, "Not stored on the phone")),
      h("p", { style: "margin:8px 0 0;font-size:13px" }, r.why),
      h("div", { style: "display:flex;gap:8px;margin-top:8px" }, r.message_ids.map((id, i) => h("button", { class: "btn sm", onclick: () => goTo(id) },
        i === 0 ? "Show the \u201cended\u201d line" : "Show the later \u201cended\u201d line"))))),
    h("p", { class: "faint" }, "Source: ", h("span", { class: "mono" }, sh.source)));
}
function sheet(title, ...kids) { return sheetLayer(title, false, ...kids); }
function sheetLayer(title, top, ...kids) {
  // one base sheet at a time; a "top" sheet (provenance) stacks over it and returns to it when closed
  document.querySelectorAll(top ? ".sheet.over" : ".sheet").forEach(x => x.remove());
  const opener = document.activeElement;
  const s = h("aside", { class: "sheet" + (top ? " over" : ""), role: "complementary", "aria-label": title, tabindex: -1 },
    h("div", { class: "dh" }, h("h3", null, title), h("button", { class: "iconbtn", "aria-label": "Close", onclick: () => { s.remove(); opener && opener.focus && opener.focus(); } }, icon("x"))), h("div", { class: "body" }, ...kids));
  $("#main").append(s);
  s.focus({ preventScroll: true });
  return s;
}

// ------------------------------------------------------------------ media
let MEDIA = { area: "", type: "", linked: "", q: "", context: "", from: "", to: "", appgfx: false };
async function vMedia() {
  const query = offset => ({ area: MEDIA.area, type: MEDIA.type, context: MEDIA.context, linked: MEDIA.linked, shared: MEDIA.shared || "", q: MEDIA.q || "", offset, limit: portion(offset),
    hide_app: MEDIA.appgfx || MEDIA.area || MEDIA.context ? "" : "1",
    from: MEDIA.from ? dayStartMs(MEDIA.from) : "", to: MEDIA.to ? dayEndMs(MEDIA.to) : "" });
  const d = await api("/api/media", query(0));
  const sel = (name, label, facet) => h("select", { class: "field", "aria-label": label, onchange: e => { MEDIA[name] = e.target.value; route(); } },
    h("option", { value: "" }, "All " + label.toLowerCase()), facet.map(f => h("option", { value: f.v || "", selected: MEDIA[name] === f.v }, `${f.v || "—"} (${fmtN(f.n)})`)));
  const KINDS = [["", "All"], ["jpeg", "Photos"], ["mp4", "Videos"]];
  const tile = it => {
    const isImg = ["jpeg", "png", "webp", "gif", "heic"].includes(it.type);
    const isVid = it.type === "mp4";
    return h("div", { class: "tile", role: "button", tabindex: 0, onclick: () => mediaSheet(it) },
      h("div", { class: "im" }, isImg ? h("img", { src: thumbUrl(it.relpath), loading: "lazy", alt: "" }) : isVid ? videoPoster(fileUrl(it.relpath)) : icon("file", "i"),
        it.message_id ? h("span", { class: "imbadge" + (it.recovery_status && it.recovery_status !== "live" ? " rec" : "") }, it.recovery_status && it.recovery_status !== "live" ? "recovered" : "in chat") : null,
        it.shared_in ? h("span", { class: "imbadge shared", title: `The same media item is in ${it.shared_in} conversations` }, icon("share"), it.shared_in) : null),
      h("div", { class: "cap" }, h("div", { style: "font-weight:600" }, it.sender ? it.sender.name : (it.context || it.area || it.type)),
        h("div", { class: "faint" }, it.msg_ts ? fmtTs(it.msg_ts, false) : (it.first_seen_ts ? "cached " + fmtTs(it.first_seen_ts, false) : it.type + " · " + fmtBytes(it.size)))));
  };
  const items = d.items.slice();
  const grid = h("div", { class: "grid" }, items.map(tile));
  const more = autoMore({ total: d.total, noun: "files", count: () => items.length, load: async () => { const n = await api("/api/media", query(items.length)); items.push(...n.items); grid.append(...n.items.map(tile)); return n.items.length; } });
  const active = !!(MEDIA.area || MEDIA.type || MEDIA.context || MEDIA.linked || MEDIA.shared || MEDIA.q || MEDIA.from || MEDIA.to);
  return page(head("Media", "Every image, video and audio file found on the device, attributed to the chat message, story, memory or cache context it belongs to."),
    h("div", { class: "facets" }, segControl(KINDS, KINDS.some(k => k[0] === MEDIA.type) ? MEDIA.type : "", v => { MEDIA.type = v; route(); }, "Kind of media"),
      sel("area", "Locations", d.facets.area), sel("type", "Types", d.facets.type), sel("context", "Contexts", d.facets.context),
      dateRange({ value: { from: MEDIA.from, to: MEDIA.to }, onchange: v => { MEDIA.from = v.from; MEDIA.to = v.to; route(); } }),
      toggleChip("Linked to a message", MEDIA.linked === "1", v => { MEDIA.linked = v ? "1" : ""; route(); }),
      toggleChip("Sent to several chats", MEDIA.shared === "1", v => { MEDIA.shared = v ? "1" : ""; route(); }, "The same media item went to more than one conversation"),
      toggleChip("Lens icons and app graphics", MEDIA.appgfx, v => { MEDIA.appgfx = v; route(); }, "Off: lens icons, lens archives and the app's own interface graphics are left out. Choosing a location or context shows everything in it."),
      searchBox(MEDIA.q, v => { MEDIA.q = v; route(); }, "Find by file name or key", 220),
      clearFilters(active, () => { Object.assign(MEDIA, { area: "", type: "", context: "", linked: "", shared: "", q: "", from: "", to: "" }); route(); }),
      h("span", { class: "fcount" }, `${fmtN(d.total)} files`)),
    d.items.length ? [grid, more] : h("div", { class: "empty-state" }, h("h3", null, "No media matches these filters"), "Clear a filter to widen the result."));
}
function mediaSheet(it) {
  const isImg = ["jpeg", "png", "webp", "gif", "heic"].includes(it.type), isVid = it.type === "mp4";
  const viewer = h("div", { class: "viewer" }, isImg ? h("img", { src: fileUrl(it.relpath), alt: "Media file " + it.relpath }) : isVid ? videoBox(fileUrl(it.relpath), it.relpath.split("/").pop()) : h("div", { style: "color:#aaa;padding:30px" }, "No preview for type " + it.type));
  const verify = h("button", { class: "btn", onclick: async e => { const r = await api("/api/verify_file", { rel: it.relpath }); e.currentTarget.replaceWith(verifyBlock(r)); } }, icon("shield"), "Re-verify hash");
  sheet(it.relpath.split("/").pop(), viewer,
    h("dl", { class: "kv" }, h("dt", null, "Path"), h("dd", { class: "mono" }, it.relpath), h("dt", null, "Type / size"), h("dd", null, it.type + " · " + fmtBytes(it.size)),
      h("dt", null, "SHA-256"), h("dd", { class: "mono" }, it.sha256), h("dt", null, "Area"), h("dd", null, it.area || "—"),
      it.context ? [h("dt", null, "Cache context"), h("dd", null, it.context)] : null,
      it.external_key ? [h("dt", null, "External key"), h("dd", { class: "mono", style: "font-size:11px" }, it.external_key)] : null,
      it.linked_kind ? [h("dt", null, "Linked to"), h("dd", null, it.linked_kind, " ", h("span", { class: "mono" }, it.linked_id || ""))] : null,
      it.message_id ? [h("dt", null, "Message"), h("dd", null, h("a", { href: "#/chats/" + it.conv_id, onclick: () => { CHAT.msg = it.message_id; } }, "Open in conversation"), it.sender ? " · from " + it.sender.name : "", it.msg_ts ? " · " + fmtTs(it.msg_ts) : "")] : null,
      it.first_seen_ts ? [h("dt", null, "Cached at"), h("dd", null, fmtTs(it.first_seen_ts))] : null,
      it.last_read_ts ? [h("dt", null, "Last read"), h("dd", null, fmtTs(it.last_read_ts))] : null,
      it.fragment ? [h("dt", null, "Fragment"), h("dd", null, "Byte-range fragment of a larger download")] : null),
    h("div", { style: "display:flex;gap:8px;flex-wrap:wrap" }, verify, h("a", { class: "btn", href: fileUrl(it.relpath) + "&dl=1" }, icon("download"), "Export copy"), provBtn(it.relpath, "File record")),
    it.source && it.source !== it.relpath ? provLine(it.source) : null,
    it.message_id ? shareBox({ rel: it.relpath }) : null);
}
// Where a media item went: every conversation that has a message carrying it, and what each recipient did with it.
function shareBox(query) {
  const box = h("section", { class: "sharebox" }, h("h4", { class: "lbl" }, "Shared with"), h("div", { class: "skel" }));
  api("/api/media_usage", query).then(d => {
    if (!d.uses.length) { box.replaceChildren(h("h4", { class: "lbl" }, "Shared with"), h("p", { class: "faint" }, "No message in the case carries this media item.")); return; }
    const sentBy = [...new Set(d.uses.map(u => u.sender && (u.sender.owner ? "the owner" : u.sender.name)))].filter(Boolean).join(", ");
    const rows = d.uses.map(u => h("tr", { class: "clickable", onclick: () => { CHAT.msg = u.id; location.hash = "#/chats/" + u.conv_id; document.querySelectorAll(".sheet").forEach(x => x.remove()); } },
      h("td", null, h("div", { style: "font-weight:600" }, u.conversation), (u.participants || []).length > 1 ? h("div", { class: "faint", style: "font-size:11.5px" }, u.participants.map(p => p.name).join(", ")) : null),
      h("td", { class: "nowrap" }, fmtTs(u.created_ts, false)),
      h("td", null, (u.read_ts || 0) > 0 ? h("span", null, "opened ", h("span", { class: "faint" }, fmtTs(u.read_ts, false)))
        : (u.recovery_status !== "live" || (u.sender && u.sender.owner) ? h("span", { class: "unopened-mark soft" }, "no open recorded") : h("span", { class: "unopened-mark" }, "not opened"))),
      h("td", null, u.is_saved ? h("span", { class: "chip" }, "saved" + (u.saved_by.length ? " by " + u.saved_by.map(w => w.owner ? "owner" : w.name).join(", ") : "")) : ""),
      h("td", null, u.recovery_status !== "live" ? h("span", { class: "stamp" }, "RECOVERED") : ""), h("td", null, provBtn(u.source))));
    box.replaceChildren(h("h4", { class: "lbl" }, `Shared with ${fmtN(d.conversations)} conversation${d.conversations === 1 ? "" : "s"}`),
      h("p", { style: "margin:0 0 8px;font-size:13px" }, `Sent by ${sentBy}` + (d.span_s ? `, over ${durShort(d.span_s)}` : " at the same moment") + `. Opened in ${fmtN(d.opened)}, saved in ${fmtN(d.saved)}` + (d.recovered ? `; ${fmtN(d.recovered)} of the records were recovered` : "") + ". ", basis("DATA"),
        h("span", { class: "faint", style: "font-size:12px;display:block" }, "Matched by the media ID stored in each message: the same upload, not a similar picture.")),
      h("div", { class: "tablewrap", style: "max-height:340px" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Conversation"), h("th", null, "Sent"), h("th", null, "Opened"), h("th", null, "Saved"), h("th", null, ""), h("th", null, ""))), h("tbody", null, rows))),
      h("button", { class: "btn sm", style: "margin-top:8px", onclick: () => exportCsv(["conversation", "sent_utc", "sender", "opened_utc", "saved", "saved_by", "state", "media_id", "source"],
        d.uses.map(u => ({ conversation: u.conversation, sent_utc: isoTs(u.created_ts), sender: u.sender?.name, opened_utc: (u.read_ts || 0) > 0 ? isoTs(u.read_ts) : "", saved: u.is_saved ? "yes" : "", saved_by: u.saved_by.map(w => w.name).join("; "), state: u.recovery_status, media_id: u.media_id, source: u.source })), "shared_" + (d.media_ids[0] || "media")) }, icon("download"), "CSV"));
  }).catch(e => box.replaceChildren(h("div", { class: "err" }, e.message)));
  return box;
}

// ------------------------------------------------------------------ memories / places (artifact-backed)
let MEM = { meo: false, loc: false, sent: false, fav: false, file: false, got: false, q: "", cc: "", from: "", to: "", focus: null };      // from, to: days, as in the date filter
function fmtInZone(ms, tz) {           // the time where the Memory was made, in the zone the app stored with it
  if (!ms || !tz) return null;
  try { return dateFmt("zoned", tz).format(new Date(ms)); }
  catch { return null; }
}
function sentChip(sent) {
  if (!sent || !sent.length) return "";
  const convs = [...new Map(sent.map(s => [s.conv_id, s])).values()];
  const row = x => h("tr", null, h("td", { class: "nowrap" }, fmtTs(x.ts)),
    h("td", null, h("a", { href: "#/chats/" + x.conv_id, onclick: () => { CHAT.msg = x.message_id; } }, x.conversation || "Open the chat")),
    h("td", null, x.recovery_status !== "live" ? h("span", { class: "stamp" }, "RECOVERED") : ""));
  const show = e => {
    e.stopPropagation();
    sheet("Sent as a snap",
      h("p", { class: "note" }, "Chat messages with the same capture time as this Memory, to the millisecond: the same capture, sent as a snap. ", basis("DATA")),
      h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Sent"), h("th", null, "Chat"), h("th", null, ""))), h("tbody", null, sent.map(row))));
  };
  return h("button", { class: "chip", title: "Chats this capture was sent to as a snap", onclick: show }, icon("share"), convs.length === 1 ? "1 chat" : `${fmtN(convs.length)} chats`);
}
async function vMemories() {
  const cat = await api("/api/artifacts");
  if (!cat.items.find(a => a.name === "memories")) return page(head("Memories", "Snaps the owner saved to Memories."), h("div", { class: "empty-state" }, h("h3", null, "No memories in this case"), "memories.db was not present or could not be parsed. See Evidence & integrity for the parser log."));
  const d = await api("/api/memories");
  const srv = d.server || { objects: 0, fetched: 0, gone: 0 }, srvLeft = srv.objects - srv.fetched - srv.gone;
  const got = r => (r.objects || []).some(o => o.role === "media" && o.status === "recovered");
  const q = MEM.q.trim().toLowerCase();
  const from = MEM.from ? dayStartMs(MEM.from) : null, to = MEM.to ? dayEndMs(MEM.to) : null;
  const keep = r => (!MEM.focus || r.snap_id === MEM.focus) && (!MEM.meo || r.my_eyes_only) && (!MEM.loc || r.place) && (!MEM.sent || r.sent.length)
    && (!MEM.fav || r.favorite) && (!MEM.file || (r.files || []).length) && (!MEM.got || got(r))
    && (!MEM.cc || (r.place && r.place.cc === MEM.cc)) && (from === null || r.captured_ts >= from) && (to === null || r.captured_ts <= to)
    && (!q || [r.place && r.place.label, r.time_zone, r.type, r.device && r.device.app, r.device && r.device.model,
      r.latitude != null ? `${r.latitude}, ${r.longitude}` : ""].some(v => String(v || "").toLowerCase().includes(q)));
  const rows = d.rows.filter(keep);
  // in the vault now: a snap moved into it leaves its original row behind, marked deleted, which is not an item
  const meoN = d.rows.filter(r => r.my_eyes_only && !r.marked_deleted).length, locN = d.rows.filter(r => r.place).length;
  const favN = d.rows.filter(r => r.favorite).length, fileN = d.rows.filter(r => (r.files || []).length).length, gotN = d.rows.filter(got).length;
  // How a Memory plays: a photo's stored viewing time (see memTimer); a video's length and whether it repeats.
  const memTime = r => r.media_type === 0 ? (memTimer(r) || { text: "" }).text
    : +r.duration > 0 ? (+r.duration).toFixed(1) + " s" + (r.no_limit ? ", loops" : "") : "";
  const memWhy = r => r.media_type === 0 ? (memTimer(r) || {}).why || null : null;
  const away = (d.away && d.away.periods) || [];
  const awayBox = away.length ? h("section", { class: "awaybox" },
    h("h2", null, "Time away from home"),
    h("p", { class: "faint" }, `Home is taken as ${d.away.home_name}, where most of the owner's own located records are. Each period is a run of the owner's own records (Memories, own captures, the phone's positions) outside it; snaps other people sent are not used. Place names come from the offline GeoNames list. `, basis("INFER")),
    h("div", { class: "tablewrap" }, h("table", { class: "t" },
      h("thead", null, h("tr", null, h("th", null, "Period"), h("th", { class: "num" }, "Days"), h("th", null, "Countries"), h("th", null, "Places"), h("th", null, "Time zones"), h("th", { class: "num" }, "Records"), h("th", null, ""))),
      h("tbody", null, away.map(p => h("tr", null,
        h("td", { class: "nowrap" }, fmtTs(p.start, false), " – ", fmtTs(p.end, false)),
        h("td", { class: "num" }, fmtN(p.days)),
        h("td", null, p.countries.map(c => c.name).join(", ")),
        h("td", null, p.places.slice(0, 4).map(x => x.label.replace(/^near /, "")).join("; ")),
        h("td", { class: "faint" }, p.time_zones.join(", ")),
        h("td", { class: "num" }, fmtN(p.records)),
        h("td", null, h("button", { class: "btn", onclick: () => { MEM.from = msToDayKey(p.start); MEM.to = msToDayKey(p.end); route(); } }, "Show these Memories")))))))) : null;
  const toggle = (k, label, title) => toggleChip(label, MEM[k], v => { MEM[k] = v; route(); }, title);
  const ccSel = h("select", { class: "field", "aria-label": "Country", onchange: e => { MEM.cc = e.target.value; route(); } },
    h("option", { value: "" }, "All countries"), (d.countries || []).map(c => h("option", { value: c.cc, selected: MEM.cc === c.cc }, `${c.name} (${fmtN(c.count)})`)));
  const filters = h("div", { class: "facets" },
    searchBox(MEM.q, v => { MEM.q = v; route(); }, "Place, coordinates, time zone, app", 240), ccSel,
    dateRange({ value: { from: MEM.from, to: MEM.to }, onchange: v => { MEM.from = v.from; MEM.to = v.to; route(); } }),
    toggle("sent", "Also sent as a snap", "Memories whose capture was also sent in a chat"), toggle("loc", "With a place"), toggle("meo", "My Eyes Only"),
    favN ? toggle("fav", `Favourites (${fmtN(favN)})`, "Memories the account holder marked as a favourite (memories_snap.is_favorite)") : null,
    fileN ? toggle("file", `File on the device (${fmtN(fileN)})`, "Memories whose picture or video is cached on the phone") : null,
    gotN ? toggle("got", `Fetched from the servers (${fmtN(gotN)})`, "Memories whose photo or video was fetched from Snapchat's servers and decrypted") : null,
    MEM.focus ? h("button", { class: "chip accent", onclick: () => { MEM.focus = null; route(); } }, "One Memory shown · show all ", icon("x")) : null,
    clearFilters(!!(MEM.q || MEM.cc || MEM.from || MEM.to || MEM.sent || MEM.loc || MEM.meo || MEM.fav || MEM.file || MEM.got), () => { Object.assign(MEM, { q: "", cc: "", from: "", to: "", sent: false, loc: false, meo: false, fav: false, file: false, got: false, focus: null }); route(); }),
    h("span", { class: "faint", style: "margin-left:auto" }, `${fmtN(rows.length)} of ${fmtN(d.total)}`),
    h("a", { class: "btn", href: "#/artifacts/memories" }, icon("stack"), "Open as table"));
  const tr = r => {
    const local = fmtInZone(r.captured_ts, r.time_zone);
    return h("tr", { class: "clickable" + (MEM.focus === r.snap_id ? " focus" : ""), onclick: () => sheet("Memory record", provLine(r.source), kvTable({
        "Captured (UTC)": fmtTs(r.captured_ts), "Captured (local)": local ? `${local} · ${r.time_zone}` : "", "Saved to Memories": r.saved_ts ? fmtTs(+r.saved_ts) : "",
        "Type": r.type, [r.media_type === 0 ? "Viewing time" : "Length"]: memTime(r), "Size": r.width ? `${r.width}×${r.height}` : "",
        "Place": r.place ? (r.place.label || "") : "", "Coordinates": r.latitude ? `${r.latitude}, ${r.longitude}` : "",
        "App that wrote the record": r.device ? `Snapchat ${r.device.app} · Android ${r.device.android} · ${r.device.model}` : "",
        "My Eyes Only": r.my_eyes_only ? "Yes" : "No", "Favourite": r.favorite ? "Yes" : "", "Marked deleted": r.marked_deleted ? "Yes (the app keeps the row of a snap moved to My Eyes Only)" : "",
        "From the camera roll": r.camera_roll ? "Has a camera-roll id" : "", "Snap ID": r.snap_id || "" }),
        r.sent.length ? h("p", null, sentChip(r.sent), " Same capture sent as a snap") : null,
        (r.objects || []).length ? storedObjects(r.objects) : h("p", { class: "faint" }, "The record holds no server address for this Memory."),
        (p => p ? h("img", { class: "vfull", src: serverThumbUrl(p.path), alt: "This Memory, fetched from the servers and decrypted" }) : null)(fetchedPicture(r.objects)),
        (r.files || []).map(f => h("div", { class: "memfile" }, f.type === "mp4" ? videoThumb(fileUrl(f.relpath), f.relpath.split("/").pop()) : h("img", { src: thumbUrl(f.relpath), alt: "The file cached on the phone for this Memory", loading: "lazy" }),
          h("div", null, h("div", null, "Cached on the phone ", basis(f.basis)), h("div", { class: "faint", style: "font-size:12px" }, f.how), h("div", { class: "mono faint", style: "font-size:11px;overflow-wrap:anywhere" }, f.relpath), provBtn(f.relpath, "File record"))))) },
      h("td", { class: "nowrap" }, local ? h("span", { title: "Local time where it was made (" + r.time_zone + "); UTC " + fmtTs(r.captured_ts) }, local) : fmtTs(r.captured_ts),
        local ? h("div", { class: "faint", style: "font-size:11.5px" }, r.time_zone) : null),
      h("td", null, h("div", { class: "memtype" }, (r.files || []).length ? h("img", { class: "memthumb", src: thumbUrl(r.files[0].relpath), alt: "", loading: "lazy", title: "Cached on the phone" })
        : (p => p ? h("img", { class: "memthumb", src: serverThumbUrl(p.path), alt: "", loading: "lazy", title: "Fetched from the servers and decrypted" }) : null)(fetchedPicture(r.objects)), r.type || "")),
      h("td", { class: "num nowrap", title: memWhy(r) }, memTime(r)),
      h("td", null, r.place ? [r.place.label || h("span", { class: "faint" }, "no listed town nearby"), " ", basis("INFER"),
        h("div", { class: "coord" }, h("span", { class: "mono" }, `${(+r.latitude).toFixed(5)}, ${(+r.longitude).toFixed(5)}`), " ", basis("DATA"), " ",
          copyBtn(`${r.latitude}, ${r.longitude}`, "Copy coordinates"))]
        : h("span", { class: "faint", title: "The Memory record holds no coordinates (has_location is 0)" }, "no location stored")),
      h("td", null, sentChip(r.sent)),
      h("td", { class: "faint nowrap" }, r.device ? `Snapchat ${r.device.app}` : ""),
      h("td", null, h("div", { class: "sigs" }, r.my_eyes_only ? h("span", { class: "chip warn" }, "My Eyes Only") : null, r.favorite ? h("span", { class: "chip" }, "Favourite") : null,
        got(r) ? h("span", { class: "chip ok", title: "The photo or video was fetched from Snapchat's servers and decrypted with the key in this record" }, "server copy") : null,
        r.marked_deleted ? h("span", { class: "chip", title: "The record is marked deleted. The app does this to the original of a snap it copied into My Eyes Only: the copy is the item, this row is what was left behind." }, "original, marked deleted") : null)));
  };
  const table = h("div", { class: "tablewrap" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, h("th", null, "Captured"), h("th", null, "Type"), h("th", { class: "num", title: "A photo's stored viewing time; a video's length" }, "Timer / length"), h("th", null, "Place"), h("th", null, "Sent"), h("th", null, "App"), h("th", null, ""))),
    rows.length ? bodyOf(rows, tr, "Memories") : h("tbody", null, h("tr", null, h("td", { colspan: 7, class: "faint", style: "padding:18px" }, "No Memory matches these filters.")))));
  const files = await api("/api/media", { area: "Memories", limit: 240 });
  const mf = await api("/api/memory_files");
  const link = Object.fromEntries((mf.files || []).map(f => [f.relpath, f]));
  const belongs = it => {               // what a cached file belongs to, or why it has no record
    const f = link[it.relpath];
    if (!f) return h("div", { class: "faint" }, it.type + " · " + fmtBytes(it.size));
    if (f.state === "linked") return h("div", null, f.captured_ts ? "Memory of " + fmtTs(f.captured_ts, false) : "Linked to a Memory", " ", basis(f.basis));
    if (f.role !== "media") return h("div", { class: "faint" }, f.role + " · " + fmtBytes(it.size));
    return h("div", { class: "faint", title: f.how || "" }, f.state === "several" ? `fits ${f.candidates} Memories` : "no record fits");
  };
  const open = it => { const f = link[it.relpath]; if (f && f.state === "linked") { MEM.focus = f.snap_id; route(); } else mediaSheet(it); };
  const grid = h("div", { class: "grid" }, files.items.filter(it => ["jpeg", "png", "webp", "mp4"].includes(it.type)).map(it => h("div", { class: "tile", role: "button", tabindex: 0,
    title: (link[it.relpath] && link[it.relpath].how) || "", onclick: () => open(it), onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(it); } } },
    h("div", { class: "im" }, it.type !== "mp4" ? h("img", { src: thumbUrl(it.relpath), loading: "lazy", alt: "" }) : videoPoster(fileUrl(it.relpath))),
    h("div", { class: "cap" }, h("div", { style: "font-weight:600" }, it.relpath.split("/")[2].replace("memories_", "")), belongs(it)))));
  const fetchBtn = srvLeft > 0 ? h("button", { class: "btn", type: "button", onclick: async () => {
    if (await startFetch({ scope: "memories" }, `the ${fmtN(srvLeft)} stored object${srvLeft === 1 ? "" : "s"} of saved snaps that ${srvLeft === 1 ? "has" : "have"} not been fetched`)) onDownloaded(() => { if (location.hash.startsWith("#/memories")) route(); }); } },
    icon("cloud"), "Fetch from Snapchat's servers") : null;
  return page(head("Memories", `${fmtN(d.total)} saved snaps · ${fmtN(locN)} with a place · ${fmtN(d.sent_count)} also sent as snaps · ${fmtN(favN)} favourites · ${fmtN(meoN)} in My Eyes Only.`, fetchBtn),
    meoN ? h("p", { class: "holderline" }, icon("lock"), h("a", { href: "#/vault" }, `My Eyes Only: ${fmtN(meoN)} saved snap${meoN === 1 ? "" : "s"}, the vault record and its passcode`)) : null,
    srv.objects ? h("p", { class: "holderline" }, icon("cloud"), `Server copies: ${fmtN(srv.fetched)} of ${fmtN(srv.objects)} stored objects fetched and decrypted` + (srv.gone ? ` · ${fmtN(srv.gone)} no longer on the servers` : "") + (srvLeft > 0 ? ` · ${fmtN(srvLeft)} not asked for` : "") + ".") : null,
    awayBox, filters, table,
    h("h2", null, "Memories media on the device"),
    grid.children.length
      ? h("p", { class: "note" }, "Photos, videos, thumbnails and overlays of Memories that are cached on the phone. Snapchat names these files with an internal id that is not derived from any identifier of a record. ",
        mf.total ? `A media file is tied to its record by what the record stores: the size of the encrypted object on the server, the kind and the picture size. ${fmtN(mf.linked)} of ${fmtN(mf.total)} media files fit exactly one record` + (mf.confirmed ? `, ${fmtN(mf.confirmed)} confirmed by the SHA-256 of a copy fetched from the servers` : "") + `; ${fmtN(mf.several)} fit more than one and ${fmtN(mf.none)} fit none, and are not linked. ` : "",
        mf.total ? basis("INFER") : null)
      : h("p", { class: "faint" }, "No Memories photos or videos are cached on this device; Snapchat keeps Memories on its servers and caches only what was opened recently."),
    grid.children.length ? grid : null);
}
let PLC = { kind: "", open: new Set() };
function mapSharingBox(ms) {
  if (!ms || !ms.versions || !ms.versions.length) return null;
  const cur = ms.current;
  const who = w => h("a", { class: "chip", style: "margin:2px 4px 2px 0", href: "#/person/" + w.id }, w.name || w.id.slice(0, 8));
  const verRow = v => h("tr", null, h("td", { class: "nowrap" }, fmtTs(Date.parse(v.when))),
    h("td", null, v.ghost ? h("span", { class: "chip warn" }, "Ghost mode on", v.ghost_until ? " until " + fmtTs(Date.parse(v.ghost_until)) : "") : h("span", { class: "chip ok" }, "Visible")),
    h("td", null, v.audience === "CUSTOM" ? `${fmtN(v.allowed.length)} chosen friends` : v.audience === "BLACKLIST" ? `friends except ${fmtN(v.blocked.length)}` : (v.audience || "")),
    h("td", { class: "faint" }, v.state || ""), h("td", null, provBtn(v.source)));
  return h("section", { style: "margin:0 0 18px" },
    h("h2", null, "Snap Map sharing"),
    h("div", { class: "panel", style: "padding:14px 16px" },
      h("dl", { class: "kv" },
        h("dt", null, "Last setting"), h("dd", null, fmtTs(Date.parse(cur.when)), " ", basis("DATA")),
        h("dt", null, "Ghost mode"), h("dd", null, cur.ghost ? `On${cur.ghost_until ? " until " + fmtTs(Date.parse(cur.ghost_until)) : ""}` : "Off"),
        h("dt", null, "Who can see the owner"), h("dd", null, cur.audience === "CUSTOM" ? `${fmtN(cur.allowed.length)} chosen friends` : (cur.audience || "")),
        cur.allowed_who.length ? [h("dt", null, ""), h("dd", null, cur.allowed_who.map(who))] : null,
        ms.map_best_friends.length ? [h("dt", null, "Map best friends"), h("dd", null, ms.map_best_friends.slice(0, 12).map(b => h("a", { class: "chip", style: "margin:2px 4px 2px 0", href: "#/person/" + b.id }, `${b.rank}. ${b.who?.name || b.id.slice(0, 8)}`)), ms.map_best_friends.length > 12 ? ` and ${ms.map_best_friends.length - 12} more` : "")] : null),
      h("p", { class: "faint", style: "margin:10px 0 0;font-size:12.5px" }, ms.not_stored)),
    h("details", { style: "margin-top:10px" }, h("summary", null, `Settings history: ${fmtN(ms.versions.length)} versions`),
      h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Written"), h("th", null, "Ghost mode"), h("th", null, "Audience"), h("th", null, "Kept as"), h("th", null, ""))),
        h("tbody", null, [...ms.versions].reverse().map(verRow))))));
}
let LNK = { q: "", domain: "", who: "" };
async function vLinks() {
  const d = await api("/api/links");
  const intro = "Every web link sent in a chat, with who sent it, where and when. Snapchat fetches a link's preview card (title and picture) when the chat is open; the phone keeps only the link, so SnapInsight shows the link itself and never opens it.";
  if (!d.links.length) return page(head("Links", intro), h("div", { class: "empty-state" }, h("h3", null, "No links in this case"), h("p", null, "No chat message holds a web address.")));
  const people = [...new Map(d.links.map(l => [l.sender.id, l.sender])).values()].sort((a, b) => (a.name || "").localeCompare(b.name || ""));
  const grid = h("div", { class: "linkgrid" }), count = h("span", { class: "faint" });
  // one colour per site; dark enough that the white letter on it keeps 4.5 to 1 at every hue (yellow and green are the light ones)
  const tile = dom => { let x = 0; for (const c of dom) x = (x * 31 + c.charCodeAt(0)) % 360; return `hsl(${x} 45% 30%)`; };
  const card = l => h("article", { class: "linkcard" + (l.recovery_status !== "live" ? " recovered" : "") },
    h("div", { class: "lc-top" }, h("span", { class: "lc-tile", style: "background:" + tile(l.domain || "?") }, (l.domain || "?").slice(0, 1).toUpperCase()),
      h("div", { class: "lc-site" }, h("b", null, l.domain || "link"), h("div", { class: "faint" }, fmtTs(l.ts))),
      l.recovery_status !== "live" ? h("span", { class: "stamp" }, "RECOVERED") : null),
    h("div", { class: "lc-url mono" }, l.url),
    l.text && l.text.trim() !== l.url ? h("div", { class: "lc-text" }, l.text) : null,
    h("div", { class: "lc-foot" },
      l.sender.id ? h("a", { class: "chip", href: "#/person/" + l.sender.id }, l.sender.owner ? "Owner" : l.sender.name) : h("span", { class: "chip" }, l.sender.name),
      h("a", { class: "faint", href: "#/chats/" + l.conv_id, onclick: () => { CHAT.msg = l.message_id; } }, "in " + (l.conversation || "the chat")),
      h("span", { style: "flex:1" }),
      h("button", { class: "iconbtn", title: "Copy the link", "aria-label": "Copy the link", onclick: () => copyText(l.url, "Link copied") }, icon("copy")),
      provBtn(l.source)));
  const draw = () => {
    const q = LNK.q.toLowerCase();
    const shown = d.links.filter(l => (!LNK.domain || l.domain === LNK.domain) && (!LNK.who || l.sender.id === LNK.who)
      && (!q || l.url.toLowerCase().includes(q) || (l.text || "").toLowerCase().includes(q)));
    grid.replaceChildren(...shown.map(card));
    count.textContent = shown.length === d.links.length ? `${fmtN(d.links.length)} links` : `${fmtN(shown.length)} of ${fmtN(d.links.length)} links`;
  };
  const search = h("input", { class: "field", type: "search", placeholder: "Find in links", "aria-label": "Find in links", value: LNK.q, oninput: e => { LNK.q = e.target.value; draw(); } });
  const who = h("select", { class: "field", "aria-label": "Sent by", onchange: e => { LNK.who = e.target.value; draw(); } }, h("option", { value: "" }, "Anyone"),
    people.map(p => h("option", { value: p.id, selected: LNK.who === p.id }, p.owner ? "Owner" : p.name)));
  const sites = h("div", { class: "chips", role: "group", "aria-label": "Site" },
    [{ domain: "", n: d.links.length }, ...d.domains].map(x => h("button", { type: "button", class: "chip" + (LNK.domain === x.domain ? " accent" : ""), "aria-pressed": String(LNK.domain === x.domain),
      onclick: () => { LNK.domain = x.domain; route(); } }, `${x.domain || "All sites"} · ${x.n}`)));
  draw();
  return page(head("Links", intro, search, who), h("div", { style: "display:flex;align-items:center;gap:12px;margin:0 0 12px;flex-wrap:wrap" }, sites, count), grid);
}
async function vMap() {
  const [d, ms] = await Promise.all([api("/api/locations"), api("/api/map_sharing").catch(() => null)]);
  const intro = "Every coordinate found in the extraction, grouped into places (points within about 200 m). A place opened on Snap Map names the places around it; otherwise the nearest town in the offline GeoNames list does, marked as an inference. SnapInsight draws no map and contacts no map server: export KML to see the places in Google Earth or Google Maps.";
  if (!d.items.length) return page(head("Places", intro), h("div", { class: "empty-state" }, h("h3", null, "No coordinates in this case"), h("p", null, "No database or file of this extraction holds a latitude and longitude.")));
  const byId = new Map(d.items.map(p => [p.id, p]));
  const save = async fmt => {
    try {
      const r = await api("/api/locations_export", { fmt });
      const a = h("a", { href: URL.createObjectURL(new Blob([r.text], { type: r.mime })), download: r.filename });
      document.body.append(a); a.click(); a.remove(); toast("Saved " + r.filename);
    } catch (e) { toast("Not saved: " + e.message); }
  };
  const exportMenu = menuButton("Export", "download", [
    { label: "KML for Google Earth or Google Maps", sub: "every place and point, with times and sources", onclick: () => save("kml") },
    { label: "GeoJSON", sub: "for QGIS and other mapping tools", onclick: () => save("geojson") },
    { label: "CSV", sub: "one row per point", onclick: () => save("csv") }], "Export the places to open them on a map");
  const kindSel = h("select", { class: "field", "aria-label": "Show places with this kind of point", onchange: e => { PLC.kind = e.target.value; draw(); } },
    h("option", { value: "" }, `All kinds (${fmtN(d.total)})`), d.kinds.map(k => h("option", { value: k.kind, selected: PLC.kind === k.kind }, `${k.kind} (${fmtN(k.n)})`)));
  const named = d.places.filter(p => p.name).length;
  const facts = h("p", { style: "margin:0 0 12px;font-size:14px" }, h("b", null, fmtN(d.total)), " coordinates in ", h("b", null, fmtN(d.places.length)), " places",
    named ? [" · ", h("b", null, fmtN(named)), " named"] : "");
  const coord = p => h("span", { class: "nowrap" }, h("span", { class: "mono" }, `${(+p.lat).toFixed(5)}, ${(+p.lon).toFixed(5)}`), " ",
    h("button", { class: "iconbtn", title: "Copy the coordinates", "aria-label": "Copy the coordinates", onclick: e => { e.stopPropagation(); copyText(`${(+p.lat).toFixed(6)}, ${(+p.lon).toFixed(6)}`, "Coordinates copied"); } }, icon("copy")));
  const tb = h("tbody", { "data-noun": "places" });
  const placeRows = pl => {                             // a place, followed by its points while it is open
    const open = PLC.open.has(pl.id);
    const row = h("tr", { class: "clickable" + (open ? " sel" : ""), tabindex: 0, "aria-expanded": String(open),
      onclick: () => {                                  // opens where it stands; the rest of the table stays as it is
        open ? PLC.open.delete(pl.id) : PLC.open.add(pl.id);
        const held = document.activeElement === row, fresh = placeRows(pl);
        if (open) row.nextElementSibling.remove();
        row.replaceWith(...fresh); if (held) fresh[0].focus({ preventScroll: true });
      },
      onkeydown: e => { if (e.key === "Enter") row.click(); } },
      h("td", null, pl.name ? [h("b", null, pl.name), " ", h("span", { title: "Named from " + pl.name_from }, basis(pl.name_basis))]
        : h("span", { class: "faint" }, `Place ${pl.id}`),
        pl.area && !(pl.name || "").includes(pl.area) ? h("div", { class: "faint", style: "font-size:11.5px" }, "Snap Map area: " + pl.area) : null),
      h("td", null, coord(pl)),
      h("td", { class: "num" }, fmtN(pl.n)),
      h("td", null, Object.entries(pl.kinds).sort((a, b) => b[1] - a[1]).map(([k, n]) => h("span", { class: "chip", style: "margin:1px 4px 1px 0" }, `${k} ${n}`))),
      h("td", { class: "nowrap" }, pl.first_ts ? fmtTs(pl.first_ts) : "—"),
      h("td", { class: "nowrap" }, pl.last_ts && pl.last_ts !== pl.first_ts ? fmtTs(pl.last_ts) : ""));
    if (!open) return [row];
    const pts = pl.point_ids.map(id => byId.get(id)).filter(Boolean).sort((a, b) => (b.ts || 0) - (a.ts || 0));
    return [row, h("tr", { class: "sub" }, h("td", { colspan: 6 }, h("table", { class: "t inner" },
      h("colgroup", null, ["21%", "29%", "22%", "8%", "11%", "9%"].map(w => h("col", { style: "width:" + w }))),
      h("thead", null, h("tr", null, ["Time", "What", "Coordinates", "Accuracy", "Confidence", ""].map(x => h("th", null, x)))),
      h("tbody", null, pts.slice(0, 300).map(p => h("tr", null, h("td", null, p.ts ? fmtTs(p.ts) : "no time"),
        h("td", null, p.kind, p.label ? h("div", { class: "faint", style: "font-size:11.5px" }, p.label) : null), h("td", null, coord(p)),
        h("td", { class: "num" }, p.accuracy ? `${Math.round(p.accuracy)} m` : ""), h("td", null, p.confidence || ""), h("td", null, provBtn(p.source))))),
      pts.length > 300 ? h("caption", { style: "caption-side:bottom" }, `${fmtN(pts.length - 300)} more points: export to see them all`) : null)))];
  };
  const draw = () => fillRows(tb, d.places.filter(pl => !PLC.kind || pl.kinds[PLC.kind]), placeRows);
  draw();
  const tog = d.together || [];
  const pointRow = p => h("tr", null, h("td", { class: "nowrap" }, fmtTs(p.ts)), h("td", null, p.kind), h("td", null, p.label || ""), h("td", null, coord(p)), h("td", null, provBtn(p.source, "Trace")));
  const showPoints = g => sheet("Together", h("p", { class: "faint" }, g.why),
    h("table", { class: "t" }, h("tbody", null, g.point_ids.map(id => byId.get(id)).filter(Boolean).map(pointRow))));
  const personChipT = p => p.who === "owner" ? h("span", { class: "chip accent", style: "margin:1px 4px 1px 0" }, `Owner · ${p.points}`)
    : h("a", { class: "chip", style: "margin:1px 4px 1px 0", href: "#/person/" + p.who }, `${p.person?.name || p.who.slice(0, 8)} · ${p.points}`);
  const togRow = g => h("tr", null,
    h("td", { class: "nowrap" }, fmtTs(g.start), g.end !== g.start ? h("div", { class: "faint", style: "font-size:11.5px" }, "to " + fmtTs(g.end)) : null),
    h("td", null, g.place || `${(+g.lat).toFixed(5)}, ${(+g.lon).toFixed(5)}`, g.via ? h("div", { class: "faint", style: "font-size:11.5px" }, "by venue label") : null),
    h("td", null, g.people.map(personChipT)),
    h("td", { class: "num" }, fmtN(g.point_ids.length)),
    h("td", null, basis("INFER"), " ", h("button", { class: "btn sm", onclick: () => showPoints(g) }, "Points")));
  const togHead = h("tr", null, h("th", null, "When"), h("th", null, "Where"), h("th", null, "Who"), h("th", { class: "num" }, "Points"), h("th", null, ""));
  const togBox = h("section", { style: "margin:0 0 18px" },
    h("h2", null, "Together ", h("span", { class: "faint", style: "font-weight:500;font-size:14px" }, tog.length ? `${fmtN(tog.length)} time${tog.length === 1 ? "" : "s"} two or more people were at one place` : "")),
    tog.length ? h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, togHead), h("tbody", null, tog.map(togRow))))
      : h("p", { class: "faint", style: "margin:0" }, "No two people's positions fall in one place within three hours of each other. Positions here are where the owner's phone captured a picture and where each sender took the snaps they sent."));
  const venues = d.venues || [];
  const venueRow = g => h("tr", null,
    h("td", null, h("b", null, g.name), " ", basis("DATA"), g.area ? h("div", { class: "faint", style: "font-size:11.5px" }, "≈ " + g.area, " ", basis("INFER")) : null),
    h("td", null, g.people.map(p => p.who === "owner" ? h("span", { class: "chip accent", style: "margin:1px 4px 1px 0" }, `Owner · ${p.snaps}`)
      : h("a", { class: "chip", style: "margin:1px 4px 1px 0", href: "#/person/" + p.who }, `${p.person?.name || p.who.slice(0, 8)} · ${p.snaps}`))),
    h("td", { class: "num" }, fmtN(g.visits)), h("td", { class: "nowrap" }, fmtTs(g.first)), h("td", { class: "nowrap" }, g.last !== g.first ? fmtTs(g.last) : ""));
  const venueBox = venues.length ? h("section", { style: "margin:0 0 18px" },
    h("h2", null, "Venues on snaps ", h("span", { class: "faint", style: "font-weight:500;font-size:14px" }, `${fmtN(venues.length)} venues named by filters and stickers`)),
    h("p", { class: "faint", style: "margin:0 0 8px;font-size:13px" }, "A venue filter or place sticker is stored with the snap. Snapchat offers a venue's label to people at the venue, so it places the sender there when they made the snap. A snap sent to several chats at once counts as one visit."),
    h("div", { class: "tablewrap", style: "max-height:420px" }, h("table", { class: "t" },
      h("thead", null, h("tr", null, h("th", null, "Venue"), h("th", null, "Who (visits)"), h("th", { class: "num" }, "Visits"), h("th", null, "First"), h("th", null, "Last"))),
      bodyOf(venues, venueRow)))) : null;
  return page(head("Places", intro, kindSel, exportMenu), facts, mapSharingBox(ms), togBox, venueBox,
    h("div", { class: "tablewrap" }, h("table", { class: "t places" }, h("thead", null, h("tr", null, h("th", null, "Place"), h("th", null, "Coordinates"), h("th", { class: "num" }, "Points"),
      h("th", null, "What was there"), h("th", null, "First seen"), h("th", null, "Last seen"))), tb)),
    h("p", { class: "faint" }, "A place is a group of points close together; its coordinates are their average. Open a place for its points and where each comes from."));
}

// ------------------------------------------------------------------ timeline
let TL = { kinds: "activity", future: false, from: null, to: null, q: "", recovered: false, fromKey: "", toKey: "" };
async function vTimeline() {
  if (TL.from && !TL.fromKey) { TL.fromKey = msToDayKey(TL.from); TL.toKey = msToDayKey(TL.to || TL.from); }      // set by the Calendar page
  const lo = TL.fromKey ? dayStartMs(TL.fromKey) : "", hi = TL.toKey ? dayEndMs(TL.toKey) : "";
  const query = before => ({ kinds: TL.kinds, limit: portion(before), future: TL.future ? "1" : "", from: lo, to: before || hi, q: TL.q, recovered: TL.recovered ? "1" : "" });
  const d = await api("/api/timeline", query(""));
  const sel = h("select", { class: "field", "aria-label": "Event category", onchange: e => { TL.kinds = e.target.value; route(); } }, h("option", { value: "activity", selected: TL.kinds === "activity" }, "Messages and activity"), h("option", { value: "", selected: TL.kinds === "" }, "All sources, with app internals"), h("option", { value: "message", selected: TL.kinds === "message" }, "Messages"),
    d.categories.map(c => h("option", { value: c.category, selected: TL.kinds === c.category }, `${c.category} (${fmtN(c.n)})`)));
  const list = h("div", { class: "tl" });
  let lastDay = null, shown = 0, oldest = null;
  const add = items => {
    for (const it of items) {
      const day = it.ts ? fmtDay(it.ts) : "Undated";
      if (day !== lastDay) { list.append(h("div", { class: "day" }, day)); lastDay = day; }
      const isMsg = it.ref && String(it.ref).startsWith("msg:");
      list.append(h("div", { class: "it" + (isMsg ? "" : " plain"), onclick: () => { if (isMsg) { CHAT.msg = +it.ref.slice(4); location.hash = "#/chats/" + it.conv_id; } } },
        h("div", { class: "ts" }, fmtTime(it.ts)), h("div", null, h("span", { class: "chip" }, it.category || it.kind)),
        h("div", null, h("div", { class: "ti" }, it.title, it.recovered ? h("span", { class: "stamp" }, "RECOVERED") : null, it.source ? h("span", { class: "tlsrc" }, provBtn(it.source)) : null), it.detail ? h("div", { class: "de" }, String(it.detail)) : null)));
      if (it.ts) oldest = oldest === null ? it.ts : Math.min(oldest, it.ts);
    }
    shown += items.length;
  };
  add(d.items);
  const more = autoMore({ total: d.items.length < portion(0) ? d.items.length : null, noun: "events", count: () => shown,
    load: async () => { if (oldest === null) return 0; const n = await api("/api/timeline", query(oldest - 1)); add(n.items); return n.items.length; } });
  const active = !!((TL.kinds && TL.kinds !== "activity") || TL.q || TL.recovered || TL.fromKey || TL.toKey || TL.future);
  return page(head("Timeline", "Messages and every other dated artifact on one axis, newest first."),
    h("div", { class: "facets" }, searchBox(TL.q, v => { TL.q = v; route(); }, "Find in message text", 220), sel,
      dateRange({ value: { from: TL.fromKey, to: TL.toKey }, onchange: v => { TL.fromKey = v.from; TL.toKey = v.to; TL.from = TL.to = null; route(); } }),
      toggleChip("Recovered only", TL.recovered, v => { TL.recovered = v; route(); }),
      toggleChip(`Future-dated (${fmtN(d.future_count)})`, TL.future, v => { TL.future = v; route(); }, "Times later than now are schedules or expiry dates stored by the app, not activity"),
      clearFilters(active, () => { TL = { kinds: "activity", future: false, from: null, to: null, q: "", recovered: false, fromKey: "", toKey: "" }; route(); }),
      h("a", { class: "btn sm", style: "margin-left:auto", href: "#/calendar" }, icon("calendar"), "Calendar view")),
    d.items.length ? [list, more] : h("div", { class: "empty-state" }, h("h3", null, "No dated event matches"), active ? "Clear a filter to see more of the timeline." : "This case holds no dated events."));
}

// ------------------------------------------------------------------ recovered
async function vRecovered() {
  const d = await api("/api/recovered");
  const msgT = h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Where it was found"), h("th", null, "Status"), h("th", null, "Message kind"), h("th", { class: "num" }, "Count"))),
    h("tbody", null, d.messages.map(r => h("tr", null, h("td", { title: r.origin }, originLabel(r.origin)), h("td", null, h("span", { class: "chip tape" }, r.recovery_status)), h("td", null, kindLabel(r.kind)), h("td", { class: "num" }, fmtN(r.n)))))));
  const rowsBox = h("div");
  const loadRows = async (db, tbl, status, q = "") => {
    rowsBox.replaceChildren(h("div", { class: "skel" }), h("div", { class: "skel" }));
    const x = await api("/api/recovered", { db, table: tbl, status, q, limit: portion(0) });
    const rowEl = r => h("tr", { class: "clickable", onclick: async () => { const y = await api("/api/recovered_row", { id: r.id }); sheet(`${r.tbl} · ${r.status}`, provLine(r.db + ":" + r.location), kvTable(y.data)); } },
      h("td", { title: r.origin }, originLabel(r.origin)), h("td", { title: CONF_HELP[r.confidence] || "" }, r.confidence, h("div", { class: "faint", style: "font-size:11.5px" }, confWhy(r))),
      h("td", { class: "mono faint" }, r.location), h("td", { class: "wrap" }, r.preview));
    const rows = x.rows.slice();
    const tb = h("tbody", null, rows.map(rowEl));
    const more = autoMore({ total: x.total, noun: "records", count: () => rows.length, load: async () => { const n = await api("/api/recovered", { db, table: tbl, status, q, limit: portion(1), offset: rows.length }); rows.push(...n.rows); tb.append(...n.rows.map(rowEl)); return n.rows.length; } });
    rowsBox.replaceChildren(h("h2", null, `${tbl} · ${status}`, h("span", { class: "mono faint", style: "font-weight:400;margin-left:8px;font-size:12px" }, db)),
      h("div", { class: "facets" }, searchBox(q, v => loadRows(db, tbl, status, v), "Find in these records", 240), h("span", { class: "fcount" }, `${fmtN(x.total)} records`)),
      ...(rows.length ? [h("div", { class: "tablewrap", style: "max-height:none" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Origin"), h("th", null, "Confidence"), h("th", null, "Location in file"), h("th", null, "Preview"))), tb)), more]
        : [h("p", { class: "faint" }, "No record matches.")]));
    if (!q) rowsBox.scrollIntoView({ behavior: SMOOTH, block: "start" });
  };
  // Tables are listed by what they are about: the account holder's data first and open, the app's own bookkeeping
  // and the content it downloaded after it and folded.  Every row stays counted and one click away.
  const groupT = rows => h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Database"), h("th", null, "Table"), h("th", null, "Status"), h("th", { class: "num" }, "Rows"))),
    h("tbody", null, rows.map(r => h("tr", { class: "clickable", tabindex: 0, onkeydown: e => { if (e.key === "Enter") loadRows(r.db, r.tbl, r.status); }, onclick: () => loadRows(r.db, r.tbl, r.status) },
      h("td", { class: "mono" }, r.db), h("td", null, r.tbl), h("td", null, h("span", { class: "chip " + (r.status === "deleted" ? "tape" : "warn") }, r.status)), h("td", { class: "num" }, fmtN(r.n)))))));
  const groups = (d.groups || []).map(g => h("details", { class: "recgroup", open: g.id === "account" || g.id === "other" },
    h("summary", null, h("span", { class: "rg-t" }, g.title), h("span", { class: "rg-n" }, `${fmtN(g.rows)} rows in ${fmtN(g.tables)} table${g.tables === 1 ? "" : "s"}`)),
    h("p", { class: "faint rg-note" }, g.note), groupT(d.summary.filter(r => r.group === g.id))));
  const allRows = (d.groups || []).reduce((a, g) => a + g.rows, 0), acct = (d.groups || []).find(g => g.id === "account");
  // What this import did not search is said where the results are read, not only in the import log.
  const lo = (d.left_out && d.left_out.tables) || [];
  const leftOut = lo.length ? h("div", { class: "note", style: "margin:0 0 12px" }, h("strong", null, `${fmtN(lo.length)} content table${lo.length === 1 ? " was" : "s were"} not searched for deleted rows. `),
    "They hold content the app downloaded to offer (publisher stories, Discover cards, lens lists): most of the deleted rows on a phone and most of the search time, and no record of what anyone did. ",
    "A deep import searches them too (tick “Also search very large databases and downloaded content” when importing, or use --deep).",
    h("details", { class: "more" }, h("summary", null, "Tables not searched"), h("div", { class: "mono", style: "font-size:12px;columns:2 320px" }, lo.map(([db, t]) => h("div", null, `${db} · ${t}`))))) : null;
  const sumT = groups.length ? h("div", null, groups) : h("p", { class: "faint" }, "No row was recovered in the other databases.");
  return page(head("Recovered records", "Rows rebuilt from deleted SQLite space: old WAL frames (including earlier WAL generations), freelist pages, and free blocks inside live pages. Deleted = no longer in the live table; superseded = an older version of a row that still exists."),
    h("div", { class: "note" }, h("strong", null, "Confidence. "), "High: ", CONF_HELP.high, " Medium: ", CONF_HELP.medium, " Low: ", CONF_HELP.low, " Every row keeps its exact frame or page location."),
    h("h2", null, "Recovered chat messages"), msgT, h("p", null, h("a", { href: "#/chats" }, "Browse them in context"), " — recovered bubbles appear in their conversation with a hatched, dashed outline."),
    h("h2", null, "Recovered rows in the other databases"),
    h("p", { class: "faint", style: "max-width:86ch" }, allRows ? `${fmtN(allRows)} rows in all, ${fmtN(acct ? acct.rows : 0)} of them account data. ` : "",
      "Tables are grouped by what they hold, account data first. Select a table to list its recovered records."),
    leftOut, sumT, rowsBox);
}

// ------------------------------------------------------------------ artifacts
async function vArtifacts(args) {
  const name = args[0];
  const cat = await api("/api/artifacts");
  const list = h("div", { class: "list", role: "navigation", "aria-label": "Artifacts" });
  let grp = null;
  for (const a of cat.items) {
    if (a.category !== grp) { grp = a.category; list.append(h("div", { class: "grp" }, grp)); }
    list.append(h("a", { href: "#/artifacts/" + a.name, "aria-current": a.name === name ? "page" : null }, h("span", null, a.title), h("span", { class: "n" }, fmtN(a.rows))));
  }
  const main = h("div", { class: "main" });
  if (!name) {
    main.append(head("All artifacts", "Every parsed table in this case, grouped by source. Each table names the evidence it came from and how its meaning was established."),
      h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Artifact"), h("th", null, "Category"), h("th", { class: "num" }, "Rows"), h("th", null, "Basis"), h("th", null, "Source"))),
        h("tbody", null, cat.items.map(a => h("tr", { class: "clickable", onclick: () => location.hash = "#/artifacts/" + a.name }, h("td", null, a.title), h("td", null, a.category), h("td", { class: "num" }, fmtN(a.rows)), h("td", null, basis(a.basis)), h("td", { class: "mono faint wrap" }, a.source)))))));
  } else {
    const q0 = typeof ART_Q === "string" ? ART_Q : ""; ART_Q = "";
    await artifactTable(main, name, { offset: 0, q: q0, sort: "", dir: "desc" });
  }
  return h("div", { class: "split" }, list, main);
}
async function artifactTable(main, name, st = { offset: 0, q: "", sort: "", dir: "desc" }) {
  const d = await api("/api/artifact", { name, offset: st.offset, q: st.q, sort: st.sort, dir: st.dir, limit: portion(0) });
  const c = d.catalog;
  const input = h("input", { class: "field", type: "search", placeholder: "Search this table", value: st.q, "aria-label": "Search table", onkeydown: e => { if (e.key === "Enter") { st.q = e.target.value; st.offset = 0; artifactTable(main, name, st); } } });
  const tsCols = d.columns.filter(k => /(_ts|timestamp|time|_ms|Ts|Time|date)$/i.test(k));
  const fmtCell = (k, v) => {
    if (v === null || v === undefined) return "";
    if (tsCols.includes(k) && typeof v === "number" && v > 1e11 && v < 4e12) return fmtTs(v);
    if (tsCols.includes(k) && typeof v === "number" && v > 1e9 && v < 4e9) return fmtTs(v * 1000);
    return String(v);
  };
  const table = h("table", { class: "t" }, h("thead", null, h("tr", null, d.columns.map(k => h("th", { class: "sortable", onclick: () => { st.dir = st.sort === k && st.dir === "desc" ? "asc" : "desc"; st.sort = k; artifactTable(main, name, st); }, "aria-sort": st.sort === k ? (st.dir === "asc" ? "ascending" : "descending") : null }, k, st.sort === k ? (st.dir === "asc" ? " ↑" : " ↓") : "")))));
  const rowEl = r => h("tr", { class: "clickable", onclick: () => sheet(c.title, r._source ? provLine(r._source) : null, kvTable(r)) }, d.columns.map(k => { const raw = String(r[k] ?? ""), long = raw.length > 220;
    return h("td", { class: /(_id|Id|uuid|sha256|hash|_key)$/.test(k) ? "mono" : null }, long ? [h("div", { class: "clamp" }, fmtCell(k, r[k])), h("div", { class: "more" }, `${fmtN(raw.length)} characters · open the row for the full value`)] : fmtCell(k, r[k])); }));
  const rows = d.rows.slice();
  const tb = h("tbody", null, rows.map(rowEl));
  table.append(tb);
  const more = autoMore({ total: d.total, noun: "rows", count: () => rows.length, load: async () => { const n = await api("/api/artifact", { name, offset: rows.length, q: st.q, sort: st.sort, dir: st.dir, limit: 200 }); rows.push(...n.rows); tb.append(...n.rows.map(rowEl)); return n.rows.length; } });
  main.replaceChildren(head(c.title, c.description, input, h("button", { class: "btn", title: "Every row that matches, not only the rows on screen", onclick: async () => { await more.loadAll(); exportCsv(d.columns, rows, name); } }, icon("download"), "CSV of all"), basis(c.basis)),
    h("div", { class: "prov", style: "margin-bottom:12px" }, "Source: " + (c.source || "")),
    ...(d.rows.length ? [h("div", { class: "tablewrap", style: "max-height:none" }, table), more] : [h("div", { class: "empty-state" }, h("h3", null, "No rows"), st.q ? "Nothing matches that search." : "This artifact is present in the schema but holds no data on this device.")]));
}
function exportCsv(cols, rows, name) {
  const csv = [cols.map(csvCell).join(","), ...rows.map(r => cols.map(c => csvCell(r[c])).join(","))].join("\n");
  const a = h("a", { href: URL.createObjectURL(new Blob([csv], { type: "text/csv" })), download: name + ".csv" }); a.click();
}

// ------------------------------------------------------------------ evidence
// Snapchat's own columns beside its encoded blocks answer the questions the tool answers by decoding: how often do they agree?
function decodingBox(groups) {
  if (!groups.length) return h("p", { class: "faint" }, "This case was processed by a version that did not make this comparison yet. Importing the same evidence into this case again fills it in.");
  const checks = groups.flatMap(g => g.checks.map(c => ({ ...c, group: g })));
  const sum = k => checks.reduce((a, c) => a + c[k], 0), differ = sum("differ");
  const rows = c => sheet("Records that differ", h("p", { class: "faint" }, `${c.what}: SnapInsight's reading (field ${c.field}) and Snapchat's column ${c.column} are not the same here.`,
    c.differ > c.rows.length ? ` The first ${fmtN(c.rows.length)} of ${fmtN(c.differ)}:` : ""),
    h("table", { class: "t" }, h("tbody", null, c.rows.map(r => h("tr", null, h("td", { class: "mono wrap" }, r), h("td", null, provBtn(r)))))));
  return h("div", null,
    h("p", { style: "margin:0 0 10px;max-width:86ch" }, "Snapchat keeps each message as one encoded block and, next to it, columns its own code filled from that block. SnapInsight decodes the block itself and compares its reading with Snapchat's, record by record, on the evidence of this case. ",
      differ ? h("span", { class: "chip warn" }, icon("alert"), `${fmtN(differ)} of ${fmtN(sum("agree") + differ)} comparisons differ`) : h("span", { class: "chip ok" }, icon("check"), `${fmtN(sum("agree"))} comparisons, all agree`)),
    h("div", { class: "tablewrap" }, h("table", { class: "t" },
      h("thead", null, h("tr", null, h("th", null, "Question"), h("th", null, "Snapchat's own record of it"), h("th", { class: "num" }, "Compared"), h("th", { class: "num" }, "Agree"), h("th", { class: "num" }, "Differ"))),
      h("tbody", null, checks.map(c => h("tr", null,
        h("td", null, c.what, h("div", { class: "faint", style: "font-size:11.5px" }, c.group.title)),
        h("td", { class: "wrap" }, h("span", { class: "mono" }, c.column), c.meaning ? h("div", { class: "faint", style: "font-size:11.5px" }, c.meaning) : null),
        h("td", { class: "num" }, fmtN(c.agree + c.differ), c.only_column ? h("div", { class: "faint", style: "font-size:11.5px", title: "The encoded block holds no value for these; the tool shows the column's" }, `${fmtN(c.only_column)} only in the column`) : null),
        h("td", { class: "num" }, fmtN(c.agree)),
        h("td", { class: "num" }, c.differ ? h("button", { class: "btn sm", onclick: () => rows(c) }, `${fmtN(c.differ)} · show`) : "0")))))));
}
async function vEvidence() {
  const d = await api("/api/evidence");
  const cust = h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "#"), h("th", null, "Time (UTC)"), h("th", null, "Action"), h("th", null, "Detail"), h("th", null, "Chain"))),
    h("tbody", null, d.custody.map(c => h("tr", null, h("td", { class: "num" }, c.seq), h("td", { class: "mono nowrap" }, c.ts.replace("T", " ").slice(0, 23)), h("td", null, c.action), h("td", { class: "wrap mono", style: "font-size:11.5px" }, c.detail), h("td", null, c.ok ? h("span", { class: "chip ok" }, icon("check"), "linked") : h("span", { class: "chip danger" }, icon("alert"), "BROKEN")))))));
  const cov = h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Evidence category"), h("th", { class: "num" }, "Files"), h("th", { class: "num" }, "Size"))),
    h("tbody", null, d.coverage.map(r => h("tr", null, h("td", null, r.category), h("td", { class: "num" }, fmtN(r.files)), h("td", { class: "num" }, fmtBytes(r.bytes)))))));
  const filesBox = h("div");
  const loadFiles = h("button", { class: "btn", onclick: async () => {
    loadFiles.disabled = true; const f = await api("/api/evidence", { files: "1" }); let q = "";
    const tb = h("tbody"); const draw = () => fillRows(tb, f.files.filter(x => !q || x.relpath.toLowerCase().includes(q)), x => h("tr", null, h("td", { class: "mono wrap" }, x.relpath), h("td", null, x.magic), h("td", { class: "num" }, fmtBytes(x.size)), h("td", { class: "mono faint" }, x.sha256)));
    draw();
    filesBox.replaceChildren(h("input", { class: "field", type: "search", placeholder: "Filter paths", "aria-label": "Filter evidence files", style: "margin-bottom:10px;width:360px", oninput: e => { q = e.target.value.toLowerCase(); draw(); } }),
      h("div", { class: "tablewrap", style: "max-height:520px" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Path"), h("th", null, "Detected type"), h("th", { class: "num" }, "Size"), h("th", null, "SHA-256"))), tb)));
  } }, icon("file"), "Show all hashed files");
  return page(head("Evidence & integrity", "The tool never writes to the evidence. Every file was hashed before parsing; databases were read from private temporary copies. The custody log below is hash-chained and mirrored to an anchor file beside the case, so an edited, cut or rewritten log shows."),
    h("div", { class: "cols" }, h("div", { class: "panel" }, h("div", { class: "ph" }, icon("shield"), h("h3", null, "Folder seal")), h("div", { class: "pb" }, h("dl", { class: "kv" },
      h("dt", null, "Source"), h("dd", { class: "mono" }, d.root), h("dt", null, "Seal (SHA-256)"), h("dd", { class: "mono" }, d.seal),
      h("dt", null, "How the seal is computed"), h("dd", { class: "faint" }, "SHA-256 over the sorted list of “relative path ⇥ file SHA-256” lines for every file."),
      h("dt", null, "Custody chain"), h("dd", null, d.chain_ok ? h("span", { class: "chip ok", title: "Every entry hashes the one before it, and no entry was changed" }, icon("check"), "Consistent") : h("span", { class: "chip danger" }, icon("alert"), "Broken")),
      d.anchor ? [h("dt", null, "Anchor file"), h("dd", null,
        d.anchor.state === "matches" ? h("span", { class: "chip ok" }, icon("check"), `Matches (${fmtN(d.anchor.anchored)} of ${fmtN(d.anchor.entries)} entries)`)
          : d.anchor.state === "missing" ? h("span", { class: "chip warn" }, icon("alert"), "Missing: the log can only be checked against itself")
          : h("span", { class: "chip danger" }, icon("alert"), "Does not match the log"),
        d.anchor.sentence ? h("div", { class: "faint", style: "font-size:12px;margin-top:4px" }, d.anchor.sentence) : null,
        h("div", { class: "mono faint", style: "font-size:11.5px;margin-top:2px" }, `${fmtN(d.anchor.entries)} entries · last ${String(d.anchor.head || "").slice(0, 16)}…`))] : null,
      h("dt", null, "Last verified"), h("dd", null, d.last_verify ? [fmtTs(Date.parse(d.last_verify.ts)), " · ",
        d.last_verify.detail && d.last_verify.detail.ok ? h("span", { class: "chip ok" }, "evidence identical to intake") : h("span", { class: "chip danger" }, "differences found")]
        : h("span", { class: "faint" }, "Not run since intake. Use File › Verify evidence.")),
      d.history && d.history.first_ingested_utc ? [h("dt", null, "First imported"), h("dd", null, fmtTs(Date.parse(d.history.first_ingested_utc)), d.history.first_ingest_version ? " · SnapInsight " + d.history.first_ingest_version : ""),
        h("dt", null, "Last processed"), h("dd", null, fmtTs(Date.parse(d.history.last_processed_utc)), d.history.last_processed_version ? " · SnapInsight " + d.history.last_processed_version : "",
          d.history.runs > 1 ? h("span", { class: "faint" }, ` · ${fmtN(d.history.runs)} runs`) : null)] : null))),
      h("div", null, h("h3", null, "Coverage by category"), cov)),
    h("h2", null, "Decoding checked against Snapchat"), decodingBox(d.decoding || []),
    h("h2", null, "Chain of custody"), cust,
    h("h2", null, "Parser log"), h("div", { class: "hex", style: "max-height:300px" }, (d.log || []).join("\n")),
    h("h2", null, "Hashed files"), filesBox.childNodes.length ? filesBox : [loadFiles, filesBox]);
}

// ------------------------------------------------------------------ search
async function vSearch(args) {
  const q = args.join("/");
  $("#q").value = q;
  const d = await api("/api/search", { q });
  const msgs = h("div", { class: "tl" }, d.messages.map(m => h("div", { class: "it" + (m.recovery_status !== "live" ? " rec" : ""), onclick: () => { CHAT.msg = m.id; location.hash = "#/chats/" + m.conv_id; } },
    h("div", { class: "ts" }, fmtTs(m.created_ts)), h("div", null, h("span", { class: "chip" }, kindLabel(m.kind))), h("div", null, h("div", { class: "ti" }, m.sender.name), h("div", { class: "de" }, m.text || m.summary)))));
  const capM = d.messages_total > d.messages.length ? ` (newest ${fmtN(d.messages.length)} shown)` : "", capP = d.people_total > d.people.length ? ` (first ${fmtN(d.people.length)} shown)` : "";
  return page(head(`Results for “${q}”`, `${fmtN(d.messages_total ?? d.messages.length)} messages${capM}, ${fmtN(d.people_total ?? d.people.length)} people${capP} and ${fmtN(d.artifacts.length)} artifact tables matched.`),
    d.people_total > d.people.length ? h("p", { class: "note" }, h("a", { href: "#/people/all", onclick: () => { PEOPLE.q = q; PEOPLE.tab = "all"; } }, `Open all ${fmtN(d.people_total)} matching people`)) : null,
    h("h2", null, "People"), d.people.length ? h("div", { class: "facets" }, d.people.map(p => h("a", { class: "btn", href: "#/person/" + p.user_id }, p.display_name || p.username, p.username ? h("span", { class: "faint" }, " @" + p.username) : null))) : h("p", { class: "faint" }, "No people matched."),
    h("h2", null, "Artifact tables"), d.artifacts.length ? h("div", { class: "facets" }, d.artifacts.map(a => h("a", { class: "btn", href: "#/artifacts/" + a.name }, a.title, h("span", { class: "faint" }, " " + fmtN(a.n))))) : h("p", { class: "faint" }, "No artifact rows matched."),
    h("h2", null, "Messages"), d.messages.length ? msgs : h("p", { class: "faint" }, "No messages matched."));
}

async function vTagged() {
  const d = await api("/api/tags");
  if (!d.tags.length) return page(head("Tagged items", "Messages and people you tag while reviewing collect here and are included in the report."),
    h("div", { class: "empty-state" }, h("h3", null, "Nothing tagged yet"), h("p", null, "Open any message in Chats, then use “Tag” in its forensic record. Tags are stored next to the case (annotations.db) and never touch the evidence or the parsed case database.")));
  const list = h("div", { class: "tl" }, d.tags.map(t => {
    if (t.target_type === "person") return h("div", { class: "it", onclick: () => location.hash = "#/person/" + t.target_id },
      h("div", { class: "ts" }, (t.updated_utc || "").replace("T", " ").replace("Z", " UTC")), h("div", null, h("span", { class: "chip accent" }, t.label)),
      h("div", null, h("div", { class: "ti" }, "Person · " + (t.person ? t.person.name : t.target_id)), t.person && t.person.username ? h("div", { class: "de" }, "@" + t.person.username) : null, t.note ? h("div", { class: "note", style: "margin-top:4px" }, t.note) : null));
    const m = t.message || {};
    return h("div", { class: "it" + (m.recovery_status && m.recovery_status !== "live" ? " rec" : ""), onclick: () => { if (m.conv_id) { CHAT.msg = m.id; location.hash = "#/chats/" + m.conv_id; } } },
      h("div", { class: "ts" }, fmtTs(m.created_ts)), h("div", null, h("span", { class: "chip accent" }, t.label)),
      h("div", null, h("div", { class: "ti" }, (m.sender ? m.sender.name : "") + " · " + kindLabel(m.kind || "")), h("div", { class: "de" }, m.text || m.summary || ""),
        t.note ? h("div", { class: "note", style: "margin-top:4px" }, t.note) : null));
  }));
  return page(head("Tagged items", `${fmtN(d.tags.length)} item(s) tagged by the examiner. Click one to open it.`,
    h("button", { class: "btn", onclick: () => exportCsv(["label", "note", "tagged_utc", "message_utc", "sender", "kind", "text", "recovery_status", "source"],
      d.tags.map(t => ({ label: t.label, note: t.note, tagged_utc: t.updated_utc, message_utc: isoTs(t.message?.created_ts), sender: t.message?.sender?.name, kind: t.message?.kind, text: t.message?.text || t.message?.summary, recovery_status: t.message?.recovery_status, source: t.message?.source })), "tagged_items") }, icon("download"), "Export CSV")), list);
}

const VIEWS = { overview: vOverview, chats: vChats, media: vMedia, links: vLinks, memories: vMemories, map: vMap,
  timeline: vTimeline, recovered: vRecovered, artifacts: vArtifacts, evidence: vEvidence, search: vSearch, tagged: vTagged };
// people / person views and the bootstrap live in features.js and boot.js

// ------------------------------------------------------------------ shared: hash verification result
function verifyBlock(r) {
  const grp = x => (x || "").replace(/(.{4})/g, "$1 ").trim();
  return h("div", { class: "verify " + (r.match ? "ok" : "bad"), role: "status" },
    h("div", { class: "vt" }, icon(r.match ? "check" : "alert"), r.match ? "Unchanged: the file matches its intake hash" : "MISMATCH: this file is not the file that was hashed at intake"),
    h("div", null, h("span", { class: "faint" }, "Intake SHA-256 "), h("span", { class: "dg" }, grp(r.expected))),
    h("div", null, h("span", { class: "faint" }, "Computed now "), h("span", { class: "dg" }, grp(r.actual))),
    h("div", { class: "faint" }, "Checked " + new Date().toISOString().replace("T", " ").slice(0, 19) + " UTC"));
}
// ------------------------------------------------------------------ shared: keyboard operation of lists
const ACT = "tr.clickable, .tile, .tl .it, .bubble, .sysline, .conv, th.sortable, .secret, .trow, .member";
const LISTS_SEL = ".items, .msgs, tbody, .tl, .grid, .toplist, .members";
const STOPS = new WeakMap();             // each list and the one row in it that Tab reaches
function initKeys() {
  document.addEventListener("keydown", e => {
    const t = e.target;
    if (!(t instanceof Element) || !t.matches(ACT)) return;
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.stopPropagation(); t.click(); return; }
    const dir = e.key === "ArrowDown" || e.key === "j" ? 1 : e.key === "ArrowUp" || e.key === "k" ? -1 : 0;
    if (!dir) return;
    const box = t.closest(LISTS_SEL); if (!box) return;
    const all = [...box.querySelectorAll(ACT)]; const n = all[all.indexOf(t) + dir];
    if (n) { e.preventDefault(); n.focus(); n.scrollIntoView({ block: "nearest" }); }
  }, true);
  document.addEventListener("focusin", e => {   // one tab stop per list; arrows move inside it
    const t = e.target; if (!(t instanceof Element) || !t.matches(ACT)) return;
    const box = t.closest(LISTS_SEL); if (!box) return;
    box.querySelectorAll('[tabindex="0"]').forEach(x => { if (x !== t && x.matches(ACT)) x.tabIndex = -1; });
    STOPS.set(box, t); t.tabIndex = 0;
  });
  let added = [];
  const own = x => {
    const box = x.closest(LISTS_SEL);
    if (!box) { if (x.matches("th.sortable, .secret") && !x.hasAttribute("tabindex")) x.tabIndex = 0; return; }
    const stop = STOPS.get(box), held = stop && stop.isConnected && stop.closest(LISTS_SEL) === box;
    if (stop === x || !held || x.getAttribute("aria-selected") === "true") { if (held && stop !== x) stop.tabIndex = -1; STOPS.set(box, x); if (x.tabIndex !== 0) x.tabIndex = 0; }
    else if (x.tabIndex !== -1) x.tabIndex = -1;
  };
  const tidy = () => { const now = added; added = []; for (const n of now) if (n.isConnected) { if (n.matches(ACT)) own(n); n.querySelectorAll(ACT).forEach(own); } };
  new MutationObserver(ms => { const idle = !added.length; for (const m of ms) for (const n of m.addedNodes) if (n.nodeType === 1) added.push(n); if (idle && added.length) requestAnimationFrame(tidy); })
    .observe(document.body, { childList: true, subtree: true });
}

// ------------------------------------------------------------------ shared: plain names and the glossary
const ORIGINS = {
  "wal-frame": ["Write-ahead log", "An earlier copy of a database page that is still in the -wal file."],
  "freelist": ["Freelist page", "A whole page the database released after a delete and has not reused."],
  "freeblock": ["Free space in a live page", "Bytes left behind inside a page that is still in use; the start of the record may be overwritten."],
  "freeblock-partial": ["Free space, partly overwritten", "Only part of the record survives; damaged columns are not relied on."],
  "main-file": ["Older page image in the database file", "The cell is intact in the file, but a newer copy of the page in the log no longer contains it."],
  "live": ["Live table", "Present in the database as the app reads it."],
};
// The carver's own rules (RecordCarver.confidence): high = an intact cell read from one consistent image of the file;
// medium = a complete record from released space, a key from an index, or an overflow chain that cannot be tied to the
// same moment; low = part of the record is known to be unreliable (overwritten or cut off).
const CONF_HELP = { high: "An intact database cell, read from one consistent image of the file.",
  medium: "A complete record from released space (a free block), a key read from an index, or a long record whose continuation pages cannot be tied to the same moment.",
  low: "Part of the record was overwritten or cut off; the values that could not be read are marked, and the rest should be checked against Trace." };
function confWhy(r) {                 // one line on why a recovered row has the confidence it has
  const o = r.origin || "";
  if (o.endsWith("-partial")) return "part of the record was overwritten or cut off";
  if (o.endsWith("-unverified")) return "its continuation pages cannot be tied to the same moment";
  if (o === "freeblock") return "a complete record in released space";
  if (o.startsWith("index")) return "the key comes from an index; the row itself is gone";
  return "an intact cell";
}
function originLabel(o) { return (ORIGINS[o] || [String(o || "").replace(/[-_]/g, " ")])[0]; }
function helpSheet() {
  const row = (k, v) => [h("div", null, k), h("div", null, v)];
  sheet("How to read this tool",
    h("div", null, h("h4", { class: "lbl" }, "Recovered material"), h("div", { class: "glossary" },
      ...row(h("span", { class: "stamp" }, "RECOVERED"), "The record is no longer in the live database. It was rebuilt from deleted space. This shows that it is gone, not who or what removed it."),
      ...row(h("span", { class: "stamp" }, "EARLIER VERSION"), "An older stored copy of a record whose row still exists. A deleted message leaves an empty record in its place: the earlier copy holds the words. Several copies with the same words are one message, each copy named in its record."),
      ...row(h("span", { class: "chip tape" }, "12"), "Orange always and only marks recovered material or a count of it."))),
    h("div", null, h("h4", { class: "lbl" }, "Messages"), h("div", { class: "glossary" },
      ...row(h("span", null, icon("camera"), " Snap"), "Taken with the Snapchat camera. The type after it (Photo, Video, Video, no sound) comes from the media's own record."),
      ...row(h("span", null, icon("image"), " Gallery media"), "A photo or video sent in the chat from the phone, not taken as a snap."),
      ...row(h("span", null, icon("mic"), " Voice note"), "Chat media whose item is audio."),
      ...row(h("span", null, icon("clock"), " 5 s timer"), "How long the sender let a photo be looked at: 1 to 10 seconds, or no time limit. A video shows its length and whether it loops."),
      ...row(h("span", { class: "emo" }, "\u2764"), "A built-in reaction stores only a type number. Type 1 is the heart; any other type is shown by its number, never guessed."),
      ...row(h("span", { class: "unopened-mark" }, "not opened"), "A snap the owner received and never opened on this account."),
      ...row(h("span", { class: "unopened-mark soft" }, "no open recorded"), "A snap the owner sent, or a recovered copy, with no open stored. The phone learns of the other person's open only by syncing, so this does not prove it was never opened."),
      ...row(h("strong", null, "Saved to Memories as well"), "A Memory has the same capture time as this snap, to the millisecond: the same capture, also kept in Memories."),
      ...row(h("span", null, icon("pin")), "Pinned to the top of the chat list. Older copies of a chat's record can also show that it was pinned or cleared before."))),
    h("div", null, h("h4", { class: "lbl" }, "My Eyes Only"), h("div", { class: "glossary" },
      ...row(h("span", null, icon("lock"), " Vault record"), "The passcode hash, the master key and its IV, with every copy found: in the table, in the write-ahead log, in released space. Shown masked; each reveal is written to the custody log."),
      ...row(h("strong", null, "Passcode"), "Four digits, or a passphrase of 16 or more characters. Every four-digit code can be tried on this computer in seconds. A passphrase cannot be searched: save the hash for password-recovery software, or check one you were given."),
      ...row(h("strong", null, "Items"), "The passcode guards the app's screen, not the files. The master key lies beside the hash, so every item's key is unwrapped and the item can be fetched from the servers and decrypted."))),
    h("div", null, h("h4", { class: "lbl" }, "Where a recovered record was found"), h("div", { class: "glossary" }, ...Object.entries(ORIGINS).filter(([k]) => k !== "live").flatMap(([, v]) => row(h("strong", null, v[0]), v[1])))),
    h("div", null, h("h4", { class: "lbl" }, "How a meaning was established"), h("div", { class: "glossary" }, ...Object.entries(BASIS_HELP).flatMap(([k, v]) => row(basis(k), v)))),
    h("div", null, h("h4", { class: "lbl" }, "Trace"), h("p", { style: "margin:0;font-size:13px" }, "Every item has a Trace button. It shows the evidence file and its hashes, the raw record re-read from the evidence (or the exact bytes for a recovered record), a query to reproduce it, and a citation.")),
    h("div", null, h("h4", { class: "lbl" }, "Keyboard"), h("div", { class: "glossary" },
      ...row(h("kbd", null, "Ctrl K"), "Search, or jump to a person, chat or table"), ...row(h("kbd", null, "↑ ↓  j k"), "Move within a list"), ...row(h("kbd", null, "Enter"), "Open the focused item"),
      ...row(h("kbd", null, "Esc"), "Close the panel in front"), ...row(h("kbd", null, "/"), "Focus the search box"),
      ...row(h("kbd", null, "Ctrl B"), "Fold or unfold the section list"), ...row(h("kbd", null, "F1"), "This panel"))));
}
