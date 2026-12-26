/* SnapInsight front-end, part 2: provenance viewer, people, person profile, command palette.
   Loaded after app.js (uses its helpers) and before boot.js. Evidence is inserted as text only. */
"use strict";

// ------------------------------------------------------------------ provenance
function provBtn(source, label = "Trace") {
  if (!source) return null;
  return h("button", { class: "provbtn", "data-src": source, "aria-label": "Trace the source", title: "Show where this comes from: " + source, onclick: e => { e.stopPropagation(); e.preventDefault(); provSheet(source); },
    onkeydown: e => e.stopPropagation() }, icon("link"), label);
}
function provLine(source) {
  if (!source) return null;
  return h("div", { class: "prov provline" }, h("span", { class: "ref" }, source), provBtn(source, "Trace"));
}
function citation(p) {
  const f = p.file || {};
  const bits = [f.relpath];
  if (p.kind === "row") bits.push(`table ${p.table}`, `rowid ${p.rowid}`, p.column ? `column ${p.column}` : null);
  if (p.kind === "carved") bits.push(p.origin, `page ${p.page}`, p.frame !== undefined ? `WAL frame ${p.frame}` : null, `byte offset ${p.abs_offset} of ${p.byte_file}`);
  return bits.filter(Boolean).join(", ") + (f.sha256 ? ` — file SHA-256 ${f.sha256}` : "") + ` — SnapInsight ${OV?.meta?.tool_version || ""}`;
}
async function provSheet(source) {
  const body = h("div", { style: "display:grid;gap:16px" }, h("div", { class: "skel" }), h("div", { class: "skel", style: "width:70%" }));
  sheetLayer("Trace: where this comes from", true, body);
  let p;
  try { p = await api("/api/provenance", { src: source }); } catch (e) { body.replaceChildren(h("div", { class: "err", role: "alert" }, "Could not trace this reference: " + e.message)); return; }
  const kids = [];
  kids.push(h("div", null, h("h4", { class: "lbl" }, "Reference"), h("div", { class: "prov provline" }, h("span", { class: "ref" }, p.source), copyBtn(p.source, "Copy reference"))));
  if (p.note) kids.push(h("p", { class: "note" }, p.note));
  if (p.file) {
    const f = p.file;
    const verify = h("button", { class: "btn", onclick: async e => {
      const btn = e.currentTarget; btn.disabled = true; btn.lastChild.textContent = "Hashing…";
      try { const r = await api("/api/verify_file", { rel: f.relpath }); btn.parentNode.replaceWith(verifyBlock(r)); }
      catch (err) { btn.replaceWith(h("span", { class: "chip danger" }, icon("alert"), "The file could not be read: " + err.message)); }
    } }, icon("shield"), "Re-verify hash now");
    kids.push(h("div", null, h("h4", { class: "lbl" }, "Evidence file"), h("dl", { class: "kv" },
      h("dt", null, "Path"), h("dd", { class: "mono" }, f.relpath),
      h("dt", null, "Size"), h("dd", null, fmtN(f.size) + " bytes · " + (f.magic || "unknown type") + " · " + (f.category || "")),
      h("dt", null, "SHA-256"), h("dd", { class: "mono" }, f.sha256 || "—"),
      h("dt", null, "MD5"), h("dd", { class: "mono" }, f.md5 || "—")),
      h("div", { style: "margin-top:10px;display:flex;gap:8px;flex-wrap:wrap" }, p.available ? verify : h("span", { class: "chip warn" }, "Evidence folder not reachable"),
        p.available && ["jpeg", "png", "webp", "gif", "mp4"].includes(f.magic) ? h("a", { class: "btn", href: fileUrl(f.relpath), target: "_blank", rel: "noopener" }, icon("eye"), "Open file") : null)));
  }
  if (p.steps && p.steps.length) kids.push(h("div", null, h("h4", { class: "lbl" }, "How the tool reached it"), h("ol", { class: "steps" }, p.steps.map(s => h("li", null, s)))));
  if (p.raw) {
    if (p.raw.error) kids.push(h("div", { class: "err" }, "The raw record could not be re-read: " + p.raw.error));
    else if (!p.raw.rows.length) kids.push(h("p", { class: "note" }, p.guessed ? "No row has that rowid; the number is the table's own key. Use the query below with the right key column." : "No row with that rowid exists in the database as it stands now."));
    else for (const row of p.raw.rows) {
      kids.push(h("div", null, h("h4", { class: "lbl" }, `Raw record, re-read from the evidence${p.raw.rows.length > 1 ? " (one of " + p.raw.rows.length + ")" : ""}`),
        h("div", { class: "tablewrap", style: "max-height:340px" }, h("table", { class: "t rawrow" }, h("tbody", null, row.map(c =>
          h("tr", { class: c.col === p.column ? "sel" : null }, h("td", { class: "mono", style: "width:38%" }, c.col),
            h("td", { class: "wrap" + (c.blob ? " mono" : "") }, c.v === null ? h("span", { class: "faint" }, "NULL") : String(c.v), c.blob ? h("span", { class: "faint" }, ` (${fmtN(c.blob)} bytes)`) : null, c.masked ? h("span", { class: "chip warn", style: "margin-left:6px" }, "masked") : null,
              (t => t ? h("div", { class: "faint epoch" }, "= ", fmtTs(t.ms), " · ", h("span", { class: "mono" }, isoTs(t.ms)), ` · ${t.unit}`) : null)(c.blob || c.masked ? null : storedTime(c.col, c.v)))))))),
        h("p", { class: "faint", style: "font-size:12px;margin:6px 0 0" }, "The database was " + p.raw.how + ".")));
    }
  }
  if (p.bytes) {
    kids.push(h("div", null, h("h4", { class: "lbl" }, `Raw bytes in ${p.byte_file} at offset ${fmtN(p.abs_offset)} (0x${p.abs_offset.toString(16)})`),
      h("div", { class: "hexdump", role: "table", "aria-label": "Hex dump" }, p.bytes.rows.map(r => h("div", { class: "hx" + (r.mark ? " mark" : "") },
        h("span", { class: "o" }, r.off.toString(16).padStart(8, "0")), h("span", { class: "b" }, r.hex), h("span", { class: "a" }, r.txt)))),
      h("p", { class: "faint", style: "font-size:12px;margin:6px 0 0" }, "The highlighted line contains the first byte of the recovered record. Offsets are from the start of the file, in hexadecimal.")));
  }
  if (p.sql) kids.push(h("div", null, h("h4", { class: "lbl" }, "Reproduce with any SQLite tool (on a copy)"), h("div", { class: "prov provline" }, h("span", { class: "ref" }, p.sql), copyBtn(p.sql, "Copy query"))));
  if (p.file) { const c = citation(p); kids.push(h("div", null, h("h4", { class: "lbl" }, "Citation for a report"), h("div", { class: "prov provline" }, h("span", { class: "ref" }, c), copyBtn(c, "Copy citation")))); }
  body.replaceChildren(...kids);
  body.querySelector("tr.sel")?.scrollIntoView({ block: "center" });
}

