/* SnapInsight front-end, part 3: dashboard, calls, focused message lists, media recovery,
   stories and analytics. Loaded after features.js and before boot.js. */
"use strict";

// ------------------------------------------------------------------ small chart helpers (no library, text stays readable)
// Minutes east of UTC in the zone chosen at the top, at one moment.  Clocks change during the year, so an offset always
// belongs to a date: a zone has no single offset.
function tzOffsetMin(ms = Date.now()) {
  if (TZ === "utc") return 0;
  try {
    const p = {}; for (const x of dateFmt("parts").formatToParts(new Date(ms))) p[x.type] = +x.value;
    return Math.round((Date.UTC(p.year, p.month - 1, p.day, p.hour % 24, p.minute, p.second) - Math.floor(ms / 1000) * 1000) / 60000);
  } catch (e) { return 0; }
}
// Every clock change of that zone since 2010, written "minutes@from,…", for the counting the case database does.
const TZ_RULES = new Map();
function tzRules() {
  const zone = TZ === "utc" ? "UTC" : tzName() || "";
  if (!TZ_RULES.has(zone)) {
    const STEP = 9 * 864e5, end = Date.now() + 400 * 864e5; let t = Date.UTC(2010, 0, 1), off = tzOffsetMin(t);
    const out = [off + "@0"];
    for (; TZ !== "utc" && t < end; t += STEP) {
      const then = tzOffsetMin(t + STEP); if (then === off) continue;
      let lo = t, hi = t + STEP;                       // the change is after lo and at or before hi: narrow it down to the minute
      while (hi - lo > 60000) { const mid = lo + Math.floor((hi - lo) / 120000) * 60000; if (tzOffsetMin(mid) === off) lo = mid; else hi = mid; }
      out.push(then + "@" + hi); off = then;
    }
    TZ_RULES.set(zone, out.join(","));
  }
  return TZ_RULES.get(zone);
}
function tzLabel() { return TZ === "utc" ? "UTC" : (tzName() || "this computer's time zone"); }
function bars(rows, opts = {}) {
  // rows: [{label, n, part (highlighted portion), sub, href}]
  const max = Math.max(1, ...rows.map(r => r.n));
  return h("div", { class: "bars", role: "list" }, rows.map(r => {
    const inner = [h("div", { class: "bl" }, r.icon || null, h("span", { class: "bn" }, r.label), r.sub ? h("span", { class: "bs" }, r.sub) : null),
      h("div", { class: "bt", "aria-hidden": "true" }, h("div", { class: "bf", style: `width:${(100 * r.n / max).toFixed(1)}%` }, r.part ? h("div", { class: "bp " + (opts.partClass || ""), style: `width:${(100 * r.part / Math.max(1, r.n)).toFixed(1)}%` }) : null)),
      h("div", { class: "bv" }, fmtN(r.n), r.part ? h("small", null, " · " + fmtN(r.part) + " " + (opts.partLabel || "")) : null)];
    return r.href ? h("a", { class: "bar", role: "listitem", href: r.href }, inner) : h("div", { class: "bar", role: "listitem" }, inner);
  }));
}
const DOW = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
function hourGrid(grid) {
  const m = new Map(grid.map(g => [g.dow * 24 + g.hour, g.n]));
  const max = Math.max(1, ...grid.map(g => g.n));
  const total = grid.reduce((a, g) => a + g.n, 0);
  if (!total) return h("p", { class: "faint" }, "No dated messages.");
  const byHour = Array.from({ length: 24 }, (_, hh) => grid.filter(g => g.hour === hh).reduce((a, g) => a + g.n, 0));
  const peakH = byHour.indexOf(Math.max(...byHour));
  const byDow = Array.from({ length: 7 }, (_, d) => grid.filter(g => g.dow === d).reduce((a, g) => a + g.n, 0));
  const wrap = h("div", { class: "hg", role: "img", "aria-label": `Messages by weekday and hour. Busiest hour ${peakH}:00, busiest day ${DOW[byDow.indexOf(Math.max(...byDow))]}.` });
  wrap.append(h("div", { class: "hgr hd" }, h("span", null, ""), ...Array.from({ length: 24 }, (_, i) => h("span", null, i % 3 === 0 ? String(i).padStart(2, "0") : ""))));
  for (const d of [1, 2, 3, 4, 5, 6, 0]) {
    wrap.append(h("div", { class: "hgr" }, h("span", { class: "dl" }, DOW[d].slice(0, 3)), ...Array.from({ length: 24 }, (_, hh) => {
      const n = m.get(d * 24 + hh) || 0;
      const lvl = n ? Math.min(4, 1 + Math.floor(3.999 * Math.sqrt(n / max))) : 0;
      return h("span", { class: "c", "data-l": lvl, title: `${DOW[d]} ${String(hh).padStart(2, "0")}:00 to ${String(hh).padStart(2, "0")}:59 — ${fmtN(n)} messages` });
    })));
  }
  return h("div", null, wrap, h("p", { class: "faint", style: "font-size:12px;margin:6px 0 0" }, `Busiest hour ${String(peakH).padStart(2, "0")}:00 (${fmtN(byHour[peakH])} messages), busiest day ${DOW[byDow.indexOf(Math.max(...byDow))]}. Hours are in ${tzLabel()}.`));
}
function durText(s) { if (s === null || s === undefined) return "—"; if (s < 60) return s + " s"; const m = Math.floor(s / 60); return m < 60 ? `${m} min ${s % 60} s` : `${Math.floor(m / 60)} h ${m % 60} min`; }

