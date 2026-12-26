// SnapInsight interface: shared components added in 1.2 — a date-range calendar, lists that load as you
// scroll (no fixed caps), the server-download monitor, saving any page as HTML, and the Calendar page.
"use strict";

// ------------------------------------------------------------------ days in the viewer's time zone
const MONTHS_L = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const pad2 = n => String(n).padStart(2, "0");
const dayKey = (y, m, d) => `${y}-${pad2(m)}-${pad2(d)}`;                    // m is 1-12
const utcKey = ms => { const t = new Date(ms); return dayKey(t.getUTCFullYear(), t.getUTCMonth() + 1, t.getUTCDate()); };
const addDays = (key, n) => { const [y, m, d] = key.split("-").map(Number); return utcKey(Date.UTC(y, m - 1, d + n)); };
function msToDayKey(ms) { return utcKey(ms + tzOffsetMin(ms) * 60000); }
function dayStartMs(key) {               // the first moment of that day; a day with a clock change has 23 or 25 hours
  const [y, m, d] = key.split("-").map(Number), utc = Date.UTC(y, m - 1, d);
  const starts = [utc - tzOffsetMin(utc - 864e5) * 60000, utc - tzOffsetMin(utc + 864e5) * 60000].sort((a, b) => a - b);
  return starts.find(t => msToDayKey(t) === key && msToDayKey(t - 1) < key) ?? starts[0];
}
function dayEndMs(key) { return dayStartMs(addDays(key, 1)) - 1; }
function fmtDayKey(key, long) { const [y, m, d] = key.split("-").map(Number); return long ? `${d} ${MONTHS_L[m - 1]} ${y}` : `${d} ${MONTHS_L[m - 1].slice(0, 3)} ${y}`; }
function monthCells(y, m) {                                                  // weeks start on Monday
  const first = new Date(Date.UTC(y, m - 1, 1)), lead = (first.getUTCDay() + 6) % 7, n = new Date(Date.UTC(y, m, 0)).getUTCDate();
  const cells = Array(lead).fill(null);
  for (let d = 1; d <= n; d++) cells.push(d);
  while (cells.length % 7) cells.push(null);
  return cells;
}
let CAL_CACHE = {};
async function calendarData(extra = {}) {
  const key = JSON.stringify([tzRules(), extra]);
  // Kept for every page that needs it, so leaving the page that asked first does not cancel it; a failure is not kept.
  CAL_CACHE[key] ??= api("/api/calendar", { tz: tzRules(), ...extra }, null).catch(e => { delete CAL_CACHE[key]; throw e; });
  return CAL_CACHE[key];
}
const dayTotal = v => v ? (v.messages || 0) + (v.calls || 0) : 0;

// ------------------------------------------------------------------ date range control
// value: { from: "YYYY-MM-DD" | "", to: "YYYY-MM-DD" | "" }.  onchange gets { from, to, fromMs, toMs }.
function dateRange({ value, onchange, label = "Dates" }) {
  let cur = { from: (value && value.from) || "", to: (value && value.to) || "" };
  let pop = null, pick = null, view = null, data = null;
  const text = () => cur.from && cur.to ? (cur.from === cur.to ? fmtDayKey(cur.from) : fmtDayKey(cur.from) + " – " + fmtDayKey(cur.to)) : cur.from ? "From " + fmtDayKey(cur.from) : cur.to ? "Until " + fmtDayKey(cur.to) : "Any date";
  const btn = h("button", { type: "button", class: "field dd daterange" + (cur.from || cur.to ? " on" : ""), "aria-haspopup": "dialog", "aria-expanded": "false", "aria-label": label, title: label },
    icon("calendar"), h("span", { class: "dl" }, text()));
  const fire = () => { btn.querySelector(".dl").textContent = text(); btn.classList.toggle("on", !!(cur.from || cur.to));
    onchange({ ...cur, fromMs: cur.from ? dayStartMs(cur.from) : null, toMs: cur.to ? dayEndMs(cur.to) : null }); };
  const close = () => { if (pop) { pop.remove(); pop = null; btn.setAttribute("aria-expanded", "false"); document.removeEventListener("mousedown", outside, true); document.removeEventListener("keydown", esc, true); } };
  const outside = e => { if (pop && !pop.contains(e.target) && !btn.contains(e.target)) close(); };
  const esc = e => { if (e.key === "Escape") { e.stopPropagation(); close(); btn.focus(); } };
  const monthEl = (y, m) => {
    const cells = monthCells(y, m);
    return h("div", { class: "dr-month" }, h("div", { class: "dr-mt" }, `${MONTHS_L[m - 1]} ${y}`),
      h("div", { class: "dr-grid", role: "grid" }, WEEKDAYS.map(d => h("span", { class: "dr-dow" }, d[0])),
        cells.map(d => {
          if (!d) return h("span", { class: "dr-x" });
          const k = dayKey(y, m, d), v = data && data.days[k], a = pick || cur.from, b = pick ? null : cur.to;
          const inRange = a && b && k >= a && k <= b, edge = k === a || k === b;
          return h("button", { type: "button", class: "dr-d" + (v ? " has" : "") + (inRange ? " in" : "") + (edge ? " edge" : ""), title: v ? `${fmtDayKey(k)}: ${fmtN(dayTotal(v))} messages and calls` : fmtDayKey(k) + ": nothing recorded",
            onclick: () => { if (!pick) { pick = k; draw(); } else { const lo = pick < k ? pick : k, hi = pick < k ? k : pick; cur = { from: lo, to: hi }; pick = null; close(); fire(); } } }, String(d));
        })));
  };
  const draw = () => {
    if (!pop) return;
    const [y, m] = view, ny = m === 12 ? y + 1 : y, nm = m === 12 ? 1 : m + 1;
    const last = data && data.last, first = data && data.first;
    const preset = (lab, from, to) => h("button", { type: "button", class: "btn sm", onclick: () => { cur = { from, to }; pick = null; close(); fire(); } }, lab);
    const back = n => last ? addDays(last, 1 - n) : "";
    pop.replaceChildren(
      h("div", { class: "dr-nav" }, h("button", { type: "button", class: "iconbtn", "aria-label": "Earlier months", onclick: () => { view = m === 1 ? [y - 1, 12] : [y, m - 1]; draw(); } }, icon("left")),
        h("select", { class: "field", "aria-label": "Year", onchange: e => { view = [+e.target.value, m]; draw(); } },
          (() => { const a = first ? +first.slice(0, 4) : y - 5, b = last ? +last.slice(0, 4) : y; const ys = []; for (let i = Math.min(a, y); i <= Math.max(b, y); i++) ys.push(i); return ys.map(i => h("option", { value: i, selected: i === y }, String(i))); })()),
        h("span", { style: "flex:1" }), h("span", { class: "faint", style: "font-size:12px" }, pick ? "Now choose the last day" : "Choose the first day"),
        h("button", { type: "button", class: "iconbtn", "aria-label": "Later months", onclick: () => { view = [ny, nm]; draw(); } }, icon("right"))),
      h("div", { class: "dr-two" }, monthEl(y, m), monthEl(ny, nm)),
      h("div", { class: "dr-foot" }, last ? [preset("Last 7 days of data", back(7), last), preset("Last 30 days", back(30), last), preset("Last 12 months", back(365), last)] : null,
        h("span", { style: "flex:1" }), h("button", { type: "button", class: "btn sm", onclick: () => { cur = { from: "", to: "" }; pick = null; close(); fire(); } }, "Any date")),
      h("p", { class: "dr-note" }, "Days with a dot have messages or calls. Days are counted in the time zone selected at the top."));
  };
  btn.addEventListener("click", async () => {
    if (pop) { close(); return; }
    pop = h("div", { class: "drpop", role: "dialog", "aria-label": "Choose a date range" }, h("div", { class: "skel" }));
    document.body.append(pop);
    const r = btn.getBoundingClientRect();
    pop.style.left = Math.max(8, Math.min(r.left, innerWidth - 560)) + "px";
    pop.style.top = (innerHeight - r.bottom > 400 ? r.bottom + 4 : Math.max(8, r.top - 396)) + "px";
    btn.setAttribute("aria-expanded", "true");
    document.addEventListener("mousedown", outside, true); document.addEventListener("keydown", esc, true);
    try { data = await calendarData(); } catch (_) { data = { days: {} }; }
    const anchor = cur.from || (data.last || msToDayKey(Date.now()));
    let [y, m] = anchor.split("-").map(Number);
    if (!cur.from) { m -= 1; if (m < 1) { m = 12; y -= 1; } }           // show the last two months of data
    view = [y, m]; draw();
  });
  btn.value = () => cur;
  return btn;
}