// ------------------------------------------------------------------ people
let PEOPLE = { tab: "rel", q: "", has: "", sort: "recent" };
const REL_TABS = [
  ["rel", "Relationships", null], ["Friend (mutual)", "Friends", "Friend (mutual)"], ["Added by owner (not added back)", "Owner added", "Added by owner (not added back)"],
  ["Added the owner (pending)", "Added the owner", "Added the owner (pending)"], ["Blocked", "Blocked", "Blocked"], ["Removed / deleted", "Removed", "Removed / deleted"],
  ["service", "Snapchat's own", null], ["Suggested", "Suggested", "Suggested"], ["all", "Everyone", null],
];
// What each tab holds, said once under the tabs: a count without its meaning invites the wrong reading.
const REL_NOTES = {
  "Friend (mutual)": "Both sides added each other (friend link type 0). Snapchat's own two accounts are listed separately.",
  service: "Snapchat puts these accounts in every friends list itself. The friend link has no added time on either side: nobody added anybody.",
  Suggested: "Accounts the app offered in Quick Add. A suggestion is the app's doing: it does not show that the account holder knows the person, searched for them or looked at them.",
};
function relChip(st, u) {
  if (u && u.service) return h("span", { class: "chip", title: u.service_note || "" }, "Snapchat's own account");
  const s = st || "—";
  return h("span", { class: "chip" + (/mutual/i.test(s) ? " ok" : /block/i.test(s) ? " warn" : /owner$/i.test(s) ? " accent" : "") }, s);
}
async function vPeople(args) {
  if (args[0] !== undefined && args[0] !== "") PEOPLE.tab = args[0];
  const tab = REL_TABS.find(t => t[0] === PEOPLE.tab) || REL_TABS[0];
  const fetchPeople = offset => api("/api/people", { status: tab[2] || "", scope: tab[0] === "all" || tab[0] === "service" ? tab[0] : "", has: PEOPLE.has, q: PEOPLE.q, sort: PEOPLE.sort, limit: portion(offset), offset });
  let data = await fetchPeople(0);
  let rowsAll = data.people;
  const g = data.groups || {};
  const count = t => t[0] === "all" ? data.total : t[0] === "rel" ? g.relationships : t[0] === "service" ? g.service
    : t[0] === "Friend (mutual)" ? g.friends : (data.statuses.find(s => s.s === t[2]) || { n: 0 }).n;
  // A kind the case has none of is not offered as a tab (the app's own accounts and suggestions always are: their absence is a finding).
  const shown = REL_TABS.filter(t => ["rel", "Friend (mutual)", "service", "Suggested", "all"].includes(t[0]) || count(t) || t[0] === tab[0]);
  const tabs = h("div", { class: "pills", role: "tablist", "aria-label": "Relationship" }, shown.map(t =>
    h("a", { role: "tab", href: "#/people/" + encodeURIComponent(t[0]), "aria-selected": String(t[0] === tab[0]) }, t[1],
      h("span", { class: "n" }, count(t) == null ? "" : fmtN(count(t))))));
  const holder = data.holder ? h("p", { class: "holderline" }, "Account holder: ", h("a", { class: "pcell plain", href: "#/person/" + data.holder.user_id },
    avatar(data.holder.display_name || data.holder.username, data.holder.user_id, false, data.holder.avatar_relpath),
    h("span", { style: "font-weight:600" }, data.holder.display_name || data.holder.username || "—"), data.holder.username ? h("span", { class: "faint" }, "@" + data.holder.username) : null),
    h("span", { class: "faint" }, ` · ${fmtN(g.friends || 0)} friend${g.friends === 1 ? "" : "s"} · ${fmtN(g.suggested || 0)} suggested by the app · ${fmtN(g.everyone || data.total)} accounts known to the phone`)) : null;
  const tbody = h("tbody");
  const info = h("span", { class: "faint", style: "font-size:12.5px", role: "status" });
  const more = h("div");
  const mkMore = () => more.replaceChildren(rowsAll.length ? autoMore({ total: data.matched, noun: "people", count: () => rowsAll.length,
    load: async () => { const next = await fetchPeople(rowsAll.length); rowsAll = rowsAll.concat(next.people); render(next.people); return next.people.length; } }) : "");
  const render = added => {                             // the people just fetched, or the list from its start
    const rows = rowsAll;
    info.textContent = `Showing ${fmtN(rows.length)} of ${fmtN(data.matched)}` + (PEOPLE.q ? ` that match “${PEOPLE.q}” (the filter searches all ${fmtN(data.total)} people in the case)` : "");
    if (!added) tbody.replaceChildren();
    tbody.append(...(added || rows).map(u => {
      const go = () => { location.hash = "#/person/" + u.user_id; };
      return h("tr", { class: "clickable", onclick: go },
        h("td", null, h("div", { class: "pcell" }, avatar(u.display_name || u.username, u.user_id, false, u.avatar_relpath),
          h("div", { style: "min-width:0" }, h("div", { class: "pn" }, u.display_name || "—", u.is_owner ? h("span", { class: "chip accent" }, "Owner") : null, u.best_friend ? h("span", { class: "chip warn", title: u.best_friend === 2 ? "In the best-friends list" : "In the extended best-friends list" }, "Best friend") : null),
            h("div", { class: "faint" }, u.username ? "@" + u.username : "no username stored")))),
        h("td", null, h("div", { class: "sigs" }, relChip(u.friend_status, u), (u.signals || []).filter(x => x.mutual || x.kind !== "Friend emoji").slice(0, 3).map(x => h("span", { class: "chip" + (x.mutual ? " accent" : ""), title: x.kind }, x.label)))),
        h("td", { class: "nowrap" }, u.birthday || ""),
        h("td", { class: "nowrap" }, u.added_ts ? fmtDate(u.added_ts) : ""), h("td", { class: "nowrap" }, u.added_me_ts ? fmtDate(u.added_me_ts) : ""),
        h("td", { class: "num" }, u.streak_len || ""), h("td", { class: "num" }, u.messages_sent ? fmtN(u.messages_sent) : ""));
    }));
    if (!rows.length) tbody.append(h("tr", null, h("td", { colspan: 7 }, h("div", { class: "empty-state", style: "border:0;max-width:none" }, h("h3", null, "No person matches"),
      tab[0] === "all" ? `All ${fmtN(data.total)} people in the case were searched by name, username and user ID.` : h("span", null, "Only this tab was searched. ", h("a", { href: "#/people/all" }, `Search all ${fmtN(data.total)} people`), ".")))));
  };
  let timer = null;
  const input = h("input", { class: "field", type: "search", placeholder: "Filter by name, username or ID", value: PEOPLE.q, "aria-label": "Filter people", style: "width:260px",
    oninput: e => { PEOPLE.q = e.target.value.trim(); clearTimeout(timer); timer = setTimeout(async () => { const q = PEOPLE.q; const d2 = await fetchPeople(0); if (q !== PEOPLE.q) return; data = d2; rowsAll = d2.people; render(); mkMore(); }, 220); } });
  const sort = h("select", { class: "field", "aria-label": "Sort", onchange: e => { PEOPLE.sort = e.target.value; route(); } },
    [["recent", "Most recently added"], ["name", "Name"], ["messages", "Most messages"], ["birthday", "Birthday (calendar order)"]].map(([v, l]) => h("option", { value: v, selected: PEOPLE.sort === v }, "Sort: " + l)));
  const has = h("select", { class: "field", "aria-label": "Only people with", onchange: e => { PEOPLE.has = e.target.value; route(); } },
    h("option", { value: "" }, "Anyone"), h("option", { value: "picture", selected: PEOPLE.has === "picture" }, `With a picture on the device (${fmtN(data.with_picture)})`),
    h("option", { value: "birthday", selected: PEOPLE.has === "birthday" }, `With a birthday (${fmtN(data.with_birthday)})`),
    h("option", { value: "mutual", selected: PEOPLE.has === "mutual" }, `With a mutual-connection marker (${fmtN(data.with_mutual)})`),
    h("option", { value: "messages", selected: PEOPLE.has === "messages" }, "Who sent at least one message"),
    h("option", { value: "plus", selected: PEOPLE.has === "plus" }, "Snapchat+ subscribers"),
    h("option", { value: "fof", selected: PEOPLE.has === "fof" }, "Friend of a friend (their story was shown)"));
  render(); mkMore();
  return page(head("People", "Every Snapchat user the device knew about, with the relationship the app recorded. Open a person for their profile picture, birthday, every stored field and where each value comes from."),
    holder, tabs, REL_NOTES[tab[0]] ? h("p", { class: "note", style: "margin:12px 0 0" }, REL_NOTES[tab[0]]) : null,
    PEOPLE.has === "mutual" ? h("p", { class: "note", style: "margin:12px 0 0" }, "These people carry a marker the app stored itself: “N+ mutual friends” as the reason they were suggested or how they added the owner, or a shared-best-friend emoji. The phone does not store which friends are mutual, only these markers.") : null,
    PEOPLE.has === "fof" ? h("p", { class: "note", style: "margin:12px 0 0" }, "The app marked a story from each of these people as “friend of a friend”: it showed the story to the owner because they share a friend, not because they are friends. The phone does not record which friend they share.") : null,
    h("div", { class: "facets", style: "margin-top:12px" }, input, has, sort, clearFilters(!!(PEOPLE.q || PEOPLE.has), () => { PEOPLE.q = ""; PEOPLE.has = ""; route(); }), info),
    h("div", { class: "tablewrap", style: "max-height:none" }, h("table", { class: "t people" }, h("thead", null, h("tr", null, h("th", null, "Person"), h("th", null, "Relationship"), h("th", null, "Birthday"), h("th", null, "Owner added them"), h("th", null, "They added owner"), h("th", { class: "num" }, "Streak"), h("th", { class: "num" }, "Messages"))), tbody)), more, more);
}

