/* Start-up: runs after app.js and features.js have defined every view. */
"use strict";
buildShell();
initPalette();
initKeys();
initSourceMode();
jobPoll();                                   // a download started earlier is still shown after a reload
api("/api/overview").then(o => {
  OV = o; updateNavCounts(o); $("#ver").textContent = "v" + (o.app_version || o.meta.tool_version || ""); $("#ver").title = "This is the running version. The case was built with version " + (o.meta.tool_version || "unknown") + ".";
  DEVICE_TZ = o.device_timezone || null;
  const b = document.querySelector('#tzseg [data-tz="device"]');
  if (b) { if (DEVICE_TZ) b.title = "Times in the zone the phone recorded: " + DEVICE_TZ; else { b.disabled = true; b.title = "No time zone was found in this evidence"; if (TZ === "device") TZ = "utc"; } }
  const chip = $("#casechip"); chip.append(h("a", { class: "seal ok", href: "#/evidence", title: "Evidence folder seal (SHA-256). Open integrity details." }, icon("shield"), "Sealed ", h("span", { class: "mono" }, (o.meta.evidence_seal_sha256 || "").slice(0, 12) + "…")));
  if (TZ === "device") route();
}).catch(() => {});
route();