// ------------------------------------------------------------------ small filter pieces
function toggleChip(label, on, onchange, title) {
  const b = h("button", { type: "button", class: "tchip", "aria-pressed": String(!!on), title: title || null, onclick: () => { const v = b.getAttribute("aria-pressed") !== "true"; b.setAttribute("aria-pressed", String(v)); onchange(v); } }, label);
  return b;
}
function segControl(options, value, onchange, label) {
  const g = h("div", { class: "seg", role: "group", "aria-label": label || null });
  for (const [v, l, n] of options) g.append(h("button", { type: "button", "aria-pressed": String(value === v), onclick: e => { g.querySelectorAll("button").forEach(x => x.setAttribute("aria-pressed", "false")); e.currentTarget.setAttribute("aria-pressed", "true"); onchange(v); } }, l, n != null ? h("span", { class: "n" }, fmtN(n)) : null));
  return g;
}
function searchBox(value, onsubmit, placeholder, width = 240) {
  let t = 0;
  return h("input", { class: "field", type: "search", placeholder, "aria-label": placeholder, value: value || "", style: `width:${width}px`,
    oninput: e => { clearTimeout(t); const v = e.target.value; t = setTimeout(() => onsubmit(v), 320); }, onkeydown: e => { if (e.key === "Enter") { clearTimeout(t); onsubmit(e.target.value); } } });
}
// "Clear filters" appears only when something is filtered.
function clearFilters(active, onclear) { return active ? h("button", { type: "button", class: "btn sm ghost", onclick: onclear }, icon("x"), "Clear filters") : null; }

// ------------------------------------------------------------------ lists without a cap
// count(): rows on screen now.  load(): fetch and append the next batch, return how many were added.
function autoMore({ total, count, load, noun = "rows" }) {
  let busy = false, done = false, all = false;
  const status = h("span", null), allBtn = h("button", { type: "button", class: "btn sm" }, "Load all");
  const breathe = () => new Promise(r => setTimeout(r));         // between two portions the window draws and answers
  const el = h("div", { class: "automore", role: "status" }, status, allBtn, h("span", { class: "sentinel", "aria-hidden": "true" }));
  const open = total === null || total === undefined;           // total not known in advance (a merged timeline)
  if (open) total = Infinity;
  const paint = () => { const n = count(); done = n >= total;
    status.textContent = done ? `All ${fmtN(n)} ${noun} shown` : open ? `${fmtN(n)} ${noun} so far · older ones load as you scroll` : `${fmtN(n)} of ${fmtN(total)} ${noun} · more load as you scroll`;
    allBtn.hidden = done; el.classList.toggle("done", done); };
  const more = async () => {
    if (busy || done) return 0;
    busy = true; el.classList.add("busy");
    let added = 0;
    try { added = await load(); } catch (e) { if (e.name !== "AbortError") toast("Could not load more: " + e.message); }
    busy = false; el.classList.remove("busy");
    if (!added) total = count();
    paint();
    return added;
  };
  allBtn.addEventListener("click", async () => { all = true; allBtn.disabled = true; allBtn.textContent = "Loading…"; while (!done && all && el.isConnected) { if (!(await more())) break; await breathe(); } allBtn.disabled = false; allBtn.textContent = "Load all"; });
  el.loadAll = async (cap = 100000) => { while (!done && count() < cap) { if (!(await more())) break; await breathe(); } return count(); };
  el.isDone = () => done;
  el.paint = paint;
  const io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) more().then(n => { if (n && !done) requestAnimationFrame(() => { const r = el.getBoundingClientRect(); if (r.top < innerHeight + 300 && el.isConnected) more(); }); }); }, { rootMargin: "600px", scrollMargin: "600px" });
  requestAnimationFrame(() => io.observe(el));
  paint();
  return el;
}
// How many entries to ask for: a screenful or two first, so the page opens at once, then larger portions as the reader scrolls.
const portion = offset => offset ? 200 : 60;

// ------------------------------------------------------------------ long tables
// A table of a thousand entries opens like one of forty.  The rows far below the reader are made as they scroll, or all at
// once when the whole page is wanted: Ctrl+F, Ctrl+A, a file.
const ROWS = 40;
function fillRows(list, items, make = x => x) {          // make(entry) gives its row, or its rows
  const held = [...items], total = held.length; list._more?.remove(); list._more = null;
  const take = n => { const part = held.splice(0, n); list.append(...part.flatMap(make)); return part.length; };
  list.replaceChildren(); take(total > ROWS * 1.5 ? ROWS : total);
  if (!held.length) return;
  const more = list._more = autoMore({ total, noun: list.dataset.noun || "rows", count: () => total - held.length, load: async () => take(3 * ROWS) });
  more.loadNow = () => { take(held.length); more.paint(); };
  const place = () => (list.closest("table") || list).after(more);
  list.parentNode ? place() : queueMicrotask(place);     // a table that is still being put together
}
// The body of a table that is being put together; it fills itself as soon as the table around it is complete.
function bodyOf(items, make, noun) { const list = h("tbody", { "data-noun": noun || null }); queueMicrotask(() => fillRows(list, items, make)); return list; }
// Keeps the far rows of every other long table, list and gallery out of a page that has just been built.  Lists that fetch their entries in portions see to it themselves.
function holdBack(root) {
  for (const list of root.querySelectorAll("tbody, .tl, .grid")) {
    if (list.children.length <= ROWS * 1.5 || list._more) continue;
    const frame = list.closest(".tablewrap") || list.closest("table") || list, next = frame.nextElementSibling;
    if (next && (next.matches(".automore") || next.querySelector(":scope > .automore"))) continue;
    fillRows(list, list.children);
  }
}
// Draws everything the page has, for Ctrl+A.  True when nothing is left out.
async function wholePage(cap = 50000) {
  const parts = [...$("#main").querySelectorAll(".automore")].filter(a => a.loadAll);
  for (const a of parts) if (!a.isDone()) a.loadNow ? a.loadNow() : await a.loadAll(cap);
  return parts.every(a => a.isDone());
}
// Ctrl+F.  A page that shows only a part of its entries is searched with its own field, which covers all of them; any other
// page is drawn whole and searched by the window (false).
function findHere() {
  const main = $("#main"), parts = [...main.querySelectorAll(".automore")].filter(a => a.isDone && !a.isDone());
  const field = main.querySelector(".thread input[type=search]") || (parts.length ? main.querySelector(".facets input[type=search]") : null);
  if (!field) { parts.forEach(a => a.loadNow && a.loadNow()); return false; }
  field.focus(); field.select();
  return true;
}

// ------------------------------------------------------------------ server download monitor (visible on every page)
// One card, on every page, from the first request until the examiner closes it.  It says what the run is doing, why it
// is waiting, how it ended and what is still without an answer: a run never just disappears.
const JOB = { timer: 0, el: null, now: null, misses: 0, live: false, closed: sessionStorage.getItem("si.jobclosed") || "", hooks: new Set() };
const JOB_END = { finished: "Download finished", stopped: "Download stopped", "no connection": "Download stopped: no connection",
  refused: "Download stopped: the servers refused", error: "Download stopped by an error", "cut off": "Download cut off" };