// ------------------------------------------------------------------ person profile
function factValue(f) {
  const isUrl = /^https?:\/\//.test(f.display || "");
  return h("div", null, h("div", { class: isUrl || f.field === "userId" || /Id$/.test(f.field) ? "mono" : null, style: "overflow-wrap:anywhere" }, f.display),
    f.raw && f.raw !== f.display ? h("div", { class: "mono faint", style: "font-size:11.5px" }, "stored as " + f.raw) : null,
    isUrl ? h("div", { class: "faint", style: "font-size:11.5px" }, "Address recorded only. The tool never contacts the network.") : null,
    f.note ? h("div", { class: "faint", style: "font-size:12px" }, f.note) : null);
}
function pictureSheet(pc, name) {
  sheet(pc.kind, h("div", { class: "viewer" }, h("img", { src: fileUrl(pc.relpath), alt: `${pc.kind} of ${name}` })),
    h("dl", { class: "kv" }, h("dt", null, "Kind"), h("dd", null, pc.kind),
      h("dt", null, "File"), h("dd", { class: "mono" }, pc.relpath),
      h("dt", null, "Type / size"), h("dd", null, (pc.file_type || "") + " · " + fmtBytes(pc.size)),
      h("dt", null, "SHA-256"), h("dd", { class: "mono" }, pc.sha256 || "—"),
      pc.created_ts ? [h("dt", null, "Cached at"), h("dd", null, fmtTs(pc.created_ts))] : null,
      pc.expires_ts ? [h("dt", null, "Cache expiry"), h("dd", null, fmtTs(pc.expires_ts))] : null,
      h("dt", null, "Why it is this person"), h("dd", null, pc.link_basis),
      pc.external_key ? [h("dt", null, "Cache key"), h("dd", { class: "mono", style: "font-size:11px" }, pc.external_key)] : null),
    h("div", { style: "display:flex;gap:8px;flex-wrap:wrap" }, provBtn(pc.source, "Cache index record"), provBtn(pc.relpath, "File record"), h("a", { class: "btn", href: fileUrl(pc.relpath) + "&dl=1" }, icon("download"), "Export copy")));
}
function mapShareLine(m, isOwner) {
  if (isOwner) return null;
  const bits = [];
  if (m && m.in_current) bits.push(`Can see the owner's location on Snap Map (listed since ${m.added_after ? "between " + fmtTs(Date.parse(m.added_after), false) + " and " : ""}${fmtTs(Date.parse(m.first_listed), false)})`);
  else if (m && m.first_listed) bits.push(`Could see the owner's location until at least ${fmtTs(Date.parse(m.last_listed), false)}; not in the latest setting`);
  else bits.push("Not on the list of friends who can see the owner's location");
  if (m && m.map_rank) bits.push(`map best friend no. ${m.map_rank}`);
  if (m && m.muted) bits.push("the owner muted their location");
  return h("div", { class: "faint", style: "font-size:12.5px;margin-top:6px", title: "From the owner's Snap Map settings history (databases/feature ShareLocationPreferences, MapBestFriend). Whether this friend shares their location with the owner is not stored on the phone." },
    icon("map"), " ", bits.join(" · "));
}
async function vPerson(args) {
  const uid = args[0];
  const d = await api("/api/person", { id: uid });
  const u = d.user, w = d.who;
  const name = u.display_name || u.username || w.name || uid;
  const fact = f => d.facts.find(x => x.field === f && x.grp.startsWith("Profile"));
  const flag = f => { const x = fact(f); return x && x.display === "Yes"; };
  const chips = [relChip(u.friend_status, u)];
  if (u.is_owner) chips.unshift(h("span", { class: "chip accent" }, "Account owner"));
  if (u.best_friend) chips.push(h("span", { class: "chip warn" }, u.best_friend === 2 ? "Best friend" : "Extended best friend"));
  for (const [f, l] of [["isOfficial", "Official"], ["isPopular", "Popular"], ["isPlusSubscriber", "Snapchat+"], ["showVerifiedBadge", "Verified"], ["isAiChatbot", "AI chatbot"]]) if (flag(f)) chips.push(h("span", { class: "chip" }, l));
  const onDisk = d.pictures.filter(p => p.on_disk);
  const sent = d.span || {};
  const tile = (label, value, sub, src) => h("div", null, h("dt", null, label), h("dd", null, value, sub ? h("small", null, sub) : null), src ? h("div", { class: "src" }, provBtn(src)) : null);
  const fsrc = f => fact(f)?.source;
  const score = fact("score"), fscore = d.facts.find(x => x.grp.startsWith("Friendship score") && x.field === "score");
  const fupd = d.facts.find(x => x.grp.startsWith("Friendship score") && x.field === "lastUpdateTimestamp");
  const streakN = Math.max(u.streak_len || 0, d.conv_streak ? d.conv_streak.count : 0);
  const tiles = h("dl", { class: "ledger facts" },
    tile("Birthday", u.birthday ? fact("birthday")?.display || u.birthday : "Not stored", u.birthday ? "year is not stored" : null, fsrc("birthday")),
    tile("Owner added them", u.added_ts ? fmtDate(u.added_ts) : "—", u.added_ts ? fmtTime(u.added_ts) : null, fsrc("addedTimestamp")),
    tile("They added the owner", u.added_me_ts ? fmtDate(u.added_me_ts) : "—", u.added_me_ts ? fmtTime(u.added_me_ts) : null, fsrc("reverseAddedTimestamp")),
    tile("Streak", streakN ? streakN + " days" : "None", d.conv_streak ? "from the conversation record" : (u.streak_exp ? "expires " + fmtDate(u.streak_exp) : null), d.conv_streak ? d.conv_streak.source : fsrc("streakLength")),
    h("div", null, h("a", { href: "#/list/all/" + uid, title: "List every message this person sent" }, h("dt", null, "Messages from them"), h("dd", null, fmtN(sent.n || 0), sent.recovered ? h("small", { class: "tapeval" }, fmtN(sent.recovered) + " recovered") : null))),
    tile("First / latest message", sent.first_ts ? fmtDate(sent.first_ts) : "—", sent.last_ts ? "to " + fmtDate(sent.last_ts) : null),
    d.owner_score ? tile("Snap score", fmtN(d.owner_score.total), "core.db UserScore", d.owner_score.source)
      : (score || fscore ? tile("Snap score", fmtN(+(score || fscore).raw), fupd ? "as synced " + fmtDate(+fupd.raw) : "as last synced", (score || fscore).source) : null),
    zodiac(u.birthday_month, u.birthday_day) ? tile("Star sign", zodiac(u.birthday_month, u.birthday_day), "derived from the birthday, usual date ranges") : null,
    d.reactions && (d.reactions.given || d.reactions.received) ? tile("Reactions", fmtN(d.reactions.given) + " given", fmtN(d.reactions.received) + " of their messages reacted to") : null,
    tile("Pictures on device", fmtN(onDisk.length), d.pictures.length > onDisk.length ? `${d.pictures.length - onDisk.length} more referenced, file gone` : null));
  const hero = h("div", { class: "hero" },
    onDisk.length ? h("button", { class: "heropic", title: "Open this picture", "aria-label": "Open profile picture", onclick: () => pictureSheet(onDisk.find(p => p.relpath === u.avatar_relpath) || onDisk[0], name) }, avatar(name, uid, "xl", u.avatar_relpath || onDisk[0].relpath))
      : h("div", { class: "heropic none", title: "No picture of this person is stored on the device" }, avatar(name, uid, "xl")),
    h("div", { style: "min-width:0" }, h("h1", null, name),
      h("div", { class: "sub" }, u.username ? "@" + u.username : "no username stored", (() => { const o = d.facts.find(x => x.field === "originalUsername"); return o && o.raw !== u.username ? h("span", { class: "faint" }, "  ·  originally @" + o.raw) : null; })()),
      h("div", { class: "chips" }, chips), accountNote(d.account), mapShareLine(d.map_sharing, u.is_owner),
      h("div", { class: "idline" }, h("span", { class: "mono" }, uid), copyBtn(uid, "Copy user ID"), provBtn(u.source, "Friend record")),
      h("div", { class: "heroacts" }, d.direct && d.direct.length ? h("a", { class: "btn primary", href: "#/chats/" + d.direct[0] }, icon("chat"), "Open direct chat") : null,
        d.calls && d.calls.length ? h("a", { class: "btn", href: "#", onclick: e => { e.preventDefault(); document.getElementById("p-calls")?.scrollIntoView({ behavior: "smooth" }); } }, icon("phone"), `${d.calls.length} call${d.calls.length === 1 ? "" : "s"}`) : null,
        h("button", { class: "btn", onclick: () => exportCsv(["group", "field", "label", "display", "raw", "basis", "note", "source"], d.facts.map(f => ({ group: f.grp, field: f.field, label: f.label, display: f.display, raw: f.raw, basis: f.basis, note: f.note, source: f.source })), "person_" + uid) }, icon("download"), "Export fields"),
        h("a", { class: "btn", href: "/person_report?id=" + encodeURIComponent(uid), download: "person_" + uid.slice(0, 8) + "_report.html", title: "A self-contained report on this person: identity, pictures, calls, conversations, every stored field and their direct chat" }, icon("file"), "Person report"),
        h("a", { class: "btn", href: "#/calendar", onclick: () => { CAL.person = uid; CAL.conv = ""; CAL.ym = null; CAL.day = null; }, title: "Messages sent by and calls with this person, day by day" }, icon("calendar"), "Calendar")),
      onDisk.length ? null : h("div", { class: "faint", style: "font-size:12.5px;margin-top:6px" }, d.pictures.length ? "A picture was cached for this person but its file is no longer on the device." : "No picture of this person is stored on the device; the initials are a placeholder.")));
  const sections = [];
  const sec = (id, title, count, ...kids) => { sections.push([id, title, count]); return h("section", { id: "p-" + id, class: "psec" }, h("h2", null, title, count !== null && count !== undefined ? h("span", { class: "cnt" }, fmtN(count)) : null), ...kids); };
  const parts = [];
  // exchange + activity
  const ex = d.exchange || {};
  if (!u.is_owner && (ex.from_them || ex.from_owner)) {
    const actBox = h("div", null, h("div", { class: "skel" }), h("div", { class: "skel", style: "width:70%" }));
    parts.push(sec("activity", "Activity with the owner", (ex.from_them || 0) + (ex.from_owner || 0),
      h("div", { class: "exch" },
        h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, "Messages in their direct chat")), h("div", { class: "pb" }, bars([
          { label: "From " + (name.split(" ")[0] || "them"), n: ex.from_them || 0, part: ex.snaps_from_them || 0 },
          { label: "From the owner", n: ex.from_owner || 0, part: ex.snaps_from_owner || 0 }], { partLabel: "snaps" }),
          (() => { const o = d.opens || {}; if (!o.recv_snaps && !o.sent_snaps) return null; const first = name.split(" ")[0] || "They";
            return h("dl", { class: "kv", style: "margin-top:12px" },
              o.recv_snaps ? [h("dt", null, "Owner opened their snaps"), h("dd", null, `${fmtN(o.recv_snaps_open)} of ${fmtN(o.recv_snaps)}`, o.recv_snaps_median_s != null ? h("span", { class: "faint" }, ` · usually ${durShort(o.recv_snaps_median_s)} after they arrived`) : null,
                o.last_owner_open ? h("div", { class: "faint", style: "font-size:12px" }, "last opened " + fmtTs(o.last_owner_open, false)) : null)] : null,
              o.recv_snaps_pending_live ? [h("dt", null, "Not opened"), h("dd", null, h("a", { href: "#/chats/" + (d.direct || [])[0], onclick: () => { CHAT.unopened = true; } }, `${fmtN(o.recv_snaps_pending_live)} of their snaps`), o.oldest_pending ? ` · the oldest from ${fmtDate(o.oldest_pending)}` : "")] : null,
              o.sent_snaps ? [h("dt", null, `${first} opened the owner's`), h("dd", null, `${fmtN(o.sent_snaps_open)} of ${fmtN(o.sent_snaps)}`, o.sent_snaps_median_s != null ? h("span", { class: "faint" }, ` · usually ${durShort(o.sent_snaps_median_s)} after`) : null,
                o.last_their_open ? h("div", { class: "faint", style: "font-size:12px" }, "last opened " + fmtTs(o.last_their_open, false)) : null)] : null,
              h("dt", null, "How this is known"), h("dd", { class: "faint", style: "font-size:12px" }, "Each message stores when it was first read and who has seen it. ", h("a", { href: "#/evidence" }, "How often the two agree in this case"), " ", basis("DATA"))); })(),
          h("dl", { class: "kv", style: "margin-top:12px" }, h("dt", null, "Saved in chat"), h("dd", null, fmtN(ex.saved || 0)), h("dt", null, "Media still on device"), h("dd", null, fmtN(ex.media_on_device || 0)),
            h("dt", null, "First / latest"), h("dd", null, sent.first_ts ? fmtDate(sent.first_ts) + " to " + fmtDate(sent.last_ts) : "—")))),
        h("div", { class: "panel" }, h("div", { class: "ph" }, h("h3", null, "When they exchange messages")), h("div", { class: "pb" }, actBox)))));
    api("/api/analytics", { uid, tz: tzRules() }).then(a => actBox.replaceChildren(hourGrid(a.grid), h("div", { style: "margin-top:14px" }, heatmap(a.days.map(x => ({ d: x.d, n: x.n, rec: x.rec })))),
      a.peak ? h("p", { class: "faint", style: "font-size:12px;margin:6px 0 0" }, `Busiest day together: ${a.peak.d} (${fmtN(a.peak.n)} messages). ${fmtN(a.totals.active_days)} days with messages.`) : null)).catch(e => actBox.replaceChildren(h("div", { class: "err" }, e.message)));
  }
  // calls
  if (d.calls && d.calls.length) parts.push(sec("calls", "Calls", d.calls.length, h("div", { class: "tablewrap", style: "max-height:360px" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, h("th", null, "Started"), h("th", null, "Direction"), h("th", null, "Type"), h("th", null, "Outcome"), h("th", { class: "num" }, "Duration"), h("th", null, "State"), h("th", null, "Source"))),
    bodyOf(d.calls, c => h("tr", null, h("td", { class: "nowrap" }, fmtTs(c.start_ts)), h("td", null, c.direction || "?"), h("td", null, c.media || "?"),
      h("td", null, h("span", { class: "chip " + (c.result === "answered" ? "ok" : "warn") }, c.result === "missed" ? (c.direction === "outgoing" ? "Not answered" : "Missed") : "Answered")),
      h("td", { class: "num" }, durText(c.duration_s)), h("td", null, c.status !== "live" ? h("span", { class: "stamp" }, "RECOVERED") : "live"), h("td", null, provBtn(c.source))))))));
  // connections
  const shared = d.conversations.filter(c => c.size > 2 || c.kind === "Group");
  const mutualStatus = /mutual/i.test(u.friend_status || "");
  parts.push(sec("connections", "Connections", null,
    h("dl", { class: "kv" },
      h("dt", null, "With the owner"), h("dd", null, relChip(u.friend_status, u), " ", u.service ? u.service_note : mutualStatus ? "Both sides added each other." : u.is_owner ? "" : "Not a two-way friendship as stored on this device.", " ", provBtn(fsrc("friendLinkType") || u.source)),
      h("dt", null, "Markers stored by the app"), h("dd", null, d.signals.length ? h("div", { style: "display:grid;gap:6px" }, d.signals.map(x => h("div", { style: "display:flex;gap:8px;align-items:center;flex-wrap:wrap" },
        h("span", { class: "chip" + (x.mutual ? " accent" : "") }, x.label), h("span", { class: "faint", style: "font-size:12px" }, x.kind + (x.label !== x.raw ? " · stored as " + x.raw : "")), provBtn(x.source)))) : h("span", { class: "faint" }, "None stored.")),
      h("dt", null, "Shared group chats"), h("dd", null, shared.length ? shared.map(c => h("div", null, h("a", { href: "#/chats/" + c.conv_id }, c.display), h("span", { class: "faint" }, ` · ${fmtN(c.message_count)} messages`))) : h("span", { class: "faint" }, "None on this device.")),
      d.story_excluded ? [h("dt", null, "Owner's My Story"), h("dd", null, h("span", { class: "chip danger" }, "Excluded"), " The owner's story settings list this person among those who must not see My Story. ", basis("SCHEMA"), " ", provBtn(d.story_excluded))] : null,
      h("dt", null, "Private stories they created"), h("dd", null, d.group_stories.length ? d.group_stories.map(st => h("div", { style: "display:flex;gap:8px;align-items:center;flex-wrap:wrap" }, st.mob_display_name || st.display_name || "(unnamed)", st.mob_created ? h("span", { class: "faint" }, "created " + isoShow(st.mob_created)) : null, provBtn(st._source))) : h("span", { class: "faint" }, "None on this device."))),
    h("p", { class: "note", style: "margin-top:12px" }, "Snapchat does not keep a list of mutual friends on the phone. What it keeps is the relationship type and the markers above; a list of mutual friends can only come from Snap's servers.")));
  // pictures
  parts.push(sec("pictures", "Pictures", d.pictures.length, d.pictures.length ? [
    onDisk.length ? h("div", { class: "grid gallery" }, onDisk.map(pc => h("div", { class: "tile", role: "button", tabindex: 0, onclick: () => pictureSheet(pc, name), onkeydown: e => { if (e.key === "Enter") pictureSheet(pc, name); } },
      h("div", { class: "im" }, h("img", { src: thumbUrl(pc.relpath), loading: "lazy", alt: pc.kind })), h("div", { class: "cap" }, h("div", { style: "font-weight:600" }, pc.kind), h("div", { class: "faint" }, pc.created_ts ? "cached " + fmtDate(pc.created_ts) : fmtBytes(pc.size)))))) : null,
    d.pictures.length > onDisk.length ? h("details", { class: "more" }, h("summary", null, `${d.pictures.length - onDisk.length} picture(s) the cache index refers to whose file is no longer on the device`),
      h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Kind"), h("th", null, "Cached at"), h("th", null, "Removed at"), h("th", null, "Source"))),
        h("tbody", null, d.pictures.filter(p => !p.on_disk).map(pc => h("tr", null, h("td", null, pc.kind), h("td", { class: "nowrap" }, fmtTs(pc.created_ts)), h("td", { class: "nowrap" }, fmtTs(pc.deleted_ts)), h("td", null, provBtn(pc.source)))))))) : null,
  ] : h("p", { class: "faint" }, "The cache index holds no Bitmoji or profile picture for this user.")));
  // key dates
  parts.push(sec("dates", "Dated facts", d.timeline.length, d.timeline.length ? h("div", { class: "tl compact" }, d.timeline.map(t => h("div", { class: "it", onclick: () => { if (t.msg) { CHAT.msg = t.msg; location.hash = "#/chats/" + t.conv_id; } } },
    h("div", { class: "ts" }, fmtTs(t.ts)), h("div", null, h("div", { class: "ti" }, t.label)), h("div", null, provBtn(t.source))))) : h("p", { class: "faint" }, "No dated value is stored for this user.")));
  // conversations
  parts.push(sec("conversations", "Conversations", d.conversations.length, d.conversations.length ? h("div", { class: "tablewrap" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, h("th", null, "Conversation"), h("th", null, "Type"), h("th", { class: "num" }, "Messages"), h("th", { class: "num" }, "Recovered"), h("th", null, "First"), h("th", null, "Latest"), h("th", null, "Source"))),
    h("tbody", null, d.conversations.map(c => h("tr", { class: "clickable", onclick: () => location.hash = "#/chats/" + c.conv_id },
      h("td", null, c.display), h("td", null, c.size > 2 ? `Group of ${c.size}` : "Direct"), h("td", { class: "num" }, fmtN(c.message_count)),
      h("td", { class: "num" }, c.recovered_count ? h("span", { class: "chip tape" }, fmtN(c.recovered_count)) : "0"),
      h("td", { class: "nowrap" }, fmtDate(c.first_msg_ts)), h("td", { class: "nowrap" }, fmtDate(c.last_msg_ts)), h("td", null, provBtn(c.source))))))) : h("p", { class: "faint" }, "No conversation with this user is stored on the device.")));
  if (d.stats.length) parts.push(sec("sent", "What they sent", null, h("div", { class: "facets" },
    h("a", { class: "btn", href: "#/list/all/" + uid }, "Everything they sent"), h("a", { class: "btn", href: "#/list/texts/" + uid }, "Their texts"),
    sent.recovered ? h("a", { class: "btn", href: "#/list/recovered/" + uid }, h("span", { class: "stamp" }, "RECOVERED"), `${fmtN(sent.recovered)} from them`) : null,
    h("a", { class: "btn", href: "#/list/saved/" + uid }, "Saved in chat")),
    h("div", { class: "facets" }, d.stats.sort((a, b) => b.n - a.n).map(s => h("span", { class: "chip" + (s.recovery_status !== "live" ? " tape" : "") }, `${kindLabel(s.kind)} · ${fmtN(s.n)}` + (s.recovery_status !== "live" ? " recovered" : ""))))));
  if (d.media.length) parts.push(sec("media", "Media from them still on the device", d.media.length, h("div", { class: "grid gallery" }, d.media.map(it => h("div", { class: "tile", role: "button", tabindex: 0, onclick: () => { CHAT.msg = it.message_id; location.hash = "#/chats/" + it.conv_id; } },
    h("div", { class: "im" }, it.type === "mp4" ? videoPoster(fileUrl(it.relpath)) : h("img", { src: thumbUrl(it.relpath), loading: "lazy", alt: "" }), it.recovery_status !== "live" ? h("span", { class: "imbadge rec" }, "recovered") : null),
    h("div", { class: "cap" }, h("div", { class: "faint" }, fmtTs(it.msg_ts, false))))))));
  if (d.places.length) {
    const self = u.is_owner;
    const savePath = async () => {
      try {
        const r = await api("/api/locations_export", { fmt: "kml", who: self ? "owner" : uid });
        const a = h("a", { href: URL.createObjectURL(new Blob([r.text], { type: r.mime })), download: r.filename });
        document.body.append(a); a.click(); a.remove(); toast("Saved " + r.filename);
      } catch (e) { toast("Not saved: " + e.message); }
    };
    const named = new Set(d.places.map(p => p.place_name).filter(Boolean));
    parts.push(sec("places", "Where they were", d.places.length,
      h("p", { class: "note" }, self ? "Where the owner's phone was when it captured a saved snap, or when the app recorded the device's position."
        : "Where this user's phone was when they took the snaps they sent: the capture position stored in each snap. It is not a live location.",
        named.size ? ` ${fmtN(named.size)} place${named.size === 1 ? "" : "s"}, newest first.` : ""),
      h("div", { style: "display:flex;gap:8px;margin:0 0 8px" }, h("button", { class: "btn sm", onclick: savePath }, icon("download"), "Path (KML)"),
        h("a", { class: "btn sm", href: "#/map" }, icon("map"), "All places")),
      h("div", { class: "tablewrap", style: "max-height:380px" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Time"), h("th", null, "Place"), h("th", null, "Latitude, longitude"), h("th", null, "Kind"), h("th", null, "Source"))),
        bodyOf(d.places, p => h("tr", null, h("td", { class: "nowrap" }, fmtTs(p.ts)),
          h("td", null, p.place_name || h("span", { class: "faint" }, "unnamed"), p.place_basis ? [" ", basis(p.place_basis)] : null),
          h("td", { class: "mono" }, p.lat != null && p.lon != null ? (+p.lat).toFixed(6) + ", " + (+p.lon).toFixed(6) : "—",
            p.area ? h("div", { class: "faint", style: "font-family:var(--sans);font-size:11.5px" }, "≈ " + p.area) : null),
          h("td", null, p.kind, p.sent_to > 1 ? h("div", { class: "faint", style: "font-size:11.5px" }, `sent to ${fmtN(p.sent_to)} chats`) : null), h("td", null, provBtn(p.source))))))));
  }
  if (d.notifications.length) parts.push(sec("notifications", "Notifications about them", d.notifications.length, h("div", { class: "tablewrap", style: "max-height:320px" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, h("th", null, "Received"), h("th", null, "Type"), h("th", null, "Title"), h("th", null, "Message still stored"), h("th", null, "Source"))),
    bodyOf(d.notifications, n => h("tr", null, h("td", { class: "nowrap" }, fmtTs(+n.received_ts)), h("td", null, n.type || ""), h("td", { class: "wrap" }, n.title || ""),
      h("td", null, n.message_present_in_arroyo === null || n.message_present_in_arroyo === undefined ? "" : (+n.message_present_in_arroyo ? "yes" : h("span", { class: "chip tape" }, "no longer stored"))), h("td", null, provBtn(n._source))))))));
  if (d.stories && d.stories.length) parts.push(sec("stories", "Their stories on this device", d.stories.length, h("div", { class: "tablewrap" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, h("th", null, "Story"), h("th", null, "Kind"), h("th", { class: "num" }, "Snaps cached"), h("th", null, "First post"), h("th", null, "Latest post"), h("th", null, "Source"))),
    bodyOf(d.stories, st => h("tr", null, h("td", null, st.display_name || "(unnamed)"), h("td", null, String(st.kind_name || "").toLowerCase()), h("td", { class: "num" }, st.cached_story_snaps || ""),
      h("td", { class: "nowrap" }, isoShow(st.first_post_time_from_seq)), h("td", { class: "nowrap" }, isoShow(st.latest_post_time_from_seq)), h("td", null, provBtn(st._source))))))));
  if (d.entered && d.entered.length) parts.push(sec("entered", "How this person entered the case", d.entered.length,
    h("p", { class: "faint", style: "margin-top:0" }, "Every independent place in the evidence that names this user. More than one source means the identity does not rest on a single table."),
    h("div", { class: "tl compact" }, d.entered.map(e => h("div", { class: "it" }, h("div", { class: "ts" }, (e.source || "").split(":")[0].split("/").pop() || ""), h("div", null, h("div", { class: "ti" }, e.where)), h("div", null, provBtn(e.source)))))));
  // public profile and profile badges
  const pub = ["snapProId", "publicProfileTier", "publicProfilePictureUrl", "isOfficial", "isPopular", "showVerifiedBadge", "businessCategory"].map(fact).filter(Boolean);
  const pubPics = d.pictures.filter(p => p.kind === "Public profile picture");
  if (pub.length) parts.push(sec("public", "Public profile", null,
    h("p", { class: "faint", style: "margin-top:0" }, "A public profile is separate from the Bitmoji: it has its own picture and ID. Follower counts and posts are served by Snapchat on demand and are not stored on the phone."),
    h("div", { style: "display:flex;gap:16px;align-items:flex-start;flex-wrap:wrap" },
      pubPics.filter(p => p.on_disk).slice(0, 1).map(pc => h("button", { class: "heropic", title: "Open the public profile picture", onclick: () => pictureSheet(pc, name) }, avatar(name, uid + "p", true, pc.relpath))),
      h("dl", { class: "kv", style: "flex:1;min-width:280px" }, pub.map(f => [h("dt", null, f.label), h("dd", null, h("span", { class: /Url|Id$/.test(f.field) ? "mono" : null, style: "overflow-wrap:anywhere" }, f.display), " ", provBtn(f.source))]),
        h("dt", null, "Picture on device"), h("dd", null, pubPics.some(p => p.on_disk) ? "Yes, shown here" : (pubPics.length ? "It was cached, but the file is gone" : "Not cached"))))));
  if (d.charms && d.charms.length) parts.push(sec("charms", "Profile badges the app generated", d.charms.length,
    h("p", { class: "faint", style: "margin-top:0" }, "Snapchat calls these charms: the chips shown on a friend's profile (star sign, compatibility, streak, best friends, shared score). Text is as the app stored it; {{#}} stands for the friend's name."),
    h("div", { class: "tablewrap", style: "max-height:380px" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Badge"), h("th", null, "Text"), h("th", null, "Hidden by owner"), h("th", null, "Source"))),
      h("tbody", null, d.charms.map(c => h("tr", null, h("td", { style: "font-weight:600;white-space:nowrap" }, c.display_name || ""), h("td", { class: "wrap" }, c.description || ""), h("td", null, +c.hidden ? "yes" : ""), h("td", null, provBtn(c._source)))))))));
  // elsewhere
  const xbox = h("div", null, h("div", { class: "skel" }), h("div", { class: "skel", style: "width:60%" }));
  parts.push(sec("elsewhere", "Elsewhere in the case", null, h("p", { class: "faint", style: "margin-top:0" }, "Every other table that mentions this user's ID anywhere in a row."), xbox));
  api("/api/person_xrefs", { id: uid }).then(x => {
    xbox.replaceChildren(x.items.length ? h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Table"), h("th", null, "Category"), h("th", { class: "num" }, "Rows mentioning them"))),
      h("tbody", null, x.items.map(a => h("tr", { class: "clickable", onclick: () => { ART_Q = uid; location.hash = "#/artifacts/" + a.name; } }, h("td", null, a.title), h("td", null, a.category), h("td", { class: "num" }, fmtN(a.n))))))) : h("p", { class: "faint" }, "No other table mentions this user."),
      x.recovered_rows ? h("p", { style: "margin:10px 0 0" }, h("span", { class: "chip tape" }, fmtN(x.recovered_rows)), " recovered (deleted or superseded) database rows also mention this ID. ", h("a", { href: "#/recovered" }, "Open recovered records")) : null);
  }).catch(e => xbox.replaceChildren(h("div", { class: "err" }, e.message)));
  // all stored fields
  const groups = [];
  for (const f of d.facts) { let g = groups.find(x => x[0] === f.grp); if (!g) groups.push(g = [f.grp, []]); g[1].push(f); }
  let fq = "";
  const ftb = h("tbody");
  const drawFacts = () => {
    const rows = [];
    for (const [g, list] of groups) {
      const keep = list.filter(f => !fq || [f.label, f.field, f.display, f.raw].some(x => (x || "").toLowerCase().includes(fq)));
      if (!keep.length) continue;
      rows.push(h("tr", { class: "grp" }, h("th", { colspan: 4, scope: "colgroup" }, g, h("span", { class: "cnt" }, fmtN(keep.length)))));
      for (const f of keep) rows.push(h("tr", null, h("td", { style: "width:27%" }, h("div", { style: "font-weight:600" }, f.label), f.label !== f.field ? h("div", { class: "mono faint", style: "font-size:11.5px" }, f.field) : null),
        h("td", { class: "wrap" }, factValue(f)), h("td", null, basis(f.basis)), h("td", null, provBtn(f.source))));
    }
    fillRows(ftb, rows);
  };
  drawFacts();
  parts.push(sec("fields", "Every stored field", d.facts.length,
    h("div", { class: "facets" }, h("input", { class: "field", type: "search", placeholder: "Filter fields", "aria-label": "Filter stored fields", style: "width:260px", oninput: e => { fq = e.target.value.toLowerCase(); drawFacts(); } }),
      h("span", { class: "faint", style: "font-size:12.5px" }, "Empty and zero values are left out. Each row traces to one column of one database row."),
      h("button", { class: "btn", style: "margin-left:auto", onclick: () => exportCsv(["group", "field", "label", "display", "raw", "basis", "note", "source"], d.facts.map(f => ({ group: f.grp, field: f.field, label: f.label, display: f.display, raw: f.raw, basis: f.basis, note: f.note, source: f.source })), "person_" + uid) }, icon("download"), "CSV")),
    d.facts.length ? h("div", { class: "tablewrap" }, h("table", { class: "t facts" }, h("thead", null, h("tr", null, h("th", null, "Field"), h("th", null, "Value"), h("th", null, "Basis"), h("th", null, "Source"))), ftb))
      : h("div", { class: "empty-state" }, h("h3", null, "No friend record"), "This ID appears in messages or conversations, but the friends database holds no row for it. That is typical of group members who are not the owner's friends.")));
  const subnav = h("nav", { class: "subnav", "aria-label": "Profile sections" }, sections.map(([id, t, c]) => h("a", { href: "#", onclick: e => { e.preventDefault(); document.getElementById("p-" + id)?.scrollIntoView({ behavior: "smooth", block: "start" }); } }, t, c ? h("span", { class: "n" }, fmtN(c)) : null)));
  const tagBox = h("details", { class: "more tagbox", open: !!d.tag }, h("summary", null, icon("bookmark"), d.tag ? "Tagged: " + d.tag.label : "Tag this person"), tagEditor("person", uid, d.tag));
  return h("div", { class: "page person" },
    h("div", { class: "crumbs" }, h("a", { href: "#/people" }, "People"), h("span", { "aria-hidden": "true" }, "/"), h("span", null, name)),
    hero, tiles, tagBox, subnav, ...parts);
}
let ART_Q = "";