// ------------------------------------------------------------------ dashboard
async function vDashboard() {
  const [o, an] = await Promise.all([api("/api/overview"), api("/api/analytics", { tz: tzRules() })]);
  OV = o; updateNavCounts(o);
  const m = o.messages, c = o.counts, x = o.extra || {}, owner = o.owner || {};
  const acct = Object.fromEntries((o.account || []).map(r => [r.key, r.value]));
  const asrc = Object.fromEntries((o.account || []).map(r => [r.key, r.source]));
  const idBlock = h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, "Account owner"), h("span", { style: "flex:1" }), owner.id ? h("a", { href: "#/person/" + owner.id }, "Open profile") : null),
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
        o.device_timezone ? [h("dt", null, "Device time zone"), h("dd", null, o.device_timezone)] : null)));
  const seal = h("div", { class: "panel" }, h("div", { class: "ph" }, icon("shield"), h("h3", null, "Evidence seal"), h("span", { style: "flex:1" }), h("a", { href: "#/evidence" }, "Integrity details")),
    h("div", { class: "pb" }, h("dl", { class: "kv" },
      o.archive ? [h("dt", null, "Source archive"), h("dd", { class: "mono" }, o.archive.archive || ""),
        h("dt", null, "Archive SHA-256"), h("dd", { class: "mono" }, o.archive.sha256 || ""),
        h("dt", null, "Taken from the archive"), h("dd", null, h("span", { class: "mono" }, o.archive.app_folder_in_archive || ""), ` · ${fmtN(+o.archive.files_extracted)} files, extracted into the case folder`)] : null,
      h("dt", null, o.archive ? "Working folder" : "Source folder"), h("dd", { class: "mono" }, o.meta.evidence_root || ""),
      h("dt", null, "Files hashed"), h("dd", null, fmtN(+o.meta.evidence_file_count), " files · ", fmtBytes(+o.meta.evidence_total_bytes)),
      h("dt", null, "Folder seal (SHA-256)"), h("dd", { class: "mono" }, o.meta.evidence_seal_sha256 || ""),
      h("dt", null, "Data range"), h("dd", null, fmtDate(m.first_ts) + " to " + fmtDate(m.last_ts), an.totals.active_days ? ` · ${fmtN(an.totals.active_days)} days with messages` : ""),
      ...(o.history && o.history.first_ingested_utc ? [
        h("dt", null, "First imported"), h("dd", null, fmtTs(Date.parse(o.history.first_ingested_utc)), o.history.first_ingest_version ? " · SnapInsight " + o.history.first_ingest_version : ""),
        h("dt", null, "Last processed"), h("dd", null, fmtTs(Date.parse(o.history.last_processed_utc)), o.history.last_processed_version ? " · SnapInsight " + o.history.last_processed_version : "",
          o.history.runs > 1 ? h("span", { class: "faint" }, ` · ${fmtN(o.history.runs)} runs, `, h("a", { href: "#/evidence" }, "see the custody log")) : null)]
        : [h("dt", null, "Ingested"), h("dd", null, (o.meta.ingest_finished || "").replace("T", " ").slice(0, 19) + " UTC · SnapInsight " + (o.meta.tool_version || ""))]))));
  const L = (label, val, href, small, tape) => h("div", null, h("a", { href: href || "#" }, h("dt", null, label), h("dd", { class: tape ? "tapeval" : null }, val, small ? h("small", null, small) : null)));
  const ledger = h("dl", { class: "ledger" },
    L("Messages on device", fmtN(m.live), "#/chats", "live, all types"),
    L("Recovered messages", fmtN(m.deleted), "#/list/recovered", "deleted from the live database", true),
    L("Snaps", fmtN(m.snaps), "#/chats", m.snaps_rec ? `${fmtN(m.snaps - m.snaps_rec)} live · ${fmtN(m.snaps_rec)} recovered` : "all live"),
    L("Chat texts", fmtN(m.texts), "#/list/texts", m.texts_rec ? `${fmtN(m.texts - m.texts_rec)} live · ${fmtN(m.texts_rec)} recovered` : "all live"),
    m.voice_notes ? L("Voice notes", fmtN(m.voice_notes), "#/list/voicenotes") : null,
    L("Saved in chat", fmtN(m.saved), "#/list/saved"),
    L("Conversations", fmtN(c.conversations), "#/chats", x.groups ? `${fmtN(x.groups)} group` + (x.groups === 1 ? "" : "s") : null),
    L("Friends", fmtN(x.friends), "#/people/Friend%20(mutual)", `of ${fmtN(c.users)} known users`),
    L("Calls", fmtN(x.calls), "#/calls", x.calls ? "recovered from the call log" : null, !!x.calls),
    L("Media on device", fmtN(x.media_on_device), "#/recovery", `of ${fmtN(x.media_refs)} referenced`),
    L("Profile pictures", fmtN(x.pictures), "#/people", `${fmtN(x.people_with_picture)} people`),
    L("Memories", fmtN(x.memories), "#/memories"), L("Stories known", fmtN(x.stories), "#/stories"),
    L("Places", fmtN(c.locations), "#/map"),
    L("Reactions / replies", fmtN(x.reactions) + " / " + fmtN(x.replies), "#/list/reactions"),
    L("Status events", fmtN(x.status_events), "#/list/status", x.captures ? `${fmtN(x.captures)} capture / save notices` : null),
    L("Timeline events", fmtN(c.events + (m.live || 0)), "#/timeline"),
    L("Other recovered rows", fmtN(c.recovered), "#/recovered", "other tables and databases, not messages", true),
    L("Artifact tables", fmtN(o.artifacts.length), "#/artifacts"));
  const kinds = bars(an.kinds.map(k => ({ label: kindLabel(k.kind), n: k.n, part: k.rec, sub: `${(100 * k.n / Math.max(1, an.totals.n)).toFixed(1)}%` })), { partClass: "tape", partLabel: "recovered" });
  const months = an.months.slice(-24);
  const mmax = Math.max(1, ...months.map(r => r.n));
  const monthChart = h("div", { class: "cols24", role: "img", "aria-label": "Messages per month, last 24 months with data" }, months.map(r =>
    h("div", { class: "mc", title: `${r.m}: ${fmtN(r.n)} messages, ${fmtN(r.rec)} recovered, ${fmtN(r.by_owner)} sent by the owner` },
      h("div", { class: "mb", style: `height:${Math.max(2, 100 * r.n / mmax).toFixed(1)}%` }, r.rec ? h("div", { class: "mr", style: `height:${(100 * r.rec / r.n).toFixed(1)}%` }) : null), h("span", null, r.m.slice(2)))));
  const top = h("div", { class: "toplist" }, an.top.map((t, i) => h("a", { class: "trow", href: "#/chats/" + t.conv_id },
    h("span", { class: "rank" }, i + 1), avatar(t.name, t.conv_id, false, t.peer ? t.peer.avatar : null),
    h("div", { style: "min-width:0" }, h("div", { class: "tn" }, t.name), h("div", { class: "ratio", title: `${fmtN(t.by_owner)} sent by the owner, ${fmtN(t.n - t.by_owner)} received` },
      h("i", { style: `width:${(100 * t.by_owner / Math.max(1, t.n)).toFixed(1)}%` }))),
    h("div", { class: "tv" }, fmtN(t.n), h("small", null, `${fmtN(t.by_owner)} sent · ${fmtN(t.n - t.by_owner)} received` + (t.recovered ? ` · ${fmtN(t.recovered)} recovered` : ""))))));
  const stages = h("details", { class: "more" }, h("summary", null, "Parser stages (" + Object.values(o.stages).filter(v => v.ok).length + " of " + Object.keys(o.stages).length + " completed)"),
    h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Stage"), h("th", null, "Result"), h("th", { class: "num" }, "Seconds"))),
      h("tbody", null, Object.entries(o.stages).map(([k, v]) => h("tr", null, h("td", null, k), h("td", null, v.ok ? h("span", { class: "chip ok" }, icon("check"), "Completed") : h("span", { class: "chip tape", title: v.error || "" }, icon("alert"), "Failed: " + (v.error || "").slice(0, 60))), h("td", { class: "num" }, v.seconds)))))));
  return page(head("Case dashboard", "What this extraction contains, who it belongs to, how activity is distributed, and how much was recovered from deleted space."),
    h("div", { class: "cols" }, idBlock, seal),
    h("h2", null, "At a glance"), ledger,
    h("div", { class: "cols", style: "margin-top:8px" },
      h("div", null, h("h2", null, "Message types"), h("div", { class: "panel" }, h("div", { class: "pb" }, kinds))),
      h("div", null, h("h2", null, "Most active conversations"), h("div", { class: "panel" }, h("div", { class: "pb" }, top, h("p", { class: "faint", style: "font-size:12px;margin:8px 0 0" }, "The darker part of each bar is what the account owner sent."))))),
    h("h2", null, "Message activity by day"), h("div", { class: "panel" }, h("div", { class: "pb" }, heatmap(o.days))),
    h("div", { class: "cols", style: "margin-top:8px" },
      h("div", null, h("h2", null, "When messages happen"), h("div", { class: "panel" }, h("div", { class: "pb" }, hourGrid(an.grid)))),
      h("div", null, h("h2", null, "Messages per month"), h("div", { class: "panel" }, h("div", { class: "pb" }, monthChart, an.peak ? h("p", { class: "faint", style: "font-size:12px;margin:8px 0 0" }, `Busiest day: ${an.peak.d} with ${fmtN(an.peak.n)} messages` + (an.peak.rec ? ` (${fmtN(an.peak.rec)} recovered)` : "") + ". The orange cap on a bar is the recovered share.") : null)))),
    stages);
}

// ------------------------------------------------------------------ calls
let CALLS = { direction: "", result: "", q: "", media: "", status: "", from: "", to: "" };
function callLine(c) { return (c.result === "missed" ? (c.direction === "outgoing" ? "Not answered" : "Missed") : "Answered") + " · " + (c.direction || "?") + " " + (c.media || "") + " call"; }
async function vCalls() {
  const d = await api("/api/calls", { direction: CALLS.direction, result: CALLS.result, media: CALLS.media, status: CALLS.status,
    from: CALLS.from ? dayStartMs(CALLS.from) : "", to: CALLS.to ? dayEndMs(CALLS.to) : "" });
  const callsActive = !!(CALLS.direction || CALLS.result || CALLS.media || CALLS.status || CALLS.from || CALLS.to || CALLS.q);
  const t = d.totals || {};
  if (!t.n && !callsActive) return page(head("Calls", "Voice and video calls from the app's call log."),
    h("div", { class: "empty-state" }, h("h3", null, "No call records in this case"), h("p", null, "Snapchat keeps calls in CallLog.db and deletes entries after a retention period. Neither the live table nor its write-ahead file held a call here."),
      d.missed_notices ? h("p", null, h("a", { href: "#/list/missedcalls" }, fmtN(d.missed_notices) + " missed-call notices"), " exist as chat messages.") : null));
  const sel = (k, label, opts) => h("select", { class: "field", "aria-label": label, onchange: e => { CALLS[k] = e.target.value; route(); } }, h("option", { value: "" }, "Any " + label.toLowerCase()), opts.map(([v, l]) => h("option", { value: v, selected: CALLS[k] === v }, l)));
  const tb = h("tbody");
  const draw = () => {
    const q = CALLS.q.toLowerCase();
    const rows = d.calls.filter(c => !q || [(c.peer || {}).name, (c.peer || {}).username, c.conversation, c.call_id].some(v => (v || "").toLowerCase().includes(q)));
    fillRows(tb, rows, c => h("tr", { class: "clickable", onclick: () => callSheet(c) },
      h("td", { class: "nowrap" }, fmtTs(c.start_ts)),
      h("td", null, c.peer ? h("div", { class: "pcell" }, avatar(c.peer.name, c.peer.id, false, c.peer.avatar), h("div", null, h("a", { href: "#/person/" + c.peer.id, onclick: e => e.stopPropagation(), class: "plain", style: "font-weight:600" }, c.peer.name), h("div", { class: "faint" }, c.peer.username ? "@" + c.peer.username : ""))) : h("span", { class: "faint" }, c.conversation || "Conversation not on device")),
      h("td", null, h("span", { class: "chip" + (c.direction === "incoming" ? " accent" : "") }, c.direction || "?")),
      h("td", null, c.media || "?"),
      h("td", null, h("span", { class: "chip " + (c.result === "answered" ? "ok" : "warn") }, c.result === "missed" ? (c.direction === "outgoing" ? "Not answered" : "Missed") : "Answered")),
      h("td", { class: "num" }, durText(c.duration_s)),
      h("td", null, c.status !== "live" ? h("span", { class: "stamp" }, "RECOVERED") : h("span", { class: "chip ok" }, "live")),
      h("td", null, provBtn(c.source))));
    if (!rows.length) tb.append(h("tr", null, h("td", { colspan: 8, class: "faint" }, "No call matches these filters.")));
    requestAnimationFrame(() => { const c = document.getElementById("callcount"); if (c) c.textContent = `${fmtN(rows.length)} calls`; });
  };
  draw();
  const sum = bars(d.summary.map(s => ({ label: `${s.result === "missed" ? (s.direction === "outgoing" ? "Not answered" : "Missed") : "Answered"} · ${s.direction} ${s.media}`, n: s.n, sub: s.secs ? durText(s.secs) + " in total" : null })));
  return page(head("Calls", `${fmtN(t.n)} calls with ${fmtN(t.people)} people between ${fmtDate(t.first_ts)} and ${fmtDate(t.last_ts)}; ${fmtN(t.answered)} answered, ${durText(t.secs)} in total.`,
      h("button", { class: "btn", onclick: () => exportCsv(["start_utc", "start_ms", "end_ms", "duration_s", "with", "username", "user_id", "direction", "media", "result", "status", "call_id", "conversation_id", "source"],
        d.calls.map(c => ({ start_utc: isoTs(c.start_ts), start_ms: c.start_ts, end_ms: c.end_ts, duration_s: c.duration_s, with: (c.peer || {}).name, username: (c.peer || {}).username, user_id: c.peer_id, direction: c.direction, media: c.media, result: c.result, status: c.status, call_id: c.call_id, conversation_id: c.conv_id, source: c.source })), "calls") }, icon("download"), "CSV")),
    t.recovered ? h("p", { class: "note" }, `${fmtN(t.recovered)} of these were recovered: the app had already deleted them from its call log, but earlier copies of the log's pages were still in its write-ahead file. Each row traces to the exact frame and byte offset.`) : null,
    h("div", { class: "facets", style: "margin-top:14px" }, searchBox(CALLS.q, v => { CALLS.q = v; draw(); }, "Find by person", 200),
      segControl([["", "All"], ["incoming", "Incoming"], ["outgoing", "Outgoing"]], CALLS.direction, v => { CALLS.direction = v; route(); }, "Direction"),
      segControl([["", "Any outcome"], ["answered", "Answered"], ["missed", "Missed"]], CALLS.result, v => { CALLS.result = v; route(); }, "Outcome"),
      segControl([["", "Audio and video"], ["audio", "Audio"], ["video", "Video"]], CALLS.media, v => { CALLS.media = v; route(); }, "Type"),
      dateRange({ value: { from: CALLS.from, to: CALLS.to }, onchange: v => { CALLS.from = v.from; CALLS.to = v.to; route(); } }),
      toggleChip("Recovered only", CALLS.status === "deleted", v => { CALLS.status = v ? "deleted" : ""; route(); }),
      clearFilters(callsActive, () => { CALLS = { direction: "", result: "", q: "", media: "", status: "", from: "", to: "" }; route(); }),
      h("span", { class: "fcount", id: "callcount" })),
    h("div", { class: "tablewrap", style: "max-height:none" }, h("table", { class: "t people" }, h("thead", null, h("tr", null, h("th", null, "Started"), h("th", null, "With"), h("th", null, "Direction"), h("th", null, "Type"), h("th", null, "Outcome"), h("th", { class: "num" }, "Duration"), h("th", null, "State"), h("th", null, ""))), tb)),
    h("div", { class: "cols", style: "margin:22px 0 0" }, h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, "By outcome")), h("div", { class: "pb" }, sum))),
    h("details", { style: "margin-top:16px" }, h("summary", null, "How the call fields were established"), h("div", { style: "max-width:80ch;margin-top:10px" }, h("dl", { class: "kv" },
        h("dt", null, "Start / end"), h("dd", null, "Payload fields 1 and 2 (ms). Field 1 equals the startTime column on every copy. ", basis("DATA")),
        h("dt", null, "Answered / missed"), h("dd", null, "Field 6. Every call longer than a minute has 1; every 2 lasted at most a ring. ", basis("DATA")),
        h("dt", null, "Direction"), h("dd", null, "Field 4. All zero-length calls (owner never joined) have 1 = incoming. ", basis("DATA")),
        h("dt", null, "Audio / video"), h("dd", null, "Field 5, by the order of the app's own enum; few examples. ", basis("INFER")),
        h("dt", null, "Field names"), h("dd", null, "From the app's call-log module (snapchat.calling.CallLogEntry). ", basis("APK"))))),
    d.sync.length ? [h("h2", null, "Call log sync state"), h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Database"), h("th", null, "Last synchronised with Snapchat"), h("th", null, "Source"))),
      h("tbody", null, d.sync.map(s => h("tr", null, h("td", { class: "mono wrap" }, s.database), h("td", { class: "nowrap" }, fmtTs(+s.last_sync_ts)), h("td", null, provBtn(s._source)))))))] : null);
}
function callSheet(c) {
  sheet(callLine(c), h("dl", { class: "kv" },
    h("dt", null, "With"), h("dd", null, c.peer ? h("a", { href: "#/person/" + c.peer.id }, c.peer.name) : (c.conversation || "Conversation not on device")),
    h("dt", null, "Started"), h("dd", null, fmtTs(c.start_ts), h("div", { class: "mono faint" }, c.start_ts + " ms · " + isoTs(c.start_ts))),
    h("dt", null, "Ended"), h("dd", null, c.end_ts ? fmtTs(c.end_ts) : "—"), h("dt", null, "Duration"), h("dd", null, durText(c.duration_s)),
    h("dt", null, "Direction"), h("dd", null, c.direction, " ", h("span", { class: "mono faint" }, "field 4 = " + (c.raw || {}).direction_raw), " ", basis("DATA")),
    h("dt", null, "Type"), h("dd", null, c.media, " ", h("span", { class: "mono faint" }, "field 5 = " + (c.raw || {}).media_raw), " ", basis("INFER")),
    h("dt", null, "Outcome"), h("dd", null, c.result, " ", h("span", { class: "mono faint" }, "field 6 = " + (c.raw || {}).result_raw), " ", basis("DATA")),
    h("dt", null, "Seen in call list"), h("dd", null, c.viewed === null ? "—" : (c.viewed ? "yes" : "no")),
    h("dt", null, "State"), h("dd", null, c.status === "live" ? "Present in the live call log" : `Deleted from the call log; recovered from ${c.origin} (${c.confidence} confidence)`),
    h("dt", null, "Copies found"), h("dd", null, c.copies), h("dt", null, "Payload agrees with columns"), h("dd", null, c.consistent ? "yes" : "no"),
    h("dt", null, "Call ID"), h("dd", { class: "mono" }, c.call_id), h("dt", null, "Conversation ID"), h("dd", { class: "mono" }, c.conv_id || "—")),
    c.conv_id ? h("div", null, h("a", { class: "btn", href: "#/chats/" + c.conv_id }, icon("chat"), "Open the conversation")) : null,
    h("h4", { class: "lbl" }, "Every place this call was found"), (c.all_sources || [c.source]).map(s => provLine(s)));
}