function jobCounts(j) {
  return [`${fmtN(j.recovered || 0)} recovered`, `${fmtN(j.not_on_server || 0)} no longer on the servers`, j.undecryptable ? `${fmtN(j.undecryptable)} not readable` : null,
    !j.running && j.left ? `${fmtN(j.left)} left` : j.failed ? `${fmtN(j.failed)} without an answer yet` : null].filter(Boolean).join(" · ");
}
function jobSay(j) {                       // [title, sentence]
  if (!j.running) return [JOB_END[j.outcome] || JOB_END.error, j.outcome === "finished" && !j.left && j.total ? "" : j.message || ""];
  if (j.state === "waiting") {
    const s = j.next_try ? Math.max(0, Math.round(j.next_try - j.now)) : 0;
    return ["Waiting for Snapchat's servers", `${(j.why || "No answer").replace(/^./, c => c.toUpperCase()).replace(/[.]?$/, ".")} ` + (s ? `Trying again in ${s} s.` : "Trying again now.")];
  }
  if (j.state === "again") return ["Downloading from Snapchat's servers", "Asking once more for the items that got no answer."];
  return ["Downloading from Snapchat's servers", ""];
}
function jobCard() {
  // Built once and then updated in place: rebuilding it every second would take the focus, and sometimes the click, from its buttons.
  const title = h("strong", { role: "status" }), why = h("span", { class: "jw" }), counts = h("span"), bar = h("i");
  const progress = h("div", { class: "progress", role: "progressbar", "aria-label": "Items asked for", "aria-valuemin": 0 }, bar);
  const stop = h("button", { class: "btn sm", type: "button", onclick: async () => { stop.disabled = true; stop.textContent = "Stopping…"; try { await post("/api/remote_stop", {}); } catch (e) { toast("Not stopped: " + e.message); } } }, "Stop");
  const go = h("button", { class: "btn sm primary", type: "button", onclick: async () => {
    const j = JOB.now; go.disabled = true;
    try { await post("/api/remote_fetch", { scope: j.scope, conv: j.conv, message_id: j.message_id, label: j.label, limit: j.limit ? j.left : "", acknowledged: true }); watchJob(); }
    catch (e) { toast("Not started: " + e.message); }
    go.disabled = false; } }, "Continue");
  const close = h("button", { class: "iconbtn", type: "button", title: "Close this message", "aria-label": "Close this message",
    onclick: () => { JOB.closed = JOB.now.id; sessionStorage.setItem("si.jobclosed", JOB.closed); JOB.el.remove(); JOB.el = null; } }, icon("x"));
  const el = h("section", { class: "jobpill", "aria-label": "Download from Snapchat's servers" }, icon("cloud"),
    h("div", { class: "jt" }, title, why, counts, progress), h("div", { class: "ja" }, stop, go, close));
  el.set = j => {
    const [t, sentence] = jobSay(j);
    if (title.textContent !== t) title.textContent = t;
    why.textContent = sentence; why.hidden = !sentence;
    counts.textContent = (j.running ? `${fmtN(j.done || 0)} of ${j.total == null ? "…" : fmtN(j.total)} · ` : "") + jobCounts(j);
    counts.hidden = !j.running && !j.total;
    el.dataset.state = j.running ? j.state : "ended"; el.dataset.outcome = j.outcome || "";
    progress.hidden = !j.running; progress.setAttribute("aria-valuemax", j.total || 0); progress.setAttribute("aria-valuenow", j.done || 0);
    bar.style.width = (j.total ? 100 * (j.done || 0) / j.total : 0).toFixed(1) + "%";
    stop.hidden = !j.running; if (!j.running) { stop.disabled = false; stop.textContent = "Stop"; }
    go.hidden = j.running || !j.left; close.hidden = j.running;
  };
  return el;
}
async function jobPoll() {
  clearTimeout(JOB.timer); JOB.timer = 0;
  let j;
  try { j = await api("/api/remote_job", {}, null); JOB.misses = 0; }
  catch (_) {
    if (!JOB.live) return;
    if (++JOB.misses >= 3 && JOB.el) { JOB.el.querySelector(".jw").hidden = false; JOB.el.querySelector(".jw").textContent = "SnapInsight is not answering, so this may be out of date. Still trying."; }
    JOB.timer = setTimeout(jobPoll, 2000); return;
  }
  JOB.now = j;
  if (!j.id || (!j.running && j.id === JOB.closed)) { JOB.live = false; return; }
  if (!JOB.el) { JOB.el = jobCard(); document.body.append(JOB.el); }
  JOB.el.set(j);
  JOB.hooks.forEach(f => f(j));
  if (j.running) { JOB.live = true; JOB.timer = setTimeout(jobPoll, 1000); }
  else if (JOB.live) { JOB.live = false; jobEnded(); }
}
function jobEnded() {                       // show the new files where the examiner is, without moving the page
  LEFT.clear();
  const view = $("#main").dataset.view;
  if (["chats", "groups", "person", "list"].includes(view) && !document.querySelector(".sheet, dialog[open]")) route();
}
function watchJob() { JOB.live = true; jobPoll(); }
{ const inner = startFetch; startFetch = async (opts, what) => { const ok = await inner(opts, what); if (ok) watchJob(); return ok; }; }   // eslint-disable-line no-global-assign

// ------------------------------------------------------------------ quiet / full source marks
function applySourceMode() { document.body.classList.toggle("show-sources", localStorage.getItem("si.sources") === "1"); const b = $("#srcmode"); if (b) b.setAttribute("aria-pressed", String(localStorage.getItem("si.sources") === "1")); }
function initSourceMode() {
  const help = $("#help"); if (!help || $("#srcmode")) return;
  const b = h("button", { class: "iconbtn", id: "srcmode", title: "Always show the source and basis marks (otherwise they appear when you point at a row)", "aria-label": "Always show source and basis marks", "aria-pressed": "false",
    onclick: () => { localStorage.setItem("si.sources", localStorage.getItem("si.sources") === "1" ? "0" : "1"); applySourceMode(); } }, icon("link"));
  const save = h("button", { class: "iconbtn", id: "savepage", title: "Export: this page as one HTML file, or a full HTML package of conversations", "aria-label": "Export", onclick: e => {
      const r = e.currentTarget.getBoundingClientRect(); document.querySelector(".ctx")?.remove();
      const m = h("div", { class: "ctx", role: "menu", style: `left:${Math.max(8, r.right - 300)}px;top:${r.bottom + 4}px` },
        h("button", { role: "menuitem", onclick: () => { m.remove(); exportPageHtml(); } }, "Save this page as one HTML file", h("small", null, "Ctrl+S")),
        h("button", { role: "menuitem", onclick: () => { m.remove(); exportDialog(); } }, "Export an HTML package of conversations…", h("small", null, "Ctrl+E")));
      document.body.append(m); m.querySelector("button").focus();
      setTimeout(() => document.addEventListener("mousedown", function x(ev) { if (!m.contains(ev.target)) { m.remove(); document.removeEventListener("mousedown", x, true); } }, true), 0);
    } }, icon("download"));
  help.before(save, b);
  applySourceMode();
  document.addEventListener("keydown", e => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); exportPageHtml(); }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "e") { e.preventDefault(); exportDialog(); } });
}