// ------------------------------------------------------------------ command palette
let PAL = null;
function initPalette() {
  VIEWS.people = vPeople; VIEWS.person = vPerson; VIEWS.groups = vGroups;
  const q = $("#q"), wrap = q.closest(".search");
  const list = h("div", { class: "palette", role: "listbox", id: "palette", hidden: true });
  wrap.append(list);
  q.setAttribute("role", "combobox"); q.setAttribute("aria-controls", "palette"); q.setAttribute("aria-expanded", "false"); q.setAttribute("aria-autocomplete", "list");
  let items = [], sel = 0;
  const PAGES = NAV.flatMap(([, it]) => it.map(([id, label, ic]) => ({ type: "Page", name: label, href: "#/" + id, ic })));
  const close = () => { list.hidden = true; q.setAttribute("aria-expanded", "false"); };
  const go = it => { close(); q.blur(); if (it.pq !== undefined) { PEOPLE.q = it.pq; PEOPLE.tab = "all"; LAST_HASH = null; } if (it.q) location.hash = "#/search/" + encodeURIComponent(it.q); else if (location.hash === it.href) route(); else location.hash = it.href; };
  const draw = () => {
    const v = q.value.trim().toLowerCase();
    if (!v) { close(); return; }
    const m = (s) => (s || "").toLowerCase().includes(v);
    const out = [];
    if (PAL) {
      out.push(...PAL.people.filter(p => m(p.name) || m(p.username) || m(p.id)).slice(0, 6).map(p => ({ type: "Person", name: p.name || p.username || p.id, sub: (p.username ? "@" + p.username + " · " : "") + (p.status || ""), href: "#/person/" + p.id, av: p })));
      out.push(...PAL.conversations.filter(c => m(c.name) || m(c.id)).slice(0, 5).map(c => ({ type: "Chat", name: c.name, sub: `${c.kind || "Conversation"} · ${fmtN(c.n)} messages`, href: "#/chats/" + c.id, ic: "chat" })));
      out.push(...PAL.artifacts.filter(a => m(a.title) || m(a.name)).slice(0, 4).map(a => ({ type: "Table", name: a.title, sub: `${a.category} · ${fmtN(a.rows)} rows`, href: "#/artifacts/" + a.name, ic: "stack" })));
    }
    out.unshift(...PAGES.filter(p => m(p.name)).slice(0, 3));
    out.push({ type: "People", name: `Find “${q.value.trim()}” among all people in the case`, href: "#/people/all", pq: q.value.trim(), ic: "people" });
    out.push({ type: "Search", name: `Search all messages and tables for “${q.value.trim()}”`, q: q.value.trim(), ic: "search" });
    items = out; sel = Math.min(sel, items.length - 1);
    list.replaceChildren(...items.map((it, i) => h("div", { class: "pi", role: "option", id: "pal-" + i, "aria-selected": String(i === sel), onmousedown: e => { e.preventDefault(); go(it); }, onmousemove: () => { if (sel !== i) { sel = i; mark(); } } },
      it.av ? avatar(it.av.name || it.av.username, it.av.id, false, it.av.avatar) : h("span", { class: "gl" }, icon(it.ic || "info")),
      h("div", { style: "min-width:0" }, h("div", { class: "pn" }, it.name), it.sub ? h("div", { class: "ps" }, it.sub) : null), h("span", { class: "pt" }, it.type))));
    list.hidden = false; q.setAttribute("aria-expanded", "true"); q.setAttribute("aria-activedescendant", "pal-" + sel);
  };
  const mark = () => { [...list.children].forEach((c, i) => c.setAttribute("aria-selected", String(i === sel))); q.setAttribute("aria-activedescendant", "pal-" + sel); list.children[sel]?.scrollIntoView({ block: "nearest" }); };
  q.addEventListener("input", () => { sel = 0; draw(); });
  q.addEventListener("focus", () => { if (!PAL) api("/api/index").then(d => { PAL = d; draw(); }).catch(() => {}); draw(); });
  q.addEventListener("blur", () => setTimeout(close, 120));
  q.addEventListener("keydown", e => {
    if (list.hidden) return;
    if (e.key === "ArrowDown") { e.preventDefault(); sel = (sel + 1) % items.length; mark(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); sel = (sel - 1 + items.length) % items.length; mark(); }
    else if (e.key === "Enter") { e.preventDefault(); e.stopImmediatePropagation(); if (items[sel]) go(items[sel]); }
    else if (e.key === "Escape") { e.stopPropagation(); close(); }
  }, true);
  document.addEventListener("keydown", e => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); q.focus(); q.select(); } });
}

