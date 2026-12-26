// ------------------------------------------------------------------ My Eyes Only: the private vault inside Memories
// The page never holds a hash, key or passcode.  Each one is asked for when the examiner chooses to show, copy or save it.
const VAULT = { timer: 0 };
const VAULT_STATE = {
  live: ["In use", "ok", "Passcode in use"],
  replaced: ["Replaced", "tape", "Earlier passcode"],
  deleted: ["Deleted", "tape", "Passcode of a deleted vault record"],
  preferences: ["Preferences file", "", "Record an older app version kept in a preferences file"],
};
const span = s => s >= 90 ? `about ${Math.round(s / 60)} min` : `about ${Math.max(1, Math.round(s))} s`;

function vaultSecret(rec, field, what) {
  const dots = h("span", { class: "dots", "aria-label": what + ", hidden" }, "••••••••••••");
  const val = h("span", { class: "val" }), at = h("span", { class: "faint foundat" });
  val.hidden = at.hidden = true;
  const ask = async purpose => post("/api/vault_reveal", { id: rec.id, field, purpose });
  const get = async purpose => (await ask(purpose)).value;
  const label = h("span", null, "Show");
  const show = h("button", { class: "btn sm", type: "button", "aria-expanded": "false", onclick: async () => {
    if (!val.hidden) { val.hidden = at.hidden = true; val.textContent = at.textContent = ""; dots.hidden = false; label.textContent = "Show"; show.setAttribute("aria-expanded", "false"); return; }
    try {
      const r = await ask(), f = r.found_at || {};
      val.textContent = r.value; val.hidden = false; dots.hidden = true; label.textContent = "Hide"; show.setAttribute("aria-expanded", "true");
      at.textContent = f.tried && f.of > 1 ? `try ${fmtN(f.tried)} of ${fmtN(f.of)}` + (f.basis ? ` · ${f.basis}` : "") : "";
      at.hidden = !at.textContent;
    } catch (e) { toast("Could not be shown: " + e.message); }
  } }, icon("eye"), label);
  const copy = h("button", { class: "btn sm", type: "button", onclick: async () => { try { await copyText(await get(), what + " copied"); } catch (e) { toast("Not copied: " + e.message); } } }, icon("copy"), "Copy");
  return h("span", { class: "secretrow" }, dots, val, show, copy, at);
}

function vaultSaveHash(rec) {
  return h("button", { class: "btn sm", type: "button", title: "Save the hash as a text file, as stored, for password-recovery software. The export is written to the custody log.",
    onclick: async () => {
      try {
        const value = (await post("/api/vault_reveal", { id: rec.id, field: "hash", purpose: "export" })).value;
        const name = `my-eyes-only-hash-${rec.hash.fingerprint}.txt`;
        const a = h("a", { href: URL.createObjectURL(new Blob([value + "\n"], { type: "text/plain" })), download: name });
        document.body.append(a); a.click(); a.remove(); toast("Saved " + name);
      } catch (e) { toast("Not saved: " + e.message); }
    } }, icon("download"), "Save as file");
}

function vaultProgress(job) {
  const bar = h("i"), line = h("span", { class: "faint" });
  const stop = h("button", { class: "btn sm", type: "button", onclick: async () => { stop.disabled = true; try { await post("/api/vault_stop", {}); } catch (_) { /* the search ends by itself */ } } }, "Stop");
  const paint = j => {
    bar.style.width = (100 * j.tried / Math.max(1, j.of)).toFixed(1) + "%";
    const left = j.rate ? (j.of - j.tried) / j.rate : null;
    line.textContent = `${fmtN(j.tried)} of ${fmtN(j.of)} tried` + (j.rate ? ` · ${fmtN(Math.round(j.rate))} a second · ${span(left)} left at most` : "");
  };
  paint(job);
  const el = h("div", { class: "searching", role: "status" }, h("div", { class: "progress", role: "progressbar", "aria-label": "Passcode search", "aria-valuemin": 0, "aria-valuemax": job.of }, bar),
    h("div", { class: "searchline" }, line, stop));
  el._paint = paint;
  return el;
}