// ------------------------------------------------------------------ focused message lists
const LISTS = {
  all: ["All messages", "Every message in the case, live and recovered, newest first."],
  saved: ["Saved messages", "Messages someone chose to keep in the chat. The list of who saved each one comes from the message itself."],
  status: ["Status events", "Events the app writes into a conversation: streak changes, retention changes, and notices about captures."],
  captures: ["Screenshot and save notices", "Notices Snapchat places in a chat when someone takes a screenshot, records the screen or saves media to the camera roll. The sender of the notice is the person who did it. The app has separate wording for a screenshot of a chat, a call, a friendship profile, a group profile and a snap; which of these a stored notice was is not decoded yet."],
  unopened: ["Snaps the owner has not opened", "Snaps sent to the owner that are still in the live database with no read time and without the owner in their seen-by list: they were never opened on this account."],
  notopenedbythem: ["Sent snaps with no open recorded", "Snaps the owner sent, still in the live database, with no read time and without the recipient in the seen-by list. The phone records an open only when it learns of it: an open after the phone last synced, or one Snapchat no longer keeps for older messages, leaves no trace here. So this shows that no open was recorded, not that the recipient never opened the snap. Recovered copies are left out because their metadata can be incomplete. A snap sent to many people at once appears once per conversation."],
  voicenotes: ["Voice notes", "Chat media whose item is audio (media type AUDIO in the app's own list of media types). Whether the recording itself is still on the device is shown in each message."],
  inmemories: ["Snaps also saved to Memories", "Snaps whose capture time equals a Memory's capture time to the millisecond: the same capture, also kept in Memories. A snap sent to several chats appears once per chat."],
  erased: ["“Deleted a chat” notices", "The notice Snapchat leaves in a conversation when someone deletes a chat message they sent. It names who deleted, not what was deleted."],
  captions: ["Snap captions", "Text typed on a snap. It is stored inside the snap's message record, so it survives even when the picture itself is gone."],
  placetags: ["Snaps with a place sticker", "Snaps that carry a place (venue) sticker. The name is what the sender chose to show; it is not a measured position."],
  lenses: ["Snaps made with a lens", "Snaps that carry a lens ID. The name is shown when the device's own lens tables know that lens."],
  reactions: ["Reactions", "Messages that carry at least one reaction."],
  replies: ["Replies", "Messages that quote an earlier message."],
  replayed: ["Replayed snaps", "Snaps that were replayed, with who replayed them."],
  shares: ["Shares and stickers", "Shared stories, profiles, links, stickers and story replies."],
  links: ["Links", "Messages that contain a web address."],
  texts: ["Chat texts", "Every text message, live and recovered."],
  recovered: ["Recovered messages", "Messages that no longer exist in the live database."],
  located: ["Snaps with a location", "Received snaps that carry capture coordinates."],
  missedcalls: ["Missed-call notices", "Missed-call notices stored as chat messages. The Calls page holds the call log itself."],
};
let LIST = { conv: "", q: "", view: "saved", sender: "", from: "", to: "", kind: "", status: "", media: false };
async function vList(args) {
  const view = LISTS[args[0]] ? args[0] : "saved";
  const sender = args[1] || "";
  if (view !== LIST.view || sender !== LIST.sender) LIST = { conv: "", q: "", view, sender, from: "", to: "", kind: "", status: "", media: false };
  const query = offset => ({ view, conv: LIST.conv, q: LIST.q, offset, limit: portion(offset), sender, kind: LIST.kind, status: LIST.status, media: LIST.media ? "1" : "",
    from: LIST.from ? dayStartMs(LIST.from) : "", to: LIST.to ? dayEndMs(LIST.to) : "" });
  const d = await api("/api/msglist", query(0));
  const who = sender && d.rows.length ? d.rows[0].sender : null;
  const tail = sender ? "/" + sender : "";
  const tabs = h("div", { class: "pills", role: "tablist", "aria-label": "Message list" }, Object.entries(LISTS).filter(([k]) => d.counts[k] || k === view).map(([k, v]) =>
    h("a", { role: "tab", href: "#/list/" + k + tail, "aria-selected": String(k === view) }, v[0], sender ? null : h("span", { class: "n" }, fmtN(d.counts[k])))));
  const scope = sender ? h("div", { class: "banner", style: "border-style:solid;border-color:var(--accent-line);background:var(--accent-soft)" }, h("div", null, "Only messages sent by ", h("a", { href: "#/person/" + sender }, who ? (who.owner ? "the account owner" : who.name) : sender.slice(0, 8)), ". ", h("a", { href: "#/list/" + view }, "Show everyone"))) : null;
  const conv = h("select", { class: "field", "aria-label": "Conversation", style: "max-width:260px", onchange: e => { LIST.conv = e.target.value; route(); } },
    h("option", { value: "" }, "All conversations"), d.by_conversation.map(c => h("option", { value: c.conv_id, selected: LIST.conv === c.conv_id }, `${c.name} (${fmtN(c.n)})`)));
  const kindSel = ["all", "saved", "recovered", "reactions", "replies", "located"].includes(view) ? h("select", { class: "field", "aria-label": "Message type", onchange: e => { LIST.kind = e.target.value; route(); } },
    h("option", { value: "" }, "All types"), ["text", "snap", "media", "share", "sticker", "status"].map(k => h("option", { value: k, selected: LIST.kind === k }, kindLabel(k)))) : null;
  const stateSeg = view !== "recovered" ? segControl([["", "All"], ["live", "Live"], ["deleted", "Recovered"]], LIST.status, v => { LIST.status = v; route(); }, "Live or recovered") : null;
  const extra = m => {
    if (view === "saved" && m.saved_by) return h("div", { class: "users" }, m.saved_by.map(u => h("span", { class: "chip" + (u.owner ? " accent" : "") }, u.owner ? "Owner" : u.name)));
    if (view === "reactions" && m.reactions) return h("div", { class: "users" }, m.reactions.map(r => h("span", { class: "chip" }, (r.emoji || "♥") + " " + ((r.who || {}).name || ""))));
    if (view === "captures" && m.capture) return h("div", { class: "faint", style: "font-size:12px" }, "What was captured (chat, profile, call or snap) is not decoded");
    if (view === "captures" && m.save) return h("div", { class: "users" }, m.save.user_who ? h("span", { class: "chip" }, "names " + (m.save.user_who.owner ? "the owner" : m.save.user_who.name)) : null);
    if (view === "placetags" && m.places && m.places.length) return h("div", { class: "users" }, m.places.map(p => h("span", { class: "chip" }, p)));
    if (view === "lenses" && m.lenses) return h("div", { class: "users" }, m.lenses.map(l => h("span", { class: "chip" }, l.name || "Lens " + l.id)));
    if ((view === "status" || view === "captures" || view === "erased") && m.status_type) return h("span", { class: "chip" }, String(m.status_type).replace(/_/g, " ").replace("?", "").toLowerCase());
    if (view === "replies") return h("span", { class: "faint" }, "reply to #" + m.quoted_server_id);
    if ((view === "shares" || view === "links") && m.strings && m.strings.length) return h("div", { class: "faint", style: "font-size:12px;overflow-wrap:anywhere" }, m.strings.slice(0, 2).join(" · "));
    return null;
  };

  const rowEl = m => h("tr", { class: "clickable", onclick: () => { CHAT.msg = m.id; location.hash = "#/chats/" + m.conv_id; } },
    h("td", { class: "nowrap" }, fmtTs(m.created_ts)), h("td", null, m.conversation),
    h("td", null, m.sender_id ? h("a", { class: "plain", href: "#/person/" + m.sender_id, onclick: e => e.stopPropagation() }, m.sender.owner ? "Owner" : m.sender.name) : ""),
    h("td", null, kindLabel(m.kind)), h("td", { class: "wrap" }, m.text || m.summary || h("span", { class: "faint" }, "no text"), extra(m)),
    h("td", null, m.recovery_status !== "live" && view !== "recovered" ? h("span", { class: "stamp" }, "RECOVERED") : ""), h("td", null, provBtn(m.source)));
  const rows = d.rows.slice();
  const tb = h("tbody", null, rows.map(rowEl));
  const more = autoMore({ total: d.total, noun: "messages", count: () => rows.length, load: async () => { const n = await api("/api/msglist", query(rows.length)); rows.push(...n.rows); tb.append(...n.rows.map(rowEl)); return n.rows.length; } });
  const active = !!(LIST.conv || LIST.q || LIST.from || LIST.to || LIST.kind || LIST.status || LIST.media);
  return page(head(LISTS[view][0], LISTS[view][1]), tabs, scope,
    view === "recovered" && d.total ? h("div", { class: "banner" }, h("span", { class: "stamp" }, "RECOVERED"), h("div", null, "Every message in this list was rebuilt from deleted database space and is no longer in the live database. Open one, then use Trace to see the exact bytes it was read from.")) : null,
    h("div", { class: "facets", style: "margin-top:12px" }, searchBox(LIST.q, v => { LIST.q = v; route(); }, "Find in this list", 220), conv, kindSel, stateSeg,
      dateRange({ value: { from: LIST.from, to: LIST.to }, onchange: v => { LIST.from = v.from; LIST.to = v.to; route(); } }),
      toggleChip("With media", LIST.media, v => { LIST.media = v; route(); }),
      clearFilters(active, () => { LIST = { conv: "", q: "", view, sender, from: "", to: "", kind: "", status: "", media: false }; route(); }),
      h("span", { class: "fcount" }, `${fmtN(d.total)} messages`),
      h("button", { class: "btn sm", style: "margin-left:auto", title: "Every message that matches, not only the rows on screen", onclick: async () => { await more.loadAll(); exportCsv(["created_utc", "created_ms", "conversation", "sender", "sender_id", "kind", "text", "recovery_status", "source"], rows.map(m => ({ created_utc: isoTs(m.created_ts), created_ms: m.created_ts, conversation: m.conversation, sender: m.sender?.name, sender_id: m.sender_id, kind: m.kind, text: m.text || m.summary || "", recovery_status: m.recovery_status, source: m.source || "" })), "messages_" + view); } }, icon("download"), "CSV of all")),
    d.rows.length ? [h("div", { class: "tablewrap", style: "max-height:none" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Time"), h("th", null, "Conversation"), h("th", null, "Sender"), h("th", null, "Type"), h("th", null, "Content"), h("th", null, "State"), h("th", null, ""))), tb)), more]
      : h("div", { class: "empty-state" }, h("h3", null, "Nothing here"), active ? "No message matches the filters. Clear them to see the whole list." : "This case holds no message of this kind."));
}

// ------------------------------------------------------------------ media recovery
async function vRecovery() {
  const d = await api("/api/media_recovery");
  const t = d.totals;
  const pct = t.refs ? (100 * t.on_device / t.refs).toFixed(1) : "0";
  const tb = h("tbody", null, d.per_conversation.map(c => h("tr", { class: "clickable", onclick: () => location.hash = "#/chats/" + c.conv_id },
    h("td", null, c.name), h("td", { class: "num" }, fmtN(c.refs)), h("td", { class: "num" }, c.on_device ? h("span", { class: "chip ok" }, fmtN(c.on_device)) : "0"),
    h("td", { class: "num" }, fmtN(c.missing)), h("td", { class: "num" }, c.rec_with_media ? h("span", { class: "chip tape" }, fmtN(c.rec_with_media)) : ""),
    h("td", null, h("div", { class: "ratio wide", title: `${fmtN(c.on_device)} of ${fmtN(c.refs)} on device` }, h("i", { style: `width:${(100 * c.on_device / Math.max(1, c.refs)).toFixed(1)}%` }))))));
  const orph = d.orphans.length ? h("div", { class: "grid gallery" }, d.orphans.map(it => h("div", { class: "tile", role: "button", tabindex: 0, onclick: () => mediaSheet(it), onkeydown: e => { if (e.key === "Enter") mediaSheet(it); } },
    h("div", { class: "im" }, ["jpeg", "png", "webp", "gif"].includes(it.type) ? h("img", { src: thumbUrl(it.relpath), loading: "lazy", alt: "" }) : it.type === "mp4" ? videoPoster(fileUrl(it.relpath)) : icon("file")),
    h("div", { class: "cap" }, h("div", { style: "font-weight:600" }, it.context), h("div", { class: "faint" }, it.first_seen_ts ? "cached " + fmtDate(it.first_seen_ts) : fmtBytes(it.size)))))) : h("p", { class: "faint" }, "Every cached chat file on the device is tied to a message.");
  const rp = await remotePanel();
  return page(head("Media recovery", "What became of the photo or video each message refers to: still cached on the phone, recovered from Snapchat's servers, or only referenced."),
    h("dl", { class: "ledger" },
      h("div", null, h("dt", null, "Media referenced by messages"), h("dd", null, fmtN(t.refs), h("small", null, `in ${fmtN(t.messages)} messages`))),
      h("div", null, h("dt", null, "Still on the device"), h("dd", null, fmtN(t.on_device), h("small", null, pct + "%"))),
      h("div", null, h("dt", null, "Referenced only"), h("dd", null, fmtN(t.missing), h("small", null, "address and key stored, file not cached"))),
      h("div", null, h("a", { href: "#/artifacts/chat_media_claims_without_file" }, h("dt", null, "Cache entries whose file is gone"), h("dd", null, fmtN(d.claims_without_file)))),
      h("div", null, h("a", { href: "#/artifacts/cache_tombstones" }, h("dt", null, "Deletions the cache recorded"), h("dd", null, fmtN(d.tombstones)))),
      h("div", null, h("dt", null, "Chat files without a message"), h("dd", null, fmtN(d.orphans.length)))),
    rp,
    d.download_status.length ? h("p", { class: "faint" }, "Snap download state recorded by the app: ", d.download_status.map(s => `${s.s} ${fmtN(s.n)}`).join(" · "), ".") : null,
    h("h2", null, "By conversation"),
    h("div", { class: "tablewrap", style: "max-height:560px" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Conversation"), h("th", { class: "num" }, "Referenced"), h("th", { class: "num" }, "On device"), h("th", { class: "num" }, "Referenced only"), h("th", { class: "num" }, "Deleted messages with media"), h("th", null, "Share on device"))), tb)),
    h("h2", null, "Cached chat media with no surviving message"),
    h("p", { class: "faint", style: "margin-top:0" }, "Files the content cache marked as chat or snap media, for which no message, live or recovered, remains."), orph);
}

// ------------------------------------------------------------------ media fetched from Snapchat's servers (opt-in)
function remoteUrl(rel) { return "/remote?rel=" + encodeURIComponent(rel); }
function serverThumb(r, onclick, shape) {
  const mem = r.members || [];
  const media = mem.find(x => x.role === "media" && x.path), overlay = mem.find(x => x.role === "overlay" && x.path && ["png", "jpeg", "webp"].includes(x.type));
  const type = media ? media.type : r.type, rel = media ? media.path : r.path;
  const AUDIO = ["ogg", "mp3", "aac", "amr", "webm"];
  if (AUDIO.includes(type)) return h("div", { class: "audiorec" }, icon("mic"), h("audio", { controls: true, preload: "none", src: remoteUrl(rel), "aria-label": "Voice note recovered from Snapchat's servers" }),
    h("span", { class: "badge" }, icon("cloud"), "from server"));
  const inner = type === "mp4" ? videoThumb(remoteUrl(rel), rel) : ["jpeg", "png", "webp", "gif"].includes(type) ? h("img", { src: serverThumbUrl(rel), alt: "Media recovered from Snapchat's servers", loading: "lazy" }) : icon("file");
  return h("div", { class: "mthumb server", style: shape || null, onclick: onclick || null }, inner, overlay && type !== "mp4" ? h("img", { class: "ov", src: serverThumbUrl(overlay.path), alt: "" }) : null,
    h("span", { class: "badge" }, icon("cloud"), overlay ? "from server · with overlay" : "from server"));
}
function serverRecord(md, m) {
  const r = md.remote;
  if (!md.media_id || !md.key_b64) return h("span", { class: "faint" }, "This item stores no key, so a server copy could not be decrypted.");
  if (!r) return h("div", null, h("span", { class: "faint" }, "Not asked. "), h("button", { class: "btn", style: "margin-top:4px", onclick: async e => { const b = e.currentTarget; if (await startFetch({ message_id: m.id, scope: "all", limit: 10 }, "this message's media")) { b.replaceWith(h("span", { class: "faint" }, "Asking…")); onDownloaded(() => { const d = $(".drawer"); if (d && CHAT.msg === m.id) openMessage(m.id, d, $(".chats")); }); } } }, icon("cloud"), "Ask Snapchat's server"));
  if (r.status !== "recovered") return h("div", null, h("span", { class: "chip" }, r.status), h("div", { class: "faint", style: "font-size:11.5px" }, `Asked ${String(r.fetched_utc || "").replace("T", " ").replace("Z", " UTC")}` + (r.http ? ` · HTTP ${r.http}` : "") + (r.error ? ` · ${r.error}` : "")));
  const hd = r.headers || {};
  return h("div", null, h("span", { class: "chip accent" }, icon("cloud"), "recovered from server"), " ", h("a", { href: remoteUrl(r.path), target: "_blank", rel: "noopener" }, r.path),
    h("dl", { class: "kv", style: "margin-top:6px;font-size:12px" },
      h("dt", null, "Fetched"), h("dd", null, String(r.fetched_utc || "").replace("T", " ").replace("Z", " UTC")),
      h("dt", null, "Server stored it"), h("dd", null, r.server_last_modified || "—", r.server_time
        ? h("div", { class: r.server_time.kind === "after" ? "warn-text" : "faint" }, r.server_time.text, " ", h("span", { class: "basis INFER" }, "INFER"))
        : h("div", { class: "faint" }, "Last-Modified header of Snapchat's storage")),
      h("dt", null, "Address"), h("dd", null, r.address_source || ""),
      h("dt", null, "Type / size"), h("dd", null, `${r.type} · ${fmtBytes(r.plain_size)} decrypted, ${fmtBytes(r.cipher_size)} as served`),
      h("dt", null, "SHA-256"), h("dd", { class: "mono" }, r.plain_sha256), h("dt", null, "As served"), h("dd", { class: "mono" }, r.cipher_sha256),
      h("dt", null, "Server ETag"), h("dd", { class: "mono" }, r.etag || "—", r.etag_is_md5 ? h("span", { class: "faint" }, "  equals MD5 of the served bytes") : null),
      r.matches_cached !== null && r.matches_cached !== undefined ? [h("dt", null, "Same as cached file"), h("dd", null, r.matches_cached ? "yes" : "no")] : null,
      hd["x-amz-cf-pop"] ? [h("dt", null, "Served by"), h("dd", null, `${hd.server || ""} via ${hd["x-amz-cf-pop"]}`)] : null,
      (r.members || []).length ? [h("dt", null, "Bundle"), h("dd", null, r.members.map(x => !x.path ? h("div", { class: "faint" }, `${x.role} · ${x.note || "not unpacked"}`) : h("div", null, h("a", { href: remoteUrl(x.path), target: "_blank", rel: "noopener" }, x.role), ` · ${x.type} · ${fmtBytes(x.size)}`)))] : null));
}
function confirmDialog(title, points, okLabel) {
  return new Promise(resolve => {
    const dlg = h("dialog", { class: "confirm", "aria-label": title });
    const done = v => { dlg.close(); dlg.remove(); resolve(v); };
    dlg.append(h("div", { class: "dc" }, h("h3", null, title), h("ul", null, points.map(p => h("li", null, p)))),
      h("div", { class: "da" }, h("button", { class: "btn", onclick: () => done(false) }, "Cancel"), h("button", { class: "btn primary", onclick: () => done(true) }, okLabel)));
    dlg.addEventListener("cancel", e => { e.preventDefault(); done(false); });
    document.body.append(dlg); dlg.showModal();
  });
}
async function startFetch(opts, what) {
  const ok = await confirmDialog("Contact Snapchat's servers?", [
    `The tool will request ${what} from Snapchat's content servers (hosts ending in sc-cdn.net) and decrypt it with the key stored in the evidence for each item.`,
    "It is a plain download. No account, password or token is used, nothing is sent to Snapchat's messaging service, and no message is marked opened or viewed.",
    "Like any web request, it shows this computer's network address to those servers.",
    "Files are saved in the case folder (remote_media), never in the evidence, and the run is written to the custody log.",
  ], "Download");
  if (!ok) return false;
  try { await post("/api/remote_fetch", { ...opts, acknowledged: true }); return true; }
  catch (e) { toast("Not started: " + e.message); return false; }
}
function onDownloaded(f) { const hook = j => { if (!j.running) { JOB.hooks.delete(hook); f(j); } }; JOB.hooks.add(hook); }      // once, when the run ends
async function remotePanel() {
  const box = h("div", { class: "panel", style: "margin-top:16px" });
  const stats = h("dl", { class: "ledger" }), last = h("div", { class: "lastrun", role: "status" }), running = h("p", { class: "faint", style: "margin:0" }), files = h("div");
  const SCOPES = [["missing", "Media not cached on the phone"], ["deleted", "Media of deleted messages"], ["all", "Every media item with a key"]];
  const scope = h("select", { class: "field", "aria-label": "Which media" }, SCOPES.map(([v, l]) => h("option", { value: v }, l)));
  const limit = h("select", { class: "field", "aria-label": "How many" }, h("option", { value: "" }, "All of them"), [50, 200, 1000].map(n => h("option", { value: n }, `The newest ${fmtN(n)}`)));
  const go = h("button", { class: "btn primary", type: "button", onclick: () => startFetch({ scope: scope.value, limit: limit.value ? +limit.value : "" }, limit.value ? `the newest ${fmtN(+limit.value)} media items` : "every media item in that group") }, icon("cloud"), "Download from Snapchat's servers…");
  const form = h("div", { class: "facets", style: "margin:0" }, scope, limit, go);
  const savedLine = h("p", { class: "faint", style: "margin:0" });        // saved snaps are fetched from their own pages
  savedLine.hidden = true;
  // Everything below is filled in place, so a download that is running never closes a list or resets a choice the examiner is making.
  const fill = async () => {
    const d = await api("/api/remote"), by = Object.fromEntries(d.summary.by_status.map(x => [x.status, x])), got = by.recovered || { n: 0, bytes: 0 };
    const item = (t, n, small) => h("div", null, h("dt", null, t), h("dd", null, fmtN(n), small ? h("small", null, small) : null));
    stats.replaceChildren(item("Asked so far", d.attempted), item("Recovered", got.n, fmtBytes(got.bytes || 0)), item("No longer on the servers", (by["not on server"] || { n: 0 }).n),
      ...(by.undecryptable ? [item("Not readable", by.undecryptable.n)] : []), item("Still to ask", d.todo.all));
    SCOPES.forEach(([v, l], i) => { scope.options[i].textContent = `${l} (${d.todo[v] ? `${fmtN(d.todo[v])} of ${fmtN(d.pool[v])} still to ask` : "all answered"})`; });
    const sv = d.saved || { objects: 0 };
    savedLine.hidden = !sv.objects;
    if (sv.objects) savedLine.replaceChildren(`Memories and My Eyes Only are fetched from their own pages and are not counted here: ${fmtN(sv.fetched)} of ${fmtN(sv.objects)} stored objects fetched. `,
      h("a", { href: "#/memories" }, "Open Memories"));
    const r = d.last_run;
    last.hidden = !r;
    if (r) {
      const of = r.items ? ` ${fmtN(r.left ?? 0)} of its ${fmtN(r.items)} items are left.` : "";
      last.replaceChildren(h("div", null, h("strong", null, `Last run: ${(JOB_END[r.outcome] || "ended").toLowerCase()}`), ` · ${fmtTs(Date.parse(r.ts), false)}.`,
        r.outcome === "finished" && !r.left ? "" : h("span", null, of + (r.message ? " " + r.message : ""))),
        r.left || r.outcome === "cut off" ? h("button", { class: "btn sm", type: "button", onclick: () => startFetch({ scope: r.scope || "missing", conv: r.conversation || "" }, "the items that are still without an answer") }, "Continue…") : "");
    }
  };
  const showFiles = async () => {
    const first = await api("/api/remote_media", { limit: 120 });
    if (!first.total) { files.replaceChildren(); return; }
    const tile = r => h("div", { class: "tile", role: "button", tabindex: 0, onclick: () => { if (r.message) { CHAT.msg = r.message.id; location.hash = "#/chats/" + r.message.conv_id; } } },
      h("div", { class: "im" }, serverThumbPlain(r), r.message && r.message.recovery_status !== "live" ? h("span", { class: "imbadge rec" }, "deleted message") : null),
      h("div", { class: "cap" }, h("div", { style: "font-weight:600" }, r.sender ? (r.sender.owner ? "Owner" : r.sender.name) : r.type), h("div", { class: "faint" }, r.message ? fmtTs(r.message.created_ts, false) : fmtBytes(r.plain_size))));
    const grid = h("div", { class: "grid gallery srvgrid" }, first.rows.map(tile));
    files.replaceChildren(h("h3", { class: "srvhead", style: "margin:4px 0 8px" }, `Recovered from the servers (${fmtN(first.total)})`), grid,
      autoMore({ total: first.total, noun: "files", count: () => grid.children.length, load: async () => { const n = await api("/api/remote_media", { limit: 120, offset: grid.children.length }); grid.append(...n.rows.map(tile)); return n.rows.length; } }));
  };
  let shown = null, ticks = 0;
  const onJob = j => {
    if (!box.isConnected) { if (shown !== null) JOB.hooks.delete(onJob); return; }
    const was = shown; shown = !!j.running;
    form.hidden = shown; running.hidden = !shown;
    if (shown) { last.hidden = true; running.textContent = `A download is running: ${fmtN(j.done || 0)} of ${j.total == null ? "…" : fmtN(j.total)} asked. The card at the bottom right shows its progress and can stop it.`; }
    if ((shown && ++ticks % 10 === 0) || (was && !shown)) fill().catch(() => {});
    if (was && !shown) showFiles().catch(() => {});
  };
  box.append(h("div", { class: "ph" }, icon("cloud"), h("h3", null, "Recover media from Snapchat's servers"), h("span", { style: "flex:1" }), h("span", { class: "chip warn" }, "uses the network")),
    h("div", { class: "pb", style: "display:grid;gap:12px" },
      h("p", { style: "margin:0;max-width:80ch" }, "Each message keeps its media's ID and decryption key even when the file is not on the phone. While Snapchat's servers still hold the file, the tool can download and decrypt it, including media of messages that were deleted from the phone. Snapchat removes server copies after its own retention period, so older items are usually gone."),
      stats, last, running, form, savedLine, files));
  running.hidden = true;
  try { await fill(); await showFiles(); } catch (e) { stats.replaceChildren(h("div", { class: "err", role: "alert" }, "The download records could not be read: " + e.message)); }
  JOB.hooks.add(onJob);
  requestAnimationFrame(() => { if (JOB.now) onJob(JOB.now); });
  return box;
}
function serverThumbUrl(rel) { return "/thumb?src=server&rel=" + encodeURIComponent(rel); }
function serverThumbPlain(r) {
  const media = (r.members || []).find(x => x.role === "media" && x.path); const type = media ? media.type : r.type, rel = media ? media.path : r.path;
  return type === "mp4" ? videoPoster(remoteUrl(rel)) : ["jpeg", "png", "webp", "gif"].includes(type) ? h("img", { src: serverThumbUrl(rel), loading: "lazy", alt: "" }) : icon("file");
}

// ------------------------------------------------------------------ stories
let STORY = { kind: "", q: "", cached: false, fof: "", from: "", to: "" };
async function vStories() {
  const squery = offset => ({ kind: STORY.kind, q: STORY.q, cached: STORY.cached ? "1" : "", fof: STORY.fof, offset, limit: portion(offset),
    from: STORY.from ? dayStartMs(STORY.from) : "", to: STORY.to ? dayEndMs(STORY.to) : "" });
  const d = await api("/api/stories", squery(0));
  if (!d.kinds.length) return page(head("Stories", "Stories the device knew about."), h("div", { class: "empty-state" }, h("h3", null, "No story records in this case"), "The stories tables were not present or held no rows."));
  const tabs = h("div", { class: "pills" }, h("a", { href: "#/stories", "aria-selected": String(!STORY.kind), onclick: e => { e.preventDefault(); STORY.kind = ""; route(); } }, "All", h("span", { class: "n" }, fmtN(d.kinds.reduce((a, k) => a + k.n, 0)))),
    d.kinds.map(k => h("a", { href: "#/stories", "aria-selected": String(STORY.kind === k.k), onclick: e => { e.preventDefault(); STORY.kind = k.k; route(); } }, String(k.k || "Unknown").replace(/_/g, " ").toLowerCase().replace(/^./, c => c.toUpperCase()), h("span", { class: "n" }, fmtN(k.n)))));
  const storyRow = s => h("tr", null,
    h("td", null, s.who && s.who.id ? h("a", { class: "pcell plain", href: "#/person/" + s.who.id }, avatar(s.who.name, s.who.id, false, s.who.avatar), h("span", { style: "font-weight:600" }, s.who.name)) : (s.mob_display_name || s.display_name || s.friend_display_name || s.friend_username || "—")),
    h("td", null, String(s.kind_name || "").toLowerCase()), h("td", { class: "num" }, s.cached_story_snaps || ""),
    h("td", { class: "nowrap" }, isoShow(s.first_post_time_from_seq)), h("td", { class: "nowrap" }, isoShow(s.latest_post_time_from_seq)),
    h("td", null, +s.is_friend_of_friend ? h("span", { class: "chip", title: "The app showed this story because its owner shares a friend with the account owner" }, "friend of a friend") : ""), h("td", null, provBtn(s._source)));
  const srows = d.stories.slice();
  const tb = h("tbody", null, srows.map(storyRow));
  const smore = autoMore({ total: d.total, noun: "stories", count: () => srows.length, load: async () => { const n = await api("/api/stories", squery(srows.length)); srows.push(...n.stories); tb.append(...n.stories.map(storyRow)); return n.stories.length; } });
  const fof = d.fof || {};
  const a = d.audience || {};
  const audience = (a.my_story || (a.excluded || []).length || (a.postable || []).length || (a.private_in || []).length) ? h("div", { class: "cols", style: "margin-bottom:16px" },
    h("div", { class: "panel" }, h("div", { class: "ph" }, icon("eye"), h("h3", null, "Who the owner's stories go to")),
      h("div", { class: "pb" }, h("dl", { class: "kv" },
        a.my_story ? [h("dt", null, "My Story audience"), h("dd", null, h("strong", null, a.my_story.label), " ", basis("SCHEMA"), " ", provBtn(a.my_story.source),
          h("div", { class: "faint", style: "font-size:12px" }, "The wording the app stored for the My Story destination" + (a.my_story.override != null ? `; privacy override code ${a.my_story.override}` : "") + "."))] : null,
        h("dt", null, `Excluded from My Story (${(a.excluded || []).length})`), h("dd", null, (a.excluded || []).length ? [h("div", { class: "users" }, a.excluded.map(u => h("a", { class: "chip", href: "#/person/" + u.id }, u.name, u.status ? h("span", { class: "faint" }, " · " + u.status) : null))),
          h("div", { class: "faint", style: "font-size:12px;margin-top:4px" }, "The app's own list of people who must not see My Story. ", basis("SCHEMA"), " ", provBtn(a.excluded[0].source))] : h("span", { class: "faint" }, "No one is listed.")),
        (a.postable || []).length ? [h("dt", null, "Places the owner can post to"), h("dd", null, a.postable.map(s => h("div", { style: "display:flex;gap:6px;align-items:center" }, s.plain, s.display_name && s.plain.indexOf(s.display_name) < 0 ? h("span", { class: "faint" }, "“" + s.display_name + "”") : null, +s.cached_story_snaps ? h("span", { class: "chip" }, fmtN(+s.cached_story_snaps) + " snaps cached") : null, provBtn(s._source))))] : null,
        a.quick_add ? [h("dt", null, "Shown in Quick Add"), h("dd", null, String(a.quick_add.value) === "1" ? "Yes" : "No", " ", provBtn(a.quick_add.source))] : null),
        h("p", { class: "faint", style: "font-size:12px;margin:10px 0 0" }, (d.snaps || []).some(x => +x.is_mine) ? "Posts to the account holder's own story that the phone still holds are listed under Story snaps below, with the view counts it recorded. It does not keep a list of who viewed them."
          : "The device does not keep a list of who viewed the account holder's own story posts, and no post of that story is cached in this case."))),
    h("div", { class: "panel" }, h("div", { class: "ph" }, icon("shield"), h("h3", null, "Private stories shared with selected people"), h("span", { class: "chip", style: "margin-left:auto" }, fmtN((a.private_in || []).length))),
      h("div", { class: "pb" }, (a.private_in || []).length ? [h("div", { class: "tablewrap", style: "max-height:320px" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Story"), h("th", null, "Created by"), h("th", null, "Created"), h("th", null, "Latest post"), h("th", null, ""))),
        h("tbody", null, a.private_in.map(s => h("tr", null, h("td", null, s.name || "(unnamed)", +s.private_flag ? h("span", { class: "chip", style: "margin-left:6px" }, "private") : null),
          h("td", null, s.creator_who ? h("a", { class: "plain", href: "#/person/" + s.creator }, s.by_owner ? "Owner" : s.creator_who.name) : ""),
          h("td", { class: "nowrap" }, isoShow(s.created)), h("td", { class: "nowrap" }, isoShow(s.latest_post_time_from_seq)), h("td", null, provBtn(s._source))))))),
        h("p", { class: "faint", style: "font-size:12px;margin:10px 0 0" }, "A story of this kind is visible only to people its creator picked, so its presence here shows the owner was in that audience. The device stores the creator and the name, not the list of the other viewers.")]
        : h("span", { class: "faint" }, "None in this case.")))) : null;
  return page(head("Stories", "Who the owner's stories go to, private stories shared with selected people, stories the device knew about, and what was watched in Discover and Spotlight."), audience, tabs,
    h("div", { class: "facets", style: "margin-top:12px" }, searchBox(STORY.q, v => { STORY.q = v; route(); }, "Find by name or username", 230),
      segControl([["", "Everyone"], ["0", "Friends", fof["0"] || 0], ["1", "Friend of a friend", fof["1"] || 0]], STORY.fof, v => { STORY.fof = v; route(); }, "Whose stories"),
      dateRange({ value: { from: STORY.from, to: STORY.to }, onchange: v => { STORY.from = v.from; STORY.to = v.to; route(); }, label: "Latest post between" }),
      toggleChip("With snaps cached", STORY.cached, v => { STORY.cached = v; route(); }),
      clearFilters(!!(STORY.q || STORY.fof || STORY.cached || STORY.from || STORY.to), () => { Object.assign(STORY, { q: "", cached: false, fof: "", from: "", to: "" }); route(); }),
      h("span", { class: "fcount" }, `${fmtN(d.total)} stories`), h("a", { class: "btn sm", style: "margin-left:auto", href: "#/artifacts/stories" }, icon("stack"), "Open as table")),
    STORY.fof === "1" ? h("p", { class: "note", style: "margin:0 0 12px" }, "“Friend of a friend” is the app's own mark on a story: it was offered to the owner because its poster shares a friend with them. The phone does not record which friend.") : null,
    d.stories.length ? [h("div", { class: "tablewrap", style: "max-height:none" }, h("table", { class: "t people" }, h("thead", null, h("tr", null, h("th", null, "Story of"), h("th", null, "Kind"), h("th", { class: "num" }, "Snaps cached"), h("th", null, "First post"), h("th", null, "Latest post"), h("th", null, "Shown because"), h("th", null, ""))), tb)), smore]
      : h("div", { class: "empty-state" }, h("h3", null, "No story matches these filters"), "Clear a filter to see more."),
    h("h2", null, "Story snaps cached on the device", h("span", { class: "cnt", style: "margin-left:8px;font-size:12px;font-weight:500;color:var(--ink-3)" }, fmtN(d.snaps.length))),
    d.snaps.length ? h("div", { class: "tablewrap", style: "max-height:420px" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Story"), h("th", null, "Posted by"), h("th", null, "Posted"), h("th", null, "Type"), h("th", null, "Caption"), h("th", { class: "num" }, "Views"), h("th", null, "Kind"), h("th", null, "Source"))),
      bodyOf(d.snaps, s => h("tr", null, h("td", null, s.story_display_name || ""), h("td", null, s.poster_user_id ? h("a", { href: "#/person/" + s.poster_user_id }, s.poster_display_name || s.poster_user_id.slice(0, 8)) : (+s.is_mine ? "Owner" : "")), h("td", { class: "nowrap" }, s.when ? isoShow(s.when) : ""), h("td", null, [String(s.snap_media_type_name || "").toLowerCase().replace(/^./, c => c.toUpperCase()), +s.display_seconds > 0 ? `${+s.display_seconds} s` : ""].filter(Boolean).join(" · ")),
        h("td", { class: "wrap" }, s.caption || ""), h("td", { class: "num" }, s.friend_view_count != null && s.friend_view_count !== "" ? fmtN(+s.friend_view_count) : ""),
        h("td", null, String(s.story_kind_name || "").toLowerCase()), h("td", null, provBtn(s._source)))))) : h("p", { class: "faint" }, "None."),
    h("h2", null, "Watched in Discover and Spotlight", h("span", { class: "cnt", style: "margin-left:8px;font-size:12px;font-weight:500;color:var(--ink-3)" }, fmtN(d.views.length))),
    d.views.length ? h("div", { class: "tablewrap", style: "max-height:420px" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Started"), h("th", null, "Creator"), h("th", null, "Title"), h("th", null, "Kind"), h("th", { class: "num" }, "Watched"), h("th", null, "To the end"), h("th", null, "Source"))),
      bodyOf(d.views, v => h("tr", null, h("td", { class: "nowrap" }, fmtTs(+v.view_start_ms)), h("td", null, v.creator_display_name || ""), h("td", { class: "wrap" }, v.title || ""), h("td", null, String(v.type_name || "").toLowerCase().replace(/_/g, " ")), h("td", { class: "num" }, v.view_duration_ms ? (v.view_duration_ms / 1000).toFixed(1) + " s" : ""), h("td", null, +v.fully_viewed ? "yes" : ""), h("td", null, provBtn(v._source)))))) : h("p", { class: "faint" }, "None."));
}

// ------------------------------------------------------------------ deleted content & traces
async function vTraces() {
  const d = await api("/api/traces");
  const n = d.numbering, r = d.recovered, t = d.turn;
  const cell = (label, val, sub, href, tape) => h("div", null, h(href ? "a" : "span", href ? { href } : null, h("dt", null, label), h("dd", { class: tape ? "tapeval" : null }, val, sub ? h("small", null, sub) : null)));
  const ledger = h("dl", { class: "ledger" },
    cell("Deleted messages recovered", fmtN(r.total), "content rebuilt from deleted space", "#/list/recovered", true),
    cell("Message numbers no longer stored", fmtN(n.total_missing), `across ${fmtN(n.conversations_with_gaps)} conversations`, null, true),
    cell("Conversations known only by a trace", fmtN(t.total - t.known), "in the turn log, not in the message database", null, true),
    cell("Replies to a message that is gone", fmtN(d.dangling_replies.length)),
    cell("Notifications for a message that is gone", fmtN(d.notifications.length)),
    cell("Calls recovered", fmtN(d.calls_recovered), "deleted from the call log", "#/calls", !!d.calls_recovered),
    cell("Media referenced only", fmtN(d.media.referenced_only), "address and key stored, file not cached", "#/recovery"),
    cell("Cache entries whose file is gone", fmtN(d.media.claims_without_file), null, "#/artifacts/chat_media_claims_without_file"),
    cell("Cache deletions recorded", fmtN(d.media.tombstones), null, "#/artifacts/cache_tombstones"),
    (() => {      // what was recovered about the person leads; app state and downloaded content are named with their size, not added to it
      const og = d.other_groups || [], of = id => (og.find(x => x.id === id) || { rows: 0 }).rows;
      const rest = [["other", "not classified"], ["app", "app state"], ["catalogue", "content catalogue"]].filter(([id]) => of(id)).map(([id, l]) => `${fmtN(of(id))} ${l}`);
      return og.length ? cell("Account-data rows recovered in other databases", fmtN(of("account")), rest.length ? "also " + rest.join(" · ") : null, "#/recovered", true)
        : cell("Rows recovered in other databases", fmtN(d.other_rows.reduce((a, x) => a + x.n, 0)), d.other_rows.map(x => `${fmtN(x.n)} ${x.status}`).join(" · "), "#/recovered", true);
    })());
  const gapT = h("div", { class: "tablewrap", style: "max-height:460px" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, h("th", null, "Conversation"), h("th", { class: "num" }, "Stored"), h("th", { class: "num" }, "Numbers seen"), h("th", { class: "num" }, "Not stored"), h("th", { class: "num" }, "Before the first"), h("th", null, "Largest gap"))),
    bodyOf(n.conversations, g => h("tr", { class: "clickable", onclick: () => location.hash = "#/chats/" + g.conv_id },
      h("td", null, g.name), h("td", { class: "num" }, fmtN(g.stored)), h("td", { class: "num mono" }, `${g.lowest}–${g.highest}`),
      h("td", { class: "num" }, h("span", { class: "chip tape" }, fmtN(g.missing))), h("td", { class: "num" }, fmtN(g.before_first)),
      h("td", null, g.largest ? `${fmtN(g.largest.missing)} between ${fmtDate(g.largest.after_ts)} and ${fmtDate(g.largest.before_ts)}` : "")))));
  const msgRows = (rows, extra) => h("div", { class: "tablewrap", style: "max-height:320px" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, h("th", null, "Time"), h("th", null, "Conversation"), h("th", null, "Sender"), h("th", null, "Content"), h("th", null, extra[0]), h("th", null, "Source"))),
    h("tbody", null, rows.map(m => h("tr", { class: "clickable", onclick: () => { CHAT.msg = m.id; location.hash = "#/chats/" + m.conv_id; } },
      h("td", { class: "nowrap" }, fmtTs(m.created_ts)), h("td", null, m.conversation || (m.conv_id || "").slice(0, 8)), h("td", null, (m.sender || {}).owner ? "Owner" : (m.sender || {}).name),
      h("td", { class: "wrap" }, m.text || m.summary || kindLabel(m.kind)), h("td", null, extra[1](m)), h("td", null, provBtn(m.source)))))));
  return page(head("Deleted content and traces", "What was deleted, what was recovered, and the marks that deleted content left elsewhere in the evidence. Absence of a message is never proof that it did not exist; these traces show where something did."),
    ledger,
    h("h2", null, "Recovered messages"),
    h("div", { class: "cols" },
      h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, "By type")), h("div", { class: "pb" }, bars(r.by_kind.map(k => ({ label: kindLabel(k.kind), n: k.n, href: "#/list/recovered" }))))),
      h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, "Where they were found")), h("div", { class: "pb" }, bars(r.by_origin.map(o => ({ label: originLabel(o.origin), n: o.n, sub: o.confidence + " confidence" }))),
        h("p", { class: "faint", style: "font-size:12px;margin:10px 0 0" }, "High = an intact database cell. Medium = carved from free space where the first bytes of the cell were overwritten.")))),
    h("div", { class: "panel", style: "margin-top:16px" }, h("div", { class: "ph" }, h("h3", null, "Conversations with the most recovered messages")), h("div", { class: "pb" }, bars(r.by_conversation.slice(0, 12).map(c => ({ label: c.name, n: c.n, sub: fmtDate(c.first_ts) + " to " + fmtDate(c.last_ts), href: "#/chats/" + c.conv_id }))))),
    h("h2", null, "Message numbers that are no longer stored"),
    h("p", { class: "note" }, `Snapchat numbers the messages of each conversation in order. On this evidence the numbers follow time in ${fmtN(n.pairs_in_time_order)} of ${fmtN(n.pairs_in_time_order + n.pairs_out_of_order)} neighbouring pairs, so a jump in the numbers marks messages that were once in the conversation and are not on the device now (viewed and expired, deleted, or never downloaded). Recovered messages are counted as stored. The count is a lower bound on what existed; it does not say why a message is gone.`, " ", basis(n.pairs_out_of_order ? "INFER" : "DATA")),
    gapT,
    h("h2", null, "Conversations known only from the turn log", h("span", { class: "cnt", style: "margin-left:8px;font-size:12px;font-weight:500;color:var(--ink-3)" }, fmtN(t.total - t.known))),
    h("p", { class: "note" }, `The app keeps a small log of the latest message sent, received and viewed per conversation (turn_db). It names ${fmtN(t.total)} conversations; only ${fmtN(t.known)} of them still exist in the message database. For the rest the log proves that an exchange happened and when, but the identifier alone does not say with whom.`, t.types.length ? " Events: " + t.types.map(x => `${x.t} ${fmtN(x.n)}`).join(" · ") + "." : ""),
    t.only.length ? h("div", { class: "tablewrap", style: "max-height:320px" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Conversation ID"), h("th", null, "Turn events"), h("th", null, "Latest turn event"), h("th", null, "Also in the send-to store"), h("th", null, "Source"))),
      bodyOf(t.only, x => h("tr", null, h("td", { class: "mono nowrap" }, x.conversation_id), h("td", null, String(x.types || "").replace(/,/g, ", ")), h("td", { class: "nowrap" }, fmtTs(+x.last_ms)),
        h("td", null, (x.sendto || []).map(sx => h("div", { style: "display:flex;gap:6px;align-items:center;white-space:nowrap" }, sx.kind, h("span", { class: "faint" }, fmtTs(+sx.ms, false)), provBtn(sx.source)))), h("td", null, provBtn(x._source)))))) : null,
    t.also_in_sendto ? h("p", { class: "faint" }, `${fmtN(t.also_in_sendto)} of these conversations are also named by a second store (last snap or chat sent, received or viewed), which corroborates that they existed.`) : null,
    t.total - t.known > t.only.length ? h("p", { class: "faint" }, `Showing the ${fmtN(t.only.length)} most recent. `, h("a", { href: "#/artifacts/turn_events" }, "Open the full table")) : null,
    h("h2", null, "Replies to a message that is gone", h("span", { class: "cnt", style: "margin-left:8px;font-size:12px;font-weight:500;color:var(--ink-3)" }, fmtN(d.dangling_replies.length))),
    d.dangling_replies.length ? msgRows(d.dangling_replies, ["Replied to", m => h("span", { class: "mono" }, "message #" + m.quoted_server_id)]) : h("p", { class: "faint" }, "Every reply on the device still has the message it quotes."),
    h("h2", null, "Notifications for a message that is gone", h("span", { class: "cnt", style: "margin-left:8px;font-size:12px;font-weight:500;color:var(--ink-3)" }, fmtN(d.notifications.length))),
    d.notifications.length ? h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Received"), h("th", null, "Type"), h("th", null, "About"), h("th", null, "Title"), h("th", null, "Conversation"), h("th", null, "Source"))),
      bodyOf(d.notifications, x => h("tr", null, h("td", { class: "nowrap" }, fmtTs(+x.received_ts)), h("td", null, x.type || ""), h("td", null, x.subject && x.subject.id ? h("a", { href: "#/person/" + x.subject.id }, x.subject.name) : ""), h("td", { class: "wrap" }, x.title || ""),
        h("td", null, x.conversation_id ? h("a", { href: "#/chats/" + x.conversation_id }, x.conversation || x.conversation_id.slice(0, 8)) : ""), h("td", null, provBtn(x._source)))))) : h("p", { class: "faint" }, "None."),
    h("h2", null, "Messages without readable content", h("span", { class: "cnt", style: "margin-left:8px;font-size:12px;font-weight:500;color:var(--ink-3)" }, fmtN(d.unreadable.length))),
    d.unreadable.length ? msgRows(d.unreadable, ["State", m => h("span", { class: "chip" }, String(m.state || "").replace(/_/g, " ").toLowerCase())]) : h("p", { class: "faint" }, "None."),
    h("p", { class: "faint", style: "margin-top:18px" }, `${fmtN(d.empty_conversations)} conversations exist in the message database with no message at all, live or recovered. `, h("a", { href: "#/chats" }, "Open Chats and choose “Empty”"), "."));
}
VIEWS.traces = vTraces;