// ------------------------------------------------------------------ save any page as one HTML file
async function blobToDataUrl(blob) { return new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(r.result); r.onerror = rej; r.readAsDataURL(blob); }); }
// The page as a document of its own: everything on it, without the controls, headed by what it shows and what it was made
// from.  For a file the pictures are embedded; for a PDF the window prints it from memory and `embed` is false.
async function pageDocument(embed, say = () => {}) {
  const main = $("#main");
  const src = main.querySelector(".chats") ? (main.querySelector(".thread") || main) : main.querySelector(".split > .main") || main.querySelector(".page") || main;
  const titleEl = src.querySelector("h1") || src.querySelector(".th .t") || src.querySelector("h2");
  const title = (titleEl ? plainText(titleEl) : document.title).replace(/\s+/g, " ").trim() || "SnapInsight page";
  // 1. everything, not just what has scrolled into view
  const loaders = [...src.querySelectorAll(".automore")].filter(a => a.loadAll && !a.isDone());
  let capped = false;
  for (const a of loaders) { say("Loading every row for the file…"); if (a.everything) continue; await a.loadAll(50000); if (!a.isDone()) capped = true; }
  // 2. a copy without controls
  const filters = [...src.querySelectorAll(".facets, .tools, .pills")].flatMap(box => [...box.querySelectorAll('.dd, input[type="search"], .tchip[aria-pressed="true"], .seg button[aria-pressed="true"], [role="tab"][aria-selected="true"], input[type="checkbox"]:checked')])
    .map(c => c.matches("input[type=search]") ? (c.value ? `text “${c.value}”` : "") : c.matches("input[type=checkbox]") ? plainText(c.closest("label") || c) : (c.querySelector(".dl") || c).textContent.replace(/\s+/g, " ").trim())
    .filter(t => t && !/^(All\b|Any\b|Anyone\b|Everyone\b|Everything\b|Audio and video$)/.test(t));
  const drawings = [...src.querySelectorAll("canvas")];
  const copy = src.cloneNode(true);
  for (const a of loaders) if (a.everything) {                 // a conversation is written for the file, not drawn on the screen first
    const { rows, all } = await a.everything(50000); if (!all) capped = true;
    copy.querySelector(".msgs").replaceChildren(rows);
  }
  const refs = [], refIndex = new Map();
  [...copy.querySelectorAll(".provbtn")].forEach(b => {
    const s = b.dataset.src; if (!s) { b.remove(); return; }
    if (!refIndex.has(s)) { refs.push(s); refIndex.set(s, refs.length); }
    const sup = document.createElement("sup"); sup.className = "ref"; sup.textContent = "[" + refIndex.get(s) + "]"; sup.title = s; b.replaceWith(sup);
  });
  [...copy.querySelectorAll("canvas")].forEach((c, i) => { const im = document.createElement("img"); im.src = drawings[i].toDataURL("image/png"); im.style.maxWidth = "100%"; c.replaceWith(im); });
  copy.querySelectorAll("button, input, select, .dd, .automore, .pager, .facets, .tools, .pills, .seg, .busybar, .skel, .subnav, .stepper, .iconbtn, .actions, .ddpop, script, .vplay").forEach(x => x.remove());
  copy.querySelectorAll("a").forEach(a => { a.removeAttribute("href"); a.removeAttribute("onclick"); });
  copy.querySelectorAll("[role=button],[tabindex]").forEach(x => { x.removeAttribute("role"); x.removeAttribute("tabindex"); });
  copy.querySelectorAll("details").forEach(d => d.setAttribute("open", ""));
  copy.querySelectorAll(".clamp").forEach(c => c.classList.remove("clamp"));
  copy.querySelectorAll(".more").forEach(c => c.remove());
  // 3. pictures travel inside the file
  copy.querySelectorAll("img").forEach(im => { im.loading = "eager"; });
  const imgs = embed ? [...copy.querySelectorAll("img")] : [];
  let bytes = 0, left = 0;
  for (let i = 0; i < imgs.length; i++) {
    const el = imgs[i];
    if (i % 20 === 0) say(`Embedding pictures… ${i} of ${imgs.length}`);
    try {
      const u = el.src; if (!u || u.startsWith("data:")) continue;
      if (bytes > 80e6) { left++; el.replaceWith(document.createTextNode("[picture not embedded: file size limit]")); continue; }
      const r = await fetch(u); if (!r.ok) throw new Error("x");
      const blob = await r.blob(); bytes += blob.size; el.src = await blobToDataUrl(blob); el.removeAttribute("srcset");
    } catch (_) { el.replaceWith(document.createTextNode("[picture not available]")); }
  }
  copy.querySelectorAll("video").forEach(v => v.replaceWith(document.createTextNode("[video: see the case for the file]")));
  // 4. the document
  const css = await (await fetch("/app.css")).text();
  const o = typeof OV !== "undefined" && OV ? OV : await api("/api/overview");
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const tzLabel = TZ === "utc" ? "UTC" : TZ === "device" ? "the time zone recorded by the device" + (DEVICE_TZ ? ` (${DEVICE_TZ})` : "") : "this computer's time zone";
  const head = `<header class="xhead"><div class="xbrand">SnapInsight ${esc(o.app_version || "")} · page export</div><h1>${esc(title)}</h1>
<dl class="kv"><dt>Exported</dt><dd>${esc(new Date().toISOString().replace("T", " ").slice(0, 19))} UTC</dd>
<dt>Times shown in</dt><dd>${esc(tzLabel)}</dd>
<dt>Account owner</dt><dd>${esc((o.owner || {}).name || "")}${(o.owner || {}).username ? " (@" + esc(o.owner.username) + ")" : ""}</dd>
<dt>Evidence seal (SHA-256)</dt><dd class="mono">${esc(o.meta.evidence_seal_sha256 || "")}</dd>
<dt>Evidence</dt><dd class="mono">${esc((o.archive && o.archive.archive) || o.meta.evidence_root || "")}</dd>
${filters.length ? `<dt>Filters in effect</dt><dd>${esc([...new Set(filters)].join(" · "))}</dd>` : ""}
<dt>View</dt><dd class="mono">${esc(location.hash || "#/overview")}</dd></dl>
${capped ? '<p class="note">This list was longer than the export limit of 50,000 rows; the file holds the first 50,000.</p>' : ""}${left ? `<p class="note">${left} pictures were left out to keep the file under about 80 MB.</p>` : ""}</header>`;
  const foot = refs.length ? `<section class="xrefs"><h2>Sources</h2><p class="faint">Each number in the page points to the evidence record the value was read from.</p><ol>${refs.map(r => `<li class="mono">${esc(r)}</li>`).join("")}</ol></section>` : "";
  const extra = `html,body{height:auto;overflow:visible;background:#fff}body{padding:28px 34px;max-width:1500px;margin:0 auto}
.page,.thread,.msgs,.tablewrap,.main{height:auto!important;max-height:none!important;overflow:visible!important;padding:0}
.xhead{border-bottom:2px solid var(--ink);margin-bottom:22px;padding-bottom:14px}.xbrand{font:600 12px var(--mono);color:var(--ink-3);letter-spacing:.04em;text-transform:uppercase}
.xhead h1{margin:6px 0 12px;font-size:26px}.xrefs{margin-top:32px;border-top:1px solid var(--rule);padding-top:8px}.xrefs li{font-size:11.5px;overflow-wrap:anywhere;margin:2px 0}
sup.ref{font:600 10px var(--mono);color:var(--accent);margin-left:2px}.page-head h1{display:none}.basis{opacity:1!important}
table.t th{position:static}.chats{display:block}.thread{border:0}.msgs{background:none}
@media print{body{padding:0}.tile,.bubble,tr,.panel{break-inside:avoid}.day,h2,h3,thead{break-after:avoid}
*{box-shadow:none!important;text-shadow:none!important;filter:none!important;backdrop-filter:none!important}}`;       // blurred edges take most of the time a PDF needs
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${esc(title)} — SnapInsight</title><style>${css}\n${extra}</style></head><body class="show-sources export">${head}${copy.outerHTML}${foot}</body></html>`;
  const name = "snapinsight_" + (location.hash.replace(/^#\/?/, "").replace(/[^A-Za-z0-9_-]+/g, "_").slice(0, 60) || "overview") + "_" + new Date().toISOString().slice(0, 10) + ".html";
  return { html, name };
}
async function exportPageHtml() {
  const note = h("div", { class: "toast", role: "status" }, "Preparing the HTML file…"); document.body.append(note);
  try {
    const { html, name } = await pageDocument(true, t => { note.textContent = t; });
    const a = h("a", { href: URL.createObjectURL(new Blob([html], { type: "text/html" })), download: name }); document.body.append(a); a.click(); a.remove();
    note.remove(); toast(`Saved as ${name}`);
  } catch (e) { note.remove(); toast("The page could not be saved: " + e.message); }
}

// ------------------------------------------------------------------ Calendar page
const CAL = { ym: null, day: null, person: "", conv: "" };
async function vCalendar(args) {
  const q = Object.fromEntries(new URLSearchParams((location.hash.split("?")[1] || "")));
  if (q.person !== undefined) CAL.person = q.person; if (q.conv !== undefined) CAL.conv = q.conv;
  const scope = {}; if (CAL.person) scope.person = CAL.person; if (CAL.conv) scope.conv = CAL.conv;
  const d = await calendarData(scope);
  if (!d.last) return page(head("Calendar", "Activity by day."), h("div", { class: "empty-state" }, h("h3", null, "Nothing dated in this case"), "No message, call or event with a usable date was found."));
  const arg = (args[0] || "").split("?")[0];
  if (/^\d{4}-\d{2}-\d{2}$/.test(arg)) { CAL.day = arg; CAL.ym = arg.slice(0, 7); }
  else if (/^\d{4}-\d{2}$/.test(arg)) { CAL.ym = arg; if (CAL.day && CAL.day.slice(0, 7) !== arg) CAL.day = null; }
  if (!CAL.ym) CAL.ym = d.last.slice(0, 7);
  const [y, m] = CAL.ym.split("-").map(Number);
  const go = (ym, day) => { location.hash = "#/calendar/" + (day || ym); };
  const years = []; for (let i = +d.first.slice(0, 4); i <= +d.last.slice(0, 4); i++) years.push(i);
  const peak = Math.max(1, d.max);
  const level = v => { const t = dayTotal(v); return !t ? 0 : t >= peak * .5 ? 4 : t >= peak * .2 ? 3 : t >= peak * .06 ? 2 : 1; };
  // year overview: twelve small months
  const yearStrip = h("div", { class: "cal-year", "aria-label": `Year ${y}` }, MONTHS_L.map((name, i) => {
    const mm = i + 1, cells = monthCells(y, mm), key = `${y}-${pad2(mm)}`;
    const tot = cells.reduce((a, c) => a + (c ? dayTotal(d.days[dayKey(y, mm, c)]) : 0), 0);
    return h("button", { type: "button", class: "cal-mini" + (mm === m ? " cur" : ""), title: `${name} ${y}: ${fmtN(tot)} messages and calls`, onclick: () => go(key) },
      h("span", { class: "mn" }, name.slice(0, 3)), h("span", { class: "mg" }, cells.map(c => h("i", { class: c ? "l" + level(d.days[dayKey(y, mm, c)]) : "x" }))), h("span", { class: "mt" }, tot ? fmtN(tot) : "–"));
  }));
  const cells = monthCells(y, m);
  const grid = h("div", { class: "cal-grid", role: "grid", "aria-label": `${MONTHS_L[m - 1]} ${y}` }, WEEKDAYS.map(n => h("div", { class: "cal-dow" }, n)),
    cells.map(c => {
      if (!c) return h("div", { class: "cal-x" });
      const k = dayKey(y, m, c), v = d.days[k] || {};
      const has = dayTotal(v) || v.events || v.places;
      return h(has ? "button" : "div", { type: has ? "button" : null, class: "cal-day l" + level(v) + (k === CAL.day ? " sel" : "") + (has ? "" : " empty"), "aria-label": `${fmtDayKey(k, true)}: ${fmtN(v.messages || 0)} messages, ${fmtN(v.calls || 0)} calls`, onclick: has ? () => go(CAL.ym, k) : null },
        h("span", { class: "dn" }, String(c)),
        v.messages ? h("span", { class: "dm" }, fmtN(v.messages), h("small", null, v.messages === 1 ? " message" : " messages")) : null,
        h("span", { class: "dx" }, v.calls ? h("span", { class: "tag" }, icon("phone"), fmtN(v.calls)) : null, v.snaps ? h("span", { class: "tag" }, icon("camera"), fmtN(v.snaps)) : null,
          v.recovered ? h("span", { class: "tag rec", title: `${fmtN(v.recovered)} recovered messages` }, fmtN(v.recovered) + " rec.") : null));
    }));
  const prev = m === 1 ? `${y - 1}-12` : `${y}-${pad2(m - 1)}`, next = m === 12 ? `${y + 1}-01` : `${y}-${pad2(m + 1)}`;
  const monthTot = cells.reduce((a, c) => { const v = c ? d.days[dayKey(y, m, c)] : null; if (v) { a.m += v.messages || 0; a.c += v.calls || 0; a.r += v.recovered || 0; a.d += dayTotal(v) ? 1 : 0; } return a; }, { m: 0, c: 0, r: 0, d: 0 });
  const who = CAL.person ? (await api("/api/person", { id: CAL.person }).catch(() => null)) : null;
  const scopeNote = CAL.person || CAL.conv ? h("div", { class: "banner", style: "border-style:solid;border-color:var(--accent-line);background:var(--accent-soft)" },
    h("div", null, CAL.person ? ["Only messages sent by and calls with ", h("a", { href: "#/person/" + CAL.person }, who && who.user ? (who.user.display_name || who.user.username || "this person") : "this person"), "."] : "Only this conversation."),
    h("button", { class: "btn sm", onclick: () => { CAL.person = ""; CAL.conv = ""; location.hash = "#/calendar/" + CAL.ym; } }, "Show everything")) : null;
  const dayPane = h("section", { class: "cal-daypane", "aria-live": "polite" });
  if (CAL.day) fillDay(dayPane, CAL.day, d.days[CAL.day] || {}, scope);
  else dayPane.append(h("div", { class: "empty-state" }, h("h3", null, "Choose a day"), "Pick a day in the month to see every message, call and event recorded on it, in order."));
  return page(head("Calendar", "Activity by day. Choose a day to read everything recorded on it.",
      h("select", { class: "field", "aria-label": "Year", onchange: e => go(`${e.target.value}-${pad2(m)}`) }, years.map(i => h("option", { value: i, selected: i === y }, String(i)))),
      h("button", { class: "btn", onclick: () => go(d.last.slice(0, 7), d.last) }, "Last active day"), h("button", { class: "btn", onclick: () => go(d.first.slice(0, 7), d.first) }, "First active day")),
    scopeNote, yearStrip,
    h("div", { class: "cal-wrap" },
      h("section", { class: "cal-month" }, h("div", { class: "cal-nav" }, h("button", { class: "iconbtn", "aria-label": "Previous month", onclick: () => go(prev) }, icon("left")),
          h("h2", null, `${MONTHS_L[m - 1]} ${y}`), h("button", { class: "iconbtn", "aria-label": "Next month", onclick: () => go(next) }, icon("right")),
          h("span", { style: "flex:1" }), h("span", { class: "faint" }, monthTot.d ? `${fmtN(monthTot.m)} messages · ${fmtN(monthTot.c)} calls · ${fmtN(monthTot.r)} recovered · ${monthTot.d} active days` : "Nothing recorded this month")),
        grid),
      dayPane));
}
async function fillDay(pane, key, v, scope) {
  pane.replaceChildren(h("div", { class: "skel" }), h("div", { class: "skel" }));
  const kinds = { all: "Everything", message: "Messages", Calls: "Calls" };
  let text = "";
  const d = await api("/api/timeline", { from: dayStartMs(key), to: dayEndMs(key), limit: 50000, person: scope.person, conv: scope.conv });
  let filter = d.items.some(e => e.kind === "message") ? "message" : "all";       // conversations first; the technical entries are one tap away
  const list = h("div", { class: "cal-list" });
  const draw = () => {
    const items = d.items.filter(e => (filter === "all" || (filter === "message" ? e.kind === "message" : e.category === filter)) && (!text || ((e.title || "") + " " + (e.detail || "")).toLowerCase().includes(text.toLowerCase())))
      .slice().sort((a, b) => a.ts - b.ts);
    let lastHour = null; const out = [];
    for (const e of items) {
      const hr = fmtTime(e.ts).slice(0, 2);
      if (hr !== lastHour) { out.push(h("div", { class: "cal-hour" }, hr + ":00")); lastHour = hr; }
      const open = e.conv_id ? () => { if (String(e.ref || "").startsWith("msg:")) CHAT.msg = +e.ref.slice(4); location.hash = "#/chats/" + e.conv_id; } : null;
      out.push(h("div", { class: "cal-ev" + (e.recovered ? " rec" : "") + (open ? " link" : ""), role: open ? "button" : null, tabindex: open ? 0 : null, onclick: open, onkeydown: open ? ev => { if (ev.key === "Enter") open(); } : null },
        h("span", { class: "tm" }, fmtTime(e.ts)), h("span", { class: "tt" }, e.title || e.kind, e.recovered ? h("span", { class: "stamp" }, "RECOVERED") : null),
        e.detail ? h("span", { class: "dt" }, e.detail) : null, e.source ? provBtn(e.source) : null));
    }
    list.replaceChildren(...(out.length ? out : [h("p", { class: "faint" }, "Nothing matches on this day.")]));
    count.textContent = `${fmtN(items.length)} of ${fmtN(d.items.length)} entries`;
  };
  const count = h("span", { class: "faint", style: "font-size:12.5px" });
  const cats = [...new Set(d.items.map(e => e.kind === "message" ? "message" : e.category))];
  pane.replaceChildren(h("div", { class: "cal-dayhead" }, h("h2", null, fmtDayKey(key, true)),
      h("span", { class: "faint" }, [v.messages ? `${fmtN(v.messages)} messages` : null, v.calls ? `${fmtN(v.calls)} calls` : null, v.recovered ? `${fmtN(v.recovered)} recovered` : null, v.places ? `${fmtN(v.places)} places` : null].filter(Boolean).join(" · "))),
    h("div", { class: "facets" }, segControl([["all", "Everything", d.items.length], ...cats.map(c => [c, c === "message" ? "Messages" : c, d.items.filter(e => (c === "message" ? e.kind === "message" : e.category === c)).length])], filter, val => { filter = val; draw(); }, "Kind"),
      searchBox("", val => { text = val; draw(); }, "Find on this day", 200), count,
      h("a", { class: "btn sm", style: "margin-left:auto", href: "#/timeline" , onclick: () => { if (typeof TL !== "undefined") { TL.from = dayStartMs(key); TL.to = dayEndMs(key); } } }, "Open in Timeline")),
    list);
  draw();
}
VIEWS.calendar = vCalendar;


// ------------------------------------------------------------------ "More filters" popover
// One button that holds the less-used filters, so a filter bar stays on one or two rows.  items: [{ el, active }]
function moreFilters(items, label = "Filters") {
  const n = items.filter(x => x && x.active).length;
  const btn = h("button", { type: "button", class: "field dd morefilters" + (n ? " on" : ""), "aria-haspopup": "dialog", "aria-expanded": "false" },
    icon("filter"), h("span", { class: "dl" }, n ? `${label} · ${n}` : label));
  let pop = null;
  const close = () => { if (pop) { pop.remove(); pop = null; btn.setAttribute("aria-expanded", "false"); document.removeEventListener("mousedown", out, true); document.removeEventListener("keydown", esc, true); } };
  const out = e => { if (pop && !pop.contains(e.target) && !btn.contains(e.target)) close(); };
  const esc = e => { if (e.key === "Escape") { e.stopPropagation(); close(); btn.focus(); } };
  btn.addEventListener("click", () => {
    if (pop) { close(); return; }
    pop = h("div", { class: "mfpop", role: "dialog", "aria-label": label }, items.filter(Boolean).map(x => x.el));
    document.body.append(pop);
    const r = btn.getBoundingClientRect();
    pop.style.left = Math.max(8, Math.min(r.left, innerWidth - pop.offsetWidth - 8)) + "px";
    pop.style.top = (r.bottom + 4) + "px";
    btn.setAttribute("aria-expanded", "true");
    document.addEventListener("mousedown", out, true); document.addEventListener("keydown", esc, true);
  });
  return btn;
}


// A small action menu: one button, a list of actions under it (keyboard: Enter/Space opens, arrows move, Esc closes).
function menuButton(label, iconName, items, title) {
  const btn = h("button", { type: "button", class: "btn sm", "aria-haspopup": "menu", "aria-expanded": "false", title: title || null }, icon(iconName), label, icon("down"));
  btn.addEventListener("click", e => {
    e.stopPropagation();
    if (document.querySelector(".ctx[data-for='" + label + "']")) { document.querySelector(".ctx").remove(); btn.setAttribute("aria-expanded", "false"); return; }
    document.querySelector(".ctx")?.remove();
    const r = btn.getBoundingClientRect();
    const m = h("div", { class: "ctx", role: "menu", "data-for": label },
      items.filter(Boolean).map(it => h("button", { role: "menuitem", disabled: it.disabled || null, title: it.title || null,
        onclick: () => { m.remove(); btn.setAttribute("aria-expanded", "false"); it.onclick(); } }, it.label, it.sub ? h("small", null, it.sub) : null)));
    document.body.append(m);
    m.style.left = Math.max(8, Math.min(r.right - m.offsetWidth, innerWidth - m.offsetWidth - 8)) + "px";
    m.style.top = (r.bottom + 4) + "px";
    btn.setAttribute("aria-expanded", "true");
    const bs = [...m.querySelectorAll("button:not([disabled])")]; bs[0]?.focus();
    m.addEventListener("keydown", ev => {
      const i = bs.indexOf(document.activeElement);
      if (ev.key === "ArrowDown") { ev.preventDefault(); bs[(i + 1) % bs.length].focus(); }
      if (ev.key === "ArrowUp") { ev.preventDefault(); bs[(i - 1 + bs.length) % bs.length].focus(); }
      if (ev.key === "Escape") { m.remove(); btn.setAttribute("aria-expanded", "false"); btn.focus(); }
    });
    setTimeout(() => document.addEventListener("mousedown", function x(ev) { if (!m.contains(ev.target)) { m.remove(); btn.setAttribute("aria-expanded", "false"); document.removeEventListener("mousedown", x, true); } }, true), 0);
  });
  return btn;
}

// ------------------------------------------------------------------ export package dialog
async function exportDialog(preset = {}) {
  const list = (CHAT.list || await api("/api/conversations")).conversations.filter(c => c.message_count || c.recovered_count);
  const pick = new Set(preset.convs || []);
  if (!pick.size && !preset.convs) list.forEach(c => pick.add(c.conv_id));
  let q = "", range = { from: "", to: "" };
  const dlg = h("dialog", { class: "confirm exportdlg", "aria-label": "Export an HTML package" });
  const rows = h("div", { class: "exlist" });
  const count = h("span", { class: "fcount" });
  const drawList = () => {
    const ql = q.toLowerCase();
    rows.replaceChildren(...list.filter(c => !ql || (c.display || "").toLowerCase().includes(ql) || (c.participants || []).some(p => (p.username || "").toLowerCase().includes(ql))).map(c =>
      h("label", { class: "exrow" }, h("input", { type: "checkbox", checked: pick.has(c.conv_id), onchange: e => { e.target.checked ? pick.add(c.conv_id) : pick.delete(c.conv_id); upd(); } }),
        avatar(c.display, c.conv_id, false, convPic(c)), h("span", { class: "nm" }, c.display),
        h("span", { class: "faint" }, `${fmtN((c.message_count || 0) + (c.recovered_count || 0))} messages` + (c.recovered_count ? ` · ${fmtN(c.recovered_count)} recovered` : "") + (c.unopened ? ` · ${fmtN(c.unopened)} not opened` : "")))));
    upd();
  };
  const upd = () => { count.textContent = `${fmtN(pick.size)} of ${fmtN(list.length)} conversations chosen`; go.disabled = !pick.size; };
  const quick = (label, fn) => h("button", { type: "button", class: "btn sm", onclick: () => { pick.clear(); list.filter(fn).forEach(c => pick.add(c.conv_id)); drawList(); } }, label);
  const media = h("input", { type: "checkbox", checked: true }), rec = h("input", { type: "checkbox", checked: true }), zip = h("input", { type: "checkbox" });
  const examiner = h("input", { class: "field", type: "text", placeholder: "Examiner name (optional)", "aria-label": "Examiner name", value: localStorage.getItem("si.examiner") || "" });
  const status = h("div", { class: "exstatus", role: "status" });
  const go = h("button", { class: "btn primary", onclick: async () => {
    localStorage.setItem("si.examiner", examiner.value);
    go.disabled = true;
    try {
      await post("/api/export_package", { convs: [...pick], from: range.from ? dayStartMs(range.from) : "", to: range.to ? dayEndMs(range.to) : "",
        media: media.checked, recovered: rec.checked, zip: zip.checked, tz: tzRules(), tzlabel: TZ === "utc" ? "UTC" : (tzName() || "this computer's time zone"), examiner: examiner.value });
    } catch (e) { status.replaceChildren(h("div", { class: "err" }, e.message)); go.disabled = false; return; }
    const poll = async () => {
      const j = await api("/api/export_status");
      if (j.running) { status.replaceChildren(h("div", { class: "progress" }, h("i", { class: "indet" })), h("span", null, j.step || "Working…")); setTimeout(poll, 700); return; }
      if (j.error) { status.replaceChildren(h("div", { class: "err" }, "The export failed: " + j.error)); go.disabled = false; return; }
      const r = j.result || {};
      status.replaceChildren(h("div", { class: "exdone" }, icon("shield"), h("div", null, h("b", null, "Export written"),
        h("div", { class: "mono", style: "font-size:12px;overflow-wrap:anywhere" }, r.zip || r.path),
        h("div", { class: "faint" }, `${fmtN(r.conversations)} conversations · ${fmtN(r.messages)} messages · ${fmtN(r.media)} media files · ${fmtBytes(r.bytes)} · manifest SHA-256 ${String(r.manifest_sha256 || "").slice(0, 16)}…`))),
        h("div", { style: "display:flex;gap:8px;margin-top:8px" },
          h("button", { class: "btn", onclick: () => fetch("/__native/open?what=index&path=" + encodeURIComponent(r.path)).then(x => { if (!x.ok) { copyText(r.path + "\\index.html", "Path copied: open index.html in a browser"); } }) }, icon("eye"), "Open the export"),
          h("button", { class: "btn", onclick: () => fetch("/__native/open?what=folder&path=" + encodeURIComponent(r.path)).then(x => { if (!x.ok) copyText(r.path, "Folder path copied"); }) }, icon("stack"), "Show the folder")));
      go.textContent = "Export again"; go.disabled = false;
    };
    poll();
  } }, icon("download"), "Write the export");
  dlg.append(h("div", { class: "dc" }, h("h3", null, "Export an HTML package"),
      h("p", { class: "faint", style: "margin:0 0 10px" }, "A folder of pages that opens in any browser: each conversation as it looked, with who opened, saved and saw each message, recovered records marked, a forensic record under every message, media copied in, and a SHA-256 manifest of every file."),
      h("div", { class: "facets", style: "margin-bottom:8px" }, searchBox("", v => { q = v; drawList(); }, "Find a conversation", 200),
        quick("All", () => true), quick("None", () => false), quick("One-to-one", c => c.kind !== "Group"), quick("Groups", c => c.kind === "Group"),
        quick("With recovered", c => c.recovered_count), quick("With unopened", c => c.unopened), count),
      rows,
      h("div", { class: "facets", style: "margin-top:10px" }, dateRange({ value: range, onchange: v => { range = { from: v.from, to: v.to }; } }),
        h("label", { class: "mfrow" }, media, "Copy media files"), h("label", { class: "mfrow" }, rec, "Include recovered records"), h("label", { class: "mfrow" }, zip, "Also write a ZIP"), examiner),
      h("p", { class: "faint", style: "font-size:12px;margin:4px 0 0" }, `Times will be written in the zone selected at the top (${TZ === "utc" ? "UTC" : tzName() || "this computer"}); every message record also gives UTC.`),
      status),
    h("div", { class: "da" }, h("button", { class: "btn", onclick: () => { dlg.close(); dlg.remove(); } }, "Close"), go));
  dlg.addEventListener("cancel", e => { e.preventDefault(); dlg.close(); dlg.remove(); });
  document.body.append(dlg); dlg.showModal(); drawList();
}


// ------------------------------------------------------------------ Bitmoji & AI
function selfiePartUrl(rel, kind) { return "/selfie_part?rel=" + encodeURIComponent(rel) + "&kind=" + kind; }
// A Cameo is cached as numbered still frames.  Play them in order; the app does not store the frame rate.
function flipbook(frames, { fps = 25, autoplay = false } = {}) {
  const img = h("img", { src: fileUrl(frames[0]), alt: "Cameo frame" });
  const pos = h("input", { type: "range", min: 0, max: frames.length - 1, value: 0, "aria-label": "Frame" });
  const lab = h("span", { class: "mono faint" }, `1 / ${frames.length}`);
  const cache = frames.map(f => { const i = new Image(); i.src = fileUrl(f); return i; });
  let i = 0, timer = 0;
  const show = n => { i = (n + frames.length) % frames.length; img.src = cache[i].src; pos.value = i; lab.textContent = `${i + 1} / ${frames.length}`; };
  const play = () => { if (timer) return; btn.replaceChildren(icon("pause")); btn.setAttribute("aria-label", "Pause"); timer = setInterval(() => show(i + 1), 1000 / fps); };
  const stop = () => { clearInterval(timer); timer = 0; btn.replaceChildren(icon("play")); btn.setAttribute("aria-label", "Play"); };
  const btn = h("button", { class: "btn sm", "aria-label": "Play", onclick: () => timer ? stop() : play() }, icon("play"));
  pos.addEventListener("input", () => { stop(); show(+pos.value); });
  const el = h("div", { class: "flip" }, h("div", { class: "fv" }, img), h("div", { class: "fc" }, btn, pos, lab,
    h("button", { class: "btn sm", "aria-label": "Previous frame", onclick: () => { stop(); show(i - 1); } }, icon("left")), h("button", { class: "btn sm", "aria-label": "Next frame", onclick: () => { stop(); show(i + 1); } }, icon("right"))));
  if (autoplay) setTimeout(play, 300);
  const obs = new MutationObserver(() => { if (!el.isConnected) { stop(); obs.disconnect(); } }); obs.observe(document.body, { childList: true, subtree: true });
  el.frameRel = () => frames[i];
  return el;
}
async function vAI() {
  const d = await api("/api/ai_bitmoji");
  const s0 = d.selfies[0];
  const reg = (d.registry || {}).values || {};
  const gone = [...new Set(d.selfie_log.filter(x => !x.on_device).map(x => x.file))];
  const selfieBox = s0 ? h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, "My Selfie: the photo Cameos are made from"), h("span", { style: "flex:1" }), provBtn(s0.rel, "File")),
    h("div", { class: "pb selfie" },
      h("div", { class: "spics" }, s0.parts.map(p => h("figure", null, h("a", { href: "#", onclick: e => { e.preventDefault(); sheet(p.label, h("div", { class: "viewer" }, h("img", { src: selfiePartUrl(s0.rel, p.kind), alt: p.label }))); } },
          h("img", { src: selfiePartUrl(s0.rel, p.kind), alt: p.label, class: p.kind === "png" ? "cut" : "" })), h("figcaption", null, p.label)))),
      h("dl", { class: "kv fit" },
        h("dt", null, "Stored as"), h("dd", null, h("span", { class: "mono" }, s0.rel), h("div", { class: "faint", style: "font-size:12px" }, `${fmtBytes(s0.size)} · one file holding the photo (JPEG at byte ${s0.parts[0] ? s0.parts[0].offset : "?"}), face landmarks, and a segmentation mask the app computed (PNG at byte ${s0.parts[1] ? s0.parts[1].offset : "?"})`), basis("DATA")),
        s0.parts.map(p => [h("dt", null, p.label + " SHA-256"), h("dd", { class: "mono", style: "font-size:11.5px" }, p.sha256)]),
        d.registry ? [h("dt", null, "Where it came from"), h("dd", null, reg.source === "GALLERY" ? "Picked from the phone's gallery" : (reg.source || "not stored"), " ", basis("SCHEMA"), " ", provBtn(d.registry.source))] : null,
        d.registry ? [h("dt", null, "What the app recorded about the face"), h("dd", null, [reg.countOfPerson != null ? `${reg.countOfPerson} person` : null, reg.gender ? `gender ${String(reg.gender).toLowerCase()}` : null, reg.isProcessed ? "processed" : null, reg.isFriend ? "a friend's selfie" : "the owner's own"].filter(Boolean).join(" · "), " ", basis("SCHEMA"))] : null))) : null;
  const logBox = d.selfie_log.length ? h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, "Selfies used over time")),
    h("div", { class: "pb" }, h("p", { style: "margin:0 0 8px" }, `The app logged ${fmtN(d.selfie_log.length)} uses of ${fmtN(new Set(d.selfie_log.map(x => x.file)).size)} different selfie files.` + (gone.length ? ` ${fmtN(gone.length)} of them are no longer on the phone: they were replaced or deleted, and only their names remain.` : ""), " ", basis("DATA")),
      h("div", { class: "tablewrap", style: "max-height:280px" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", { class: "num" }, "Order"), h("th", null, "Selfie file"), h("th", null, "On the phone"), h("th", null, ""))),
        h("tbody", null, d.selfie_log.map(x => h("tr", null, h("td", { class: "num" }, x.n), h("td", { class: "mono" }, x.file), h("td", null, x.on_device ? h("span", { class: "chip ok" }, "yes") : h("span", { class: "chip warn" }, "no, file gone")), h("td", null, provBtn(x.source))))))),
      h("p", { class: "faint", style: "font-size:12px;margin:8px 0 0" }, "The log keeps the order of use, not the time."))) : null;
  const cameoTiles = d.cameos.map(c => h("button", { class: "tile cameo", onclick: () => {
      const fb = flipbook(c.frames, { autoplay: true });
      sheet("Cameo made with the owner's selfie", fb,
        h("dl", { class: "kv" }, h("dt", null, "Frames cached"), h("dd", null, fmtN(c.count) + (c.count < 10 ? " (a preview, not the full Cameo)" : "")),
          h("dt", null, "Folder"), h("dd", { class: "mono", style: "font-size:11.5px" }, c.folder),
          c.lens_ids.length ? [h("dt", null, "Lens IDs in the name"), h("dd", { class: "mono" }, [...new Set(c.lens_ids)].join(", "), " ", basis("INFER"))] : null,
          h("dt", null, "Playback"), h("dd", { class: "faint" }, "The frame rate is not stored; the frames are played at 25 per second.")),
        h("div", { style: "display:flex;gap:8px" }, h("button", { class: "btn", onclick: () => provSheet(fb.frameRel()) }, icon("link"), "Trace this frame"), h("a", { class: "btn", href: fileUrl(c.frames[0]) + "&dl=1" }, icon("download"), "Export first frame")));
    } }, h("div", { class: "im" }, h("img", { src: thumbUrl(c.frames[Math.floor(c.frames.length / 3)]), alt: "", loading: "lazy" }), h("span", { class: "vplay", "aria-hidden": "true" }, icon("play")), h("span", { class: "imbadge" }, fmtN(c.count) + " frames")),
    h("div", { class: "cap" }, h("div", { style: "font-weight:600" }, c.count < 10 ? "Preview" : "Cameo"), h("div", { class: "faint" }, c.lens_ids.length ? "two-person template" : "")) ));
  const b = d.bitmoji || {};
  const fact = f => ({ bitmojiAvatarId: "Avatar ID", bitmojiSelfieId: "Selfie pose ID", bitmojiSceneId: "Profile scene ID", bitmojiBackgroundId: "Profile background ID", bitmojiBackgroundUrl: "Background address", petName: "Pet name", petUrl: "Pet picture address", shouldShowPetInChat: "Pet shown in chat", bitmojiAvatarMetadata: "Avatar details" })[f] || f;
  const picTiles = (b.pictures || []).map(p => h("figure", { class: "bm" }, h("img", { src: fileUrl(p.relpath), alt: p.kind, loading: "lazy" }), h("figcaption", null, p.kind.replace("Bitmoji ", "").replace(" (owner)", ""))));
  const bitmojiBox = h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, "The owner's Bitmoji")),
    h("div", { class: "pb" }, picTiles.length ? h("div", { class: "bmgrid" }, picTiles) : h("p", { class: "faint" }, "No rendered Bitmoji of the owner is cached."),
      h("dl", { class: "kv fit", style: "margin-top:12px" }, (b.facts || []).map(f => [h("dt", null, fact(f.field)), h("dd", { class: /Id$|Url$/.test(f.field) ? "mono" : "" }, f.field === "shouldShowPetInChat" ? (String(f.value) === "1" ? "Yes" : "No") : f.value, " ", basis("SCHEMA"), " ", provBtn(f.source))])),
      h("p", { class: "faint", style: "font-size:12px;margin:8px 0 0" }, `Renders are tied to the owner through the avatar ID in each cached file's index entry. ${fmtN((b.backgrounds || []).length)} Bitmoji background images and ${fmtN(b.stickers || 0)} Bitmoji stickers are cached; the index does not record which background ID each background image is, so the one in use is not singled out. The pet picture's cache entry was deleted.`)));
  const bgTiles = (b.backgrounds || []).map(r => h("figure", { class: "bm bg" }, h("img", { src: thumbUrl(r), alt: "Bitmoji background", loading: "lazy" })));
  const ai = d.my_ai;
  return page(head("Bitmoji & AI", "The owner's face as Snapchat's AI features use it: the My Selfie photo, the Cameos made from it, the Bitmoji, and the My AI chat. Each item links to the file or record it came from."),
    h("div", { class: "cols wide" }, selfieBox, logBox),
    h("h2", null, `Cameos made with the owner's face`, h("span", { class: "cnt", style: "margin-left:8px;font-size:12px;font-weight:500;color:var(--ink-3)" }, fmtN(d.cameos.length))),
    h("p", { class: "note", style: "margin:0 0 10px" }, `Cameos put the My Selfie face into short animated templates. The phone keeps each one it rendered as a folder of still frames; open one to play it.` + (d.catalog ? ` The app also holds a catalogue of ${fmtN(d.catalog.scenarios)} Cameo templates.` : "")),
    d.cameos.length ? h("div", { class: "grid gallery cameos" }, cameoTiles) : h("p", { class: "faint" }, "No rendered Cameo is cached."),
    h("div", { class: "cols wide", style: "margin-top:18px" }, bitmojiBox,
      h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, "Bitmoji backgrounds cached")), h("div", { class: "pb" }, bgTiles.length ? h("div", { class: "bmgrid" }, bgTiles) : h("p", { class: "faint" }, "None.")))),
    ai ? h("div", { class: "panel", style: "margin-top:18px" }, h("div", { class: "ph" }, h("h3", null, "My AI")), h("div", { class: "pb" },
      h("p", { style: "margin:0" }, `The owner has a conversation with Snapchat's chatbot: ${fmtN(ai.messages)} messages on the device. `, ai.conversations[0] ? h("a", { href: "#/chats/" + ai.conversations[0] }, "Open the conversation") : null))) : null);
}
VIEWS.ai = vAI;