function isoShow(v) { if (!v) return ""; const t = typeof v === "number" ? v : Date.parse(v); return Number.isFinite(t) ? fmtTs(t) : String(v); }
// ------------------------------------------------------------------ groups
async function vGroups() {
  const d = await api("/api/groups");
  const cards = d.groups.map(g => {
    const exp = h("button", { class: "btn", onclick: () => exportCsv(["name", "username", "user_id", "relationship", "listed_as_member", "created_group", "messages", "recovered_messages", "latest_message_utc"],
      g.members.map(m => ({ name: m.name, username: m.username, user_id: m.id, relationship: m.status, listed_as_member: m.listed ? "yes" : "no", created_group: m.creator ? "yes" : "", messages: m.messages, recovered_messages: m.recovered, latest_message_utc: isoTs(m.last_ts) })), "group_" + g.conv_id) }, icon("download"), "Members CSV");
    return h("article", { class: "groupcard" },
      h("header", null, h("h2", null, g.title), h("span", { class: "chip" }, `${g.members.length} member${g.members.length === 1 ? "" : "s"} seen`),
        g.recovered_count ? h("span", { class: "chip tape" }, fmtN(g.recovered_count) + " recovered messages") : null,
        g.trace_only ? h("span", { class: "stamp" }, "RECOVERED") : null,
        h("span", { style: "flex:1" }), g.trace_only ? null : h("a", { class: "btn primary", href: "#/chats/" + g.conv_id }, icon("chat"), "Open chat"), exp, provBtn(g.source, g.trace_only ? "Creation notice" : "Conversation record")),
      g.trace_only ? h("p", { class: "note", style: "margin:0 0 12px" }, "This group's conversation record is no longer on the device. It is known from a recovered “group chat created” notice, which lists who was in the group when it was made.") : null,
      h("dl", { class: "kv", style: "margin-bottom:14px" },
        h("dt", null, "Created"), h("dd", null, fmtTs(g.created_ts)),
        h("dt", null, "Created by"), h("dd", null, g.creator ? h("a", { href: "#/person/" + g.creator.id }, g.creator.name) : h("span", { class: "faint" }, "not stored")),
        h("dt", null, "Messages on device"), h("dd", null, g.trace_only ? `${fmtN(g.recovered_count)} recovered, none live` : `${fmtN(g.message_count)} live, ${fmtN(g.recovered_count)} recovered, ${fmtN(g.media_count)} with media`),
        g.created_notice && !g.trace_only ? [h("dt", null, "Members at creation"), h("dd", null, `${g.created_notice.members.length} listed in the creation notice `, provBtn(g.created_notice.source))] : null,
        h("dt", null, "Activity span"), h("dd", null, g.first_msg_ts ? fmtDate(g.first_msg_ts) + " to " + fmtDate(g.last_msg_ts) : "—"),
        g.retention && g.retention.durations_s ? [h("dt", null, "Retention"), h("dd", null, g.retention.durations_s.map(s => s >= 86400 ? (s / 86400) + " days" : s + " s").join(" / "))] : null,
        h("dt", null, "Conversation ID"), h("dd", { class: "mono" }, g.conv_id)),
      h("h3", null, "Members"),
      h("div", { class: "members" }, g.members.map(m => h("a", { class: "member", href: "#/person/" + m.id }, avatar(m.name, m.id, false, m.avatar),
        h("div", { style: "min-width:0" }, h("div", { class: "mn" }, m.name, m.owner ? h("span", { class: "chip accent" }, "Owner") : null, m.creator ? h("span", { class: "chip warn" }, "Creator") : null, !m.listed ? h("span", { class: "chip warn", title: "Sent messages here but is not in the stored member list" }, "not in member list") : null),
          h("div", { class: "ms" }, (m.username ? "@" + m.username + " · " : "") + `${fmtN(m.messages)} messages` + (m.recovered ? `, ${fmtN(m.recovered)} recovered` : "")))))));
  });
  const st = d.group_stories;
  return page(head("Groups", "Group chats with their members, and group stories. Members come from the conversation record; anyone who sent a message there without being in that list is flagged."),
    d.groups.length ? cards : h("div", { class: "empty-state" }, h("h3", null, "No group chat on this device"), "The messaging database holds no conversation of the group type. One-to-one chats are under Chats."),
    h("h2", null, "Group stories", h("span", { class: "cnt", style: "margin-left:8px;font-size:12px;font-weight:500;color:var(--ink-3)" }, fmtN(st.length))),
    h("p", { class: "faint", style: "margin-top:0" }, "Shared (custom) stories the device knew about, with the user who created each. Member lists for these stories are not stored on this device."),
    st.length ? h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("thead", null, h("tr", null, h("th", null, "Story"), h("th", null, "Created by"), h("th", null, "Created"), h("th", { class: "num" }, "Snaps cached"), h("th", null, "Owner can post"), h("th", null, "Source"))),
      h("tbody", null, st.map(x => h("tr", null, h("td", null, x.mob_display_name || x.display_name || "(unnamed)"),
        h("td", null, x.creator ? h("a", { href: "#/person/" + x.creator.id }, x.creator.name) : (x.mob_creator_display_name || "")),
        h("td", { class: "nowrap" }, isoShow(x.mob_created)), h("td", { class: "num" }, x.cached_story_snaps || ""), h("td", null, +x.is_postable ? "yes" : ""), h("td", null, provBtn(x._source))))))) : h("p", { class: "faint" }, "None stored."));
}

function zodiac(m, d) {
  if (!m || !d) return null;
  const Z = [[1, 20, "Capricorn"], [2, 19, "Aquarius"], [3, 21, "Pisces"], [4, 20, "Aries"], [5, 21, "Taurus"], [6, 21, "Gemini"], [7, 23, "Cancer"], [8, 23, "Leo"], [9, 23, "Virgo"], [10, 23, "Libra"], [11, 22, "Scorpio"], [12, 22, "Sagittarius"], [12, 32, "Capricorn"]];
  for (const [mm, last, name] of Z) if (m < mm || (m === mm && d < last)) return name;
  return "Capricorn";
}