function vaultPasscode(rec, d, again) {
  const p = rec.passcode, running = d.job.running && d.job.record === rec.id;
  const start = async body => { try { await post("/api/vault_search", { id: rec.id, ...body }); again(); } catch (e) { toast("Not started: " + e.message); } };
  const find = (label, primary) => h("button", { class: "btn" + (primary ? " primary" : ""), type: "button", disabled: d.job.running || null,
    onclick: () => start({}) }, icon("key"), label);
  // Where in the list a passcode was found, and how long that took, would give it away (the order is public), so
  // a found passcode says only how it was looked for.  A search that found nothing says how many were tried.
  const when = p.utc ? ` · ${p.utc.replace("T", " ").replace("Z", " UTC")}` : "";
  const how = p.method === "given to the examiner and checked" ? "Given to the examiner and checked against the hash" + when
    : p.state === "found" ? `Found by trying ${p.method || "candidates"}` + (p.of > 1 ? ` (${fmtN(p.of)} candidates)` : "") + when
    : p.tried ? `${fmtN(p.tried)} of ${fmtN(p.of)} tried` + (p.seconds ? ` in ${p.seconds < 0.1 ? "under 0.1" : p.seconds < 10 ? p.seconds.toFixed(1) : Math.round(p.seconds)} s` : "") + when : "";
  if (running) return vaultProgress(d.job);
  if (p.state === "found") return h("div", { class: "pcfound" },
    h("div", { class: "secretline" }, h("span", { class: "chip ok" }, icon("check"), p.kind === "a four-digit passcode" ? "Four-digit passcode found" : "Passphrase found"), vaultSecret(rec, "passcode", "Passcode")),
    how ? h("div", { class: "faint how" }, how) : null);
  if (p.state === "not found") return h("div", null,
    h("div", null, p.of >= 10000 ? "Not a four-digit passcode. " : `None of the ${fmtN(p.of)} candidates. `,
      p.of >= 10000 ? `The app's other choice is ${d.passphrase_rule}; no search can cover that.` : null),
    h("div", { class: "faint how" }, "Try candidates below, or save the hash for password-recovery software. ", how));
  if (p.state === "stopped") return h("div", null, h("span", { class: "faint" }, `Stopped after ${fmtN(p.tried)} of ${fmtN(p.of)}. `), find("Search again", true));
  // How long it takes depends on the engine: say so before the search is started, not after an hour of waiting.
  const fast = (d.engines || []).includes("bcrypt module");
  return h("div", null, find("Find the passcode", true),
    h("div", { class: "faint how" }, "Tries every four-digit code on this computer: numbers from the account's own details first, then the usual choices, then the rest. Nothing is sent anywhere. ",
      fast ? "It takes a few seconds." : h("span", { class: "slowengine" }, "The fast engine (the Python package bcrypt) is not installed here, so the built-in one is used: about two tries a second, up to about an hour for all ten thousand. The search can be stopped at any time.")));
}