// ------------------------------------------------------------------ account & settings
function deviceHistoryBox(dh) {
  const rows = (dh && dh.devices) || [];
  if (!rows.length) return null;
  const latest = [...rows].filter(r => r.last_ts).sort((a, b) => b.last_ts - a.last_ts)[0] || rows[rows.length - 1];
  return h("section", { style: "margin:0 0 18px" },
    h("h2", null, "Phone and app versions"),
    h("p", { class: "faint", style: "max-width:80ch" }, "Snapchat writes the app version, the Android release and the phone model into every Memory it saves. ",
      `Latest: Snapchat ${latest.app} on Android ${latest.android}, model ${latest.model}. `, basis("DATA"), " ",
      "Dates come from Memories saved the day they were captured. Snapchat re-writes older Memories when it migrates them, so a version that appears on Memories captured before an older version was last used carries re-written records; its dates are not when it was installed."),
    h("div", { class: "tablewrap" }, h("table", { class: "t" },
      h("thead", null, h("tr", null, h("th", null, "Snapchat"), h("th", null, "Android"), h("th", null, "Model"), h("th", null, "Used from"), h("th", null, "Last used"), h("th", { class: "num" }, "Memories"), h("th", null, ""))),
      h("tbody", null, [...rows].reverse().map(r => h("tr", null,
        h("td", { class: "mono" }, r.app), h("td", null, r.android), h("td", { class: "mono" }, r.model),
        h("td", { class: "nowrap" }, r.first_ts ? fmtTs(r.first_ts, false) : "—"), h("td", { class: "nowrap" }, r.last_ts ? fmtTs(r.last_ts, false) : "—"),
        h("td", { class: "num" }, fmtN(r.count)),
        h("td", { class: "faint" },
          r.out_of_order ? h("div", { title: "This version appears on Memories captured before an older version was last used, so it re-wrote older Memories; its dates are not when it was installed" }, "also on older Memories it re-wrote ", basis("INFER")) : null,
          r.resaved ? h("div", { title: "Memories this version saved more than a day after they were captured (for example a snap saved from a chat later); they do not date the version" }, `${fmtN(r.resaved)} saved later than captured`) : null)))))));
}
async function vAccount() {
  const d = await api("/api/account");
  const dh = await api("/api/device_history").catch(() => null);
  const o = d.owner || {};
  const show = x => x.kind === "ms" && +x.value ? fmtTs(+x.value) : (x.kind === "bool" ? (String(x.value) === "1" || String(x.value) === "true" ? "Yes" : "No") : String(x.value));
  const idRows = d.identity.map(x => [h("dt", null, x.label), h("dd", { class: /(_id|uuid)$/.test(x.key) ? "mono" : "" }, show(x), " ", basis(x.basis || "DATA"), " ", provBtn(x.source))]);
  const areas = [...new Set(d.settings.map(x => x.area))];
  const a = d.audience || {};
  const panels = areas.map(ar => h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, ar)),
    h("div", { class: "pb" }, h("dl", { class: "kv fit" }, d.settings.filter(x => x.area === ar).map(x => [h("dt", null, x.label),
      h("dd", null, show(x), x.time_ms ? h("span", { class: "faint" }, " · set " + fmtTs(+x.time_ms)) : null, " ", basis(x.basis), " ", provBtn(x.source),
        x.note ? h("div", { class: "faint", style: "font-size:12px" }, x.note) : null, h("span", { class: "k" }, x.key))])),
      ar === "Stories" ? h("dl", { class: "kv fit", style: "margin-top:8px" },
        a.my_story ? [h("dt", null, "My Story audience"), h("dd", null, h("strong", null, a.my_story.label), " ", basis("SCHEMA"), " ", provBtn(a.my_story.source))] : null,
        h("dt", null, "Excluded from My Story"), h("dd", null, (a.excluded || []).length ? h("div", { class: "users" }, a.excluded.map(u => h("a", { class: "chip", href: "#/person/" + u.id }, u.name))) : h("span", { class: "faint" }, "No one is listed"), " ", h("a", { href: "#/stories" }, "Story details"))) : null,
      ar === "My Selfie and AI" && d.bloops_files ? h("p", { style: "margin:10px 0 0;font-size:13px" }, `${fmtN(d.bloops_files)} My Selfie / Cameos files are cached on the device. `, h("a", { href: "#/media" }, "Open Media")) : null)));
  return page(head("Account & settings", "The account this device belonged to, and the security and privacy settings the phone recorded. Every value links to the record it came from."),
    h("div", { class: "cols wide" },
      h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, "Identity"), h("span", { style: "flex:1" }), o.id ? h("a", { href: "#/person/" + o.id }, "Open profile") : null),
        h("div", { class: "pb" }, h("div", { class: "idcard", style: "margin-bottom:12px" }, avatar(o.name, o.id, true, o.avatar), h("div", null, h("div", { style: "font-weight:650;font-size:16px" }, o.name || ""), h("div", { class: "faint" }, o.username ? "@" + o.username : ""),
          d.plus && String(d.plus.value) === "1" ? h("span", { class: "chip accent", style: "margin-top:4px" }, "Snapchat+ subscriber ", provBtn(d.plus.source)) : null)),
          h("dl", { class: "kv fit" }, idRows))),
      ...panels),
    deviceHistoryBox(dh),
    h("h2", null, "Not kept on the phone"), h("ul", { style: "margin:0;padding-left:18px;font-size:13px;max-width:78ch" }, d.not_on_device.map(t => h("li", null, t))),
    d.core.length ? h("details", { style: "margin-top:16px" }, h("summary", null, `Account record as synced from Snapchat (${d.core.length} numbered properties)`),
      h("p", { class: "faint", style: "font-size:12.5px;max-width:78ch" }, "core.db keeps the owner's account record as numbered properties without names. A meaning is given only where the content makes it plain (a date, an e-mail address, a phone number) or the value equals one known from another source."),
      h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "No."), h("th", null, "Group"), h("th", null, "Value"), h("th", null, "Meaning"), h("th", null, ""))),
        h("tbody", null, d.core.map(c => h("tr", null, h("td", { class: "num" }, c.property_no), h("td", null, c.grp), h("td", { class: "mono wrap" }, String(c.value ?? "")), h("td", null, c.meaning_guess || h("span", { class: "faint" }, "not established")), h("td", null, provBtn(c._source)))))))) : null);
}
VIEWS.account = vAccount;

// register
VIEWS.overview = vDashboard; VIEWS.calls = vCalls; VIEWS.list = vList; VIEWS.recovery = vRecovery; VIEWS.stories = vStories;