// ------------------------------------------------------------------ shares, story replies, links, reactions
function personChip(w, label) {
  if (!w) return h("span", { class: "faint" }, "unknown user");
  return h("a", { class: "pchip", href: "#/person/" + w.id, onclick: e => e.stopPropagation(), title: w.username ? "@" + w.username : w.id },
    avatar(w.name, w.id, false, w.avatar), h("span", null, w.owner ? "the owner" : w.name), label ? h("span", { class: "faint" }, label) : null);
}
// One line above the media/text of a shared item or a story reply, saying what it is and whose it is.
function shareCard(m, owner) {
  const s = m.details && m.details.share; if (!s) return null;
  const by = s.author_who || s.poster_who;
  let line;
  if (s.type === "story_reply") line = [icon("reply"), "Replied to a story by", personChip(by)];
  else if (s.type === "story_snap") line = [icon("eye"), "A snap from a story by", personChip(by),
    by && m.sender_id === owner && !by.owner ? h("span", { class: "faint" }, " · sent by the owner into the poster's own chat") : null];
  else if (s.type === "profile") line = [icon("user"), "Shared a profile: ", personChip(s.user_who)];
  else if (s.type === "map") line = [icon("map"), "Shared from Snap Map", s.lat != null ? h("span", { class: "mono" }, ` · ${s.lat.toFixed(4)}, ${s.lon.toFixed(4)}`) : null, s.media_type ? h("span", { class: "faint" }, " · " + s.media_type.toLowerCase()) : null];
  else if (s.type === "business") line = [icon("info"), "Content from a public account. The phone keeps no copy of what it was."];
  else if (s.type === "media_card") line = [icon("image"), "Shared photo or video ", basis("INFER")];
  else line = [icon("share"), s.label || "Shared item", (s.ids || []).length ? h("span", { class: "mono faint" }, " · " + s.ids[0]) : null];
  return h("div", { class: "sharecard" + (s.type === "story_reply" ? " reply" : "") }, line);
}
function shareFacts(s, source) {
  const row = (k, v) => v == null || v === "" ? null : [h("dt", null, k), h("dd", null, v)];
  return h("div", null, h("dl", { class: "kv" },
    row("Type", [s.label, " ", basis(s.basis || "INFER")]),
    row("Posted by", s.author_who || s.poster_who ? personChip(s.author_who || s.poster_who) : null),
    row("Profile", s.user_who ? personChip(s.user_who) : null),
    row("Reply text", s.reply_text),
    row("Story snap ID", s.story_snap_id ? h("span", { class: "mono", style: "font-size:11.5px;word-break:break-all" }, s.story_snap_id) : null),
    row("Map position", s.lat != null ? h("span", { class: "mono" }, `${s.lat}, ${s.lon}`, " ", h("button", { class: "btn sm", onclick: () => copyText(`${s.lat}, ${s.lon}`, "Position copied") }, icon("copy"), "Copy")) : null),
    row("Stored place value", s.place ? h("span", { class: "mono" }, s.place) : null),
    row("IDs", (s.ids || []).length ? h("span", { class: "mono" }, s.ids.join(" · ")) : null),
    row("Field", s.slot ? h("span", { class: "mono" }, s.slot) : null)),
    s.note ? h("p", { class: "faint", style: "font-size:11.5px;margin:8px 0 0" }, "How this was read: ", s.note, ".") : null,
    h("div", { style: "margin-top:6px" }, provBtn(source)));
}
// Web addresses stay text: this tool never opens them, so reading a case cannot contact a website.
const URL_SPLIT = /((?:https?:\/\/|www\.)[^\s<>"']+)/gi;
function linkify(text) {
  const parts = String(text).split(URL_SPLIT);
  if (parts.length === 1) return text;
  return parts.map((p, i) => i % 2 ? h("span", { class: "urltext", title: "Web address (not opened by this tool)" }, p) : p);
}
function hostOf(u) { try { return new URL(/^https?:/i.test(u) ? u : "http://" + u).hostname.replace(/^www\./, ""); } catch { return u; } }
function linkRow(links, full) {
  return h("div", { class: "linkrow" + (full ? " full" : "") }, links.map(u => h("div", { class: "lnk" }, icon("link"),
    h("span", { class: "host" }, hostOf(u)), full ? h("span", { class: "mono url" }, u) : null,
    h("button", { class: "btn sm", "aria-label": "Copy link " + u, title: "Copy the full address", onclick: e => { e.stopPropagation(); copyText(u, "Link copied"); } }, icon("copy"), full ? "Copy" : null))));
}
// Reactions: an emoji reaction stores the emoji; a built-in (Bitmoji) reaction stores only a type number that picks
// the animation (the app passes it to BitmojiChatReactionMetadata).  A type is drawn only when an example names it
// (type 1 is the heart); any other type is shown by its number, never guessed as an emoji.
function reactWhat(r) {
  if (r.emoji) return r.emoji;
  if (r.intention == null) return "reaction";
  return r.glyph && r.label ? `${r.label} (built-in reaction, type ${r.intention})` : "Bitmoji reaction, type " + r.intention;
}
function reactionChips(list) {
  const groups = new Map();
  for (const r of list) { const k = r.emoji || "b" + r.intention; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(r); }
  return h("div", { class: "reacts" }, [...groups.values()].map(g => {
    const names = g.map(r => r.who ? (r.who.owner ? "Owner" : r.who.name) : "unknown");
    return h("span", { class: "react", title: names.join(", ") + " · " + reactWhat(g[0]) },
      g[0].emoji || g[0].glyph ? h("span", { class: "emo" }, g[0].emoji || g[0].glyph) : h("span", { class: "bmr" }, icon("smile"), g[0].intention),
      h("span", null, g.length > 2 ? `${names[0].split(" ")[0]} +${g.length - 1}` : names.map(n => n.split(" ")[0]).join(", ")));
  }));
}
function reactionTable(list, source) {
  return h("div", null, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Who"), h("th", null, "Reaction"), h("th", { class: "num" }, "Reaction ID"))),
    h("tbody", null, list.map(r => h("tr", null, h("td", null, personChip(r.who)), h("td", null, r.emoji || r.glyph ? h("span", { style: "font-size:18px" }, r.emoji || r.glyph) : null, r.emoji ? null : " " + reactWhat(r), " ", basis(r.emoji || r.glyph ? "DATA" : "APK")), h("td", { class: "num mono" }, r.reaction_id ?? "—"))))),
    h("p", { class: "faint", style: "font-size:11.5px;margin:8px 0 0" }, "Message record, field 6.14: one entry per person, each with the user, the reaction and a reaction ID. No time is stored. A built-in (Bitmoji) reaction stores a type number that selects the animation; the app keeps no name for it on the phone. Type 1 is the heart (a reaction documented as a heart in a public reference image is stored as type 1); other types are shown by number. In a group every member's reaction is its own entry."),
    h("div", { style: "margin-top:6px" }, provBtn(source)));
}
// Header note for a chat with an account that was removed or deleted, with any likely new account.
// In a chat the note about another account is one line: expand it for the reasons, or close it (remembered per chat).
function accountNote(acc, opts = {}) {
  if (!acc) return null;
  const link = (acc.links || [])[0];
  if (opts.compact) {
    const key = "si.acctnote.closed." + (opts.key || "");
    const other = link ? (acc.removed ? link.new_who : link.old_who) : null;
    const strength = link ? h("span", { class: "chip " + (link.strength === "strong" ? "warn" : "") }, link.strength === "strong" ? "strong match" : "possible match") : null;
    const reopen = h("button", { class: "chip acctchip", type: "button", title: "Show the note about a related account",
      onclick: () => { localStorage.removeItem(key); reopen.replaceWith(full); } }, icon("info"), link ? "Related account" : "Removed account");
    const full = h("div", { class: "acctnote compact", role: "note" }, icon("info"),
      h("div", { class: "an-body" },
        acc.removed ? h("span", null, h("b", null, "Removed from friends, or deleted."), " ") : null,
        link ? [acc.removed && link.old === (link.old_who || {}).id ? "Probably now uses " : "Probably the same person as ", personChip(other), " ", strength, " ", basis("INFER")] : null,
        link ? h("details", { class: "an-why" }, h("summary", null, "Why"), h("ul", { class: "evid" }, link.evidence.map(e => h("li", null, e)))) : null),
      h("button", { class: "iconbtn an-close", type: "button", "aria-label": "Close this note", title: "Close (it stays on the person page)",
        onclick: () => { localStorage.setItem(key, "1"); full.replaceWith(reopen); } }, icon("x")));
    return localStorage.getItem(key) ? reopen : full;
  }
  return h("div", { class: "acctnote" }, icon("info"),
    h("div", null, acc.removed ? h("div", null, h("b", null, "This account was removed from the owner's friends, or deleted."), " ", h("span", { class: "faint" }, "The phone does not say which. "), basis("PRIOR")) : null,
      link ? h("div", { style: "margin-top:4px" }, link.old === (link.old_who || {}).id && acc.removed ? "Probably the same person now uses " : "Probably the same person as ",
        personChip(acc.removed ? link.new_who : link.old_who), " ", h("span", { class: "chip " + (link.strength === "strong" ? "warn" : "") }, link.strength === "strong" ? "strong match" : "possible match"), " ", basis("INFER"),
        h("ul", { class: "evid" }, link.evidence.map(e => h("li", null, e)))) : null));
}

// One CSV cell. Text that a spreadsheet would read as a formula (=, +, -, @, tab, CR first) gets a leading apostrophe,
// so evidence text opens as text; numbers are left alone.
function csvCell(v) {
  if (v === null || v === undefined) return "";
  let s = String(v);
  if (typeof v !== "number" && /^[=+\-@\t\r]/.test(s)) s = "'" + s;
  return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}