function vaultRecord(rec, d, again) {
  const [label, tone, title] = VAULT_STATE[rec.state] || [rec.state, "", rec.state];
  const result = h("span", { class: "checkresult", role: "status" });
  const given = h("input", { class: "field", type: "text", autocomplete: "off", spellcheck: "false", placeholder: "A passcode you were given", "aria-label": "A passcode to check" });
  const check = async () => {
    if (!given.value) { given.focus(); return; }
    result.replaceChildren(h("span", { class: "faint" }, "Checking…"));
    try {
      const r = await post("/api/vault_check", { id: rec.id, passcode: given.value });
      if (r.match) { toast("It matches. Kept in the case."); again(); }
      else result.replaceChildren(h("span", { class: "chip" }, "Does not match"));
    } catch (e) { result.replaceChildren(h("span", { class: "chip danger" }, e.message)); }
  };
  given.addEventListener("keydown", e => { if (e.key === "Enter") check(); });
  const list = h("textarea", { class: "field", rows: 4, spellcheck: "false", placeholder: "One candidate on each line", "aria-label": "Candidates, one on each line" });
  const file = h("input", { type: "file", accept: ".txt,.lst,.dic,text/plain", "aria-label": "A word list file", onchange: async e => {
    const f = e.target.files[0];
    if (!f) return;
    if (f.size > 24 * 1024 * 1024) { toast("That list is larger than 24 MB. Split it, or use the saved hash with password-recovery software."); e.target.value = ""; return; }
    list.value = await f.text();
  } });
  const tryList = h("button", { class: "btn", type: "button", disabled: d.job.running || null, onclick: async () => {
    if (!list.value.trim()) { list.focus(); return; }
    try { await post("/api/vault_search", { id: rec.id, candidates: list.value }); again(); } catch (e) { toast("Not started: " + e.message); }
  } }, "Try these");
  return h("section", { class: "panel vrec", "data-state": rec.state },
    h("div", { class: "ph" }, h("h3", null, title), rec.state !== "live" ? h("span", { class: "chip " + tone }, label) : null,
      rec.copies > 1 ? h("span", { class: "faint", title: rec.locations.join("\n") }, `${rec.copies} copies on the phone`) : null),
    h("div", { class: "pb" }, h("dl", { class: "kv" },
      h("dt", null, "Passcode"), h("dd", null, vaultPasscode(rec, d, again)),
      h("dt", null, "Check a passcode"), h("dd", null, h("span", { class: "checkrow" }, given, h("button", { class: "btn", type: "button", onclick: check }, "Check"), result)),
      h("dt", null, "Stored hash"), h("dd", null, h("div", { class: "secretline" }, h("span", { class: "faint" }, `bcrypt · cost ${rec.cost} · ${rec.hash.length} characters`), vaultSecret(rec, "hash", "Hash"), vaultSaveHash(rec))),
      rec.master_key.present ? [h("dt", null, "Master key"), h("dd", null, h("div", { class: "secretline" }, h("span", { class: "faint" }, "AES-256 · 32 bytes"), vaultSecret(rec, "master_key", "Master key")))] : [h("dt", null, "Master key"), h("dd", { class: "faint" }, "Not readable in this copy of the record (overwritten).")],
      rec.master_key_iv.present ? [h("dt", null, "Master key IV"), h("dd", null, h("div", { class: "secretline" }, h("span", { class: "faint" }, "16 bytes"), vaultSecret(rec, "master_key_iv", "IV")))] : null,
      h("dt", null, "Where it stands"), h("dd", null, h("span", { class: "mono where" }, rec.source), " ", basis("DATA"),
        rec.locations.length > 1 ? h("details", { class: "copies" }, h("summary", null, `All ${rec.locations.length} copies`), h("ul", null, rec.locations.map(x => h("li", { class: "mono" }, x)))) : null)),
      h("details", { class: "trylist" }, h("summary", null, "Try a list of candidates"),
        h("p", { class: "faint" }, "For a passphrase, or codes taken from other evidence. Each line is tried as written. The list stays on this computer."),
        list, h("div", { class: "listrow" }, file, tryList))));
}

function vaultItem(it) {
  const thumb = it.objects.find(o => o.role === "thumbnail" && o.path) || it.objects.find(o => o.role === "media" && o.path && ["jpeg", "png", "webp", "gif"].includes(o.type));
  const media = it.objects.find(o => o.role === "media");
  const onPhone = (it.files || [])[0];                 // the item's own file, when the phone still holds it readable
  // short enough for a tile: where a readable copy of the item is
  const state = [onPhone ? "on the phone" : "", !media ? "no address stored" : media.status === "recovered" ? "server copy" : media.status === "not asked" ? "not fetched" : media.status].filter(Boolean).join(" · ");
  const stateLong = [onPhone ? "A readable copy is cached on the phone" : "", !media ? "The record holds no server address" : media.status === "recovered" ? "Fetched from the servers and decrypted" : media.status === "not asked" ? "Not fetched from the servers" : "Server copy: " + media.status].filter(Boolean).join(". ");
  const timer = it.type === "Photo" ? (t => t ? t.text.charAt(0).toUpperCase() + t.text.slice(1) : "")(memTimer(it)) : "";
  const open = () => sheet("Vault item", provLine(it.source), kvTable({
    "Captured": fmtTs(it.captured_ts), "Saved to Memories": it.saved_ts ? fmtTs(+it.saved_ts) : "", "Time zone": it.time_zone || "",
    "Type": [it.type, it.format].filter(Boolean).join(" · "), "Size": it.width ? `${it.width}×${it.height}` : "",
    "Length": +it.duration > 0 && it.type !== "Photo" ? (+it.duration).toFixed(1) + " s" + (it.no_limit ? ", loops" : "") : "", "Viewing time": timer,
    "Favourite": it.favorite ? "Yes" : "No",
    "Item key": it.has_wrapped_key && it.has_clear_key ? "Stored wrapped and in the clear; the two were compared at import"
      : it.has_wrapped_key ? "Stored wrapped only; unwrapped with the master key" : it.has_clear_key ? "Stored in the clear" : "None stored",
    "Moved into the vault from": it.moved_from || "", "Snap ID": it.snap_id || "" }),
    it.objects.length ? storedObjects(it.objects)
      : h("p", { class: "faint" }, "The record holds no server address for this item."),
    onPhone ? h("div", { class: "memfile" }, onPhone.type === "mp4" ? videoThumb(fileUrl(onPhone.relpath), onPhone.relpath.split("/").pop()) : h("img", { src: thumbUrl(onPhone.relpath), alt: "The file cached on the phone for this item", loading: "lazy" }),
      h("div", null, h("div", null, "Cached on the phone, readable ", basis(onPhone.basis)), h("div", { class: "faint", style: "font-size:12px" }, onPhone.how),
        h("div", { class: "mono faint", style: "font-size:11px;overflow-wrap:anywhere" }, onPhone.relpath), provBtn(onPhone.relpath, "File record"))) : null,
    thumb ? h("img", { class: "vfull", src: serverThumbUrl(thumb.path), alt: "Vault item, decrypted" }) : null);
  return h("div", { class: "tile vitem", role: "button", tabindex: 0, onclick: open, onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } } },
    h("div", { class: "im" }, thumb ? h("img", { src: serverThumbUrl(thumb.path), loading: "lazy", alt: "" })
      : onPhone && onPhone.type !== "mp4" ? h("img", { src: thumbUrl(onPhone.relpath), loading: "lazy", alt: "" }) : icon(it.type === "Photo" ? "image" : "video"),
      it.favorite ? h("span", { class: "badge fav", title: "Marked as a favourite" }, "Favourite") : null),
    h("div", { class: "cap" }, h("div", { style: "font-weight:600" }, fmtTs(it.captured_ts, false)),
      h("div", { class: "faint" }, [it.type, it.width ? `${it.width}×${it.height}` : ""].filter(Boolean).join(" · ")),
      h("div", { class: "faint", title: stateLong }, state)));
}

async function vVault() {
  clearInterval(VAULT.timer);
  const d = await api("/api/vault");
  const again = () => { LAST_HASH = null; route(); };
  const s = d.summary || {};
  if (!d.records.length && !d.items.length) return page(head("My Eyes Only", "The private vault inside Memories."),
    h("div", { class: "empty-state" }, h("h3", null, "No vault on this phone"),
      "The Memories database holds no vault record, in the table, in earlier copies or in released space, and no saved snap is marked private. ",
      d.summary && d.summary.set_up === undefined ? "This case was imported by an earlier version; import the evidence again to search for one." : ""));
  const live = d.records.find(r => r.state === "live"), keyed = d.records.find(r => r.master_key.present);
  const pc = live ? live.passcode : null;
  const compared = (s.agree || 0) + (s.differ || 0);
  const fetchable = d.items.reduce((n, it) => n + it.objects.filter(o => o.status === "not asked").length, 0);
  const fetched = d.items.reduce((n, it) => n + it.objects.filter(o => o.status === "recovered").length, 0);
  const item = (t, v, small, tone) => h("div", null, h("dt", null, t), h("dd", { class: tone || null }, v, small ? h("small", null, small) : null));
  const ledger = h("dl", { class: "ledger facts" },
    item("Items in the vault", fmtN(d.items.length), s.originals_marked_deleted ? `${fmtN(s.originals_marked_deleted)} originals kept, marked deleted` : ""),
    item("Passcode", !live ? "No record in use" : pc.state === "found" ? "Found" : pc.state === "not searched" ? "Not searched" : pc.state === "not found" ? "Not found" : "Search stopped",
      live && pc.state === "found" ? pc.kind : d.records.length > 1 ? `${fmtN(d.records.length)} records on the phone` : ""),
    item("Master key", keyed ? "Stored on the phone" : "Not found", keyed ? "not protected by the passcode" : ""),
    item("Item keys", s.wrapped ? `${fmtN(s.unwrapped)} of ${fmtN(s.wrapped)} unwrapped` : "None wrapped",
      compared ? (s.differ ? `${fmtN(s.differ)} differ from the app's own copy` : `all ${fmtN(compared)} equal the app's own copy`) : "", s.differ ? "tapeval" : null));
  const go = fetchable ? h("button", { class: "btn primary", type: "button", onclick: async () => { if (await startFetch({ scope: "vault" }, `the ${fmtN(fetchable)} stored objects of the vault`)) onDownloaded(again); } },
    icon("cloud"), "Fetch from Snapchat's servers") : null;
  const el = page(head("My Eyes Only", "The private vault inside Memories: what protects it, and what is in it.", go),
    ledger,
    keyed ? h("p", { class: "note vnote" }, "The passcode guards the screen in the app, not the content. The vault's master key is stored beside the passcode hash and is not wrapped by it, so every item below is decrypted without the passcode. ",
      s.wrapped && s.unwrapped === s.wrapped ? "The key fits: it unwraps every item key with valid padding. " : "", basis("DATA")) : null,
    h("h2", null, d.records.length > 1 ? `Passcode records · ${d.records.length}` : "Passcode and keys"),
    d.records.length ? h("div", { class: "vrecs" }, d.records.map(r => vaultRecord(r, d, again)))
      : h("p", { class: "faint" }, "No vault record is left on the phone, although saved snaps are marked private. Their own keys, where the app kept them in the clear, still decrypt them."),
    h("h2", null, `Items · ${fmtN(d.items.length)}`),
    d.items.length ? h("p", { class: "faint", style: "margin-top:0" }, fetched ? `${fmtN(fetched)} stored objects fetched and decrypted. ` : "", fetchable ? `${fmtN(fetchable)} can be asked for: each is a plain download of an address the phone stores, decrypted with the item's key.` : "Open an item for its record and its stored objects.") : null,
    d.items.length ? h("div", { class: "grid gallery" }, d.items.map(vaultItem)) : h("p", { class: "faint" }, "No saved snap is marked private."));
  el.classList.add("vault");
  if (d.job.running) {
    VAULT.timer = setInterval(async () => {
      let j;
      try { j = await api("/api/vault_job", {}, undefined); } catch (_) { return; }
      const box = el.querySelector(".searching");
      if (j.running && box && box._paint) box._paint(j);
      if (!j.running) { clearInterval(VAULT.timer); if (el.isConnected) again(); }
    }, 400);
  }
  el._leaving = () => clearInterval(VAULT.timer);
  return el;
}
VIEWS.vault = vVault;
