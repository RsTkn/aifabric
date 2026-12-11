// AI Fabric Designer UI — talks to the Python engine via /api/*
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = (n) => (typeof n === "number" ? n.toLocaleString() : esc(n));

const BASE = {};   // form values as shipped, restored before a platform's config_defaults are applied
let CAT = null, LAST = null, activeTab = decodeURIComponent(location.hash.slice(1)) || "Back-end", timer = null;

const ROLE_DEFAULT = {
  leaf: "", spine: "", superspine: "", "fe-leaf": "SSE-T8196", "fe-spine": "SSE-T8164",
  "storage-leaf": "SSE-T8196", "storage-spine": "SSE-T8164", "oob-leaf": "SSE-G3748", "oob-agg": "SSE-F3648",
};

// any 401 means the session expired or was revoked: back to the sign-in page
const _fetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const res = await _fetch(...args);
  if (res.status === 401) {
    location.href = "/login?next=" + encodeURIComponent(location.pathname + location.hash);
    throw new Error("sign-in required");
  }
  return res;
};

async function showUser() {
  const s = await (await fetch("/api/session")).json();
  if (!s.auth || !s.user) return;
  $("#who").textContent = s.display || s.user;
  $("#user").hidden = false;
  if (s.role === "admin") {
    $("#adminlink").hidden = false;
    fetch("/api/admin/state").then((r) => r.json()).then((st) => {
      const n = (st.requests || []).filter((r) => r.status === "pending").length;
      if (n) $("#adminlink").insertAdjacentHTML("beforeend", `<span class="count" title="pending access requests">${n}</span>`);
    }).catch(() => {});
  }
  $("#logout").addEventListener("click", async () => {
    await fetch("/api/logout", { method: "POST" });
    location.href = "/login?signedout=1";
  });
}

async function init() {
  showUser();
  CAT = await (await fetch("/api/catalog")).json();
  const plat = $("#platform");
  for (const p of CAT.platforms) plat.add(new Option(`${p.vendor} — ${p.name}`, p.key));
  for (const sel of $$("select[data-role]")) {
    const role = sel.dataset.role;
    const r = role === "superspine" ? "spine" : role;
    if (sel.dataset.blank) sel.add(new Option(sel.dataset.blank, ""));
    for (const s of CAT.switches.filter((s) => s.roles.includes(r))) {
      const ports = s.ports.map((p) => `${p.count}x${p.speed >= 1000 ? p.speed / 1000 + "T" : p.speed + "G"}${p.connector ? " " + p.connector : ""}`).join(" + ");
      const lane = s.ports[0].lane_gbps;
      sel.add(new Option(`${s.model} — ${s.generation}, ${ports}, ${lane}G lanes${s.cooling === "liquid" ? ", liquid" : ""}`, s.model));
    }
    sel.value = sel.dataset.default ?? ROLE_DEFAULT[role] ?? sel.options[0]?.value;
  }
  for (const el of $("#cfg").elements) if (el.name) BASE[el.name] = el.type === "checkbox" ? el.checked : el.value;
  $("#cfg").addEventListener("input", schedule);
  $("#cfg").addEventListener("change", schedule);
  $("#dl").addEventListener("click", (e) => e.target.dataset.fmt && download(e.target.dataset.fmt));
  showPlatform();
  run();
}

function flatten(obj, pre = "", out = {}) {
  for (const [k, v] of Object.entries(obj || {})) {
    if (v && typeof v === "object" && !Array.isArray(v)) flatten(v, pre + k + ".", out);
    else out[pre + k] = v;
  }
  return out;
}

// apply the platform's reference-design defaults (e.g. Helios: TH5 front-end per SU, tiered OOB, in-band mgmt)
function applyPlatformDefaults(p) {
  const form = $("#cfg");
  const touched = new Set(CAT.platforms.flatMap((x) => Object.keys(flatten(x.config_defaults))));
  for (const name of touched) {
    const el = form.elements[name];
    if (!el || !(name in BASE)) continue;
    if (el.type === "checkbox") el.checked = BASE[name]; else el.value = BASE[name];
  }
  for (const [name, v] of Object.entries(flatten(p.config_defaults))) {
    const el = form.elements[name];
    if (!el) continue;
    if (el.type === "checkbox") el.checked = !!v; else el.value = v;
  }
}

// back-end NIC build in use: the platform's own, or a variant picked by NIC count (Helios: 3 Vulcano per GPU)
function activeNic(p) {
  const n = Number($("#cfg").elements["_be_nics"].value) || p.backend_nic.count;
  return Object.assign({}, p.backend_nic, (p.backend_nic.variants || []).find((v) => v.count === n) || {});
}

// platforms with NIC variants get a NICs-per-GPU picker instead of the free NIC count
function showNicVariants(p) {
  const b = p.backend_nic, vars = b.variants || [], gpn = p.gpus_per_node;
  $("#nicvarl").hidden = !vars.length;
  $("#nicnum").hidden = !!vars.length;
  if (!vars.length) return;
  const opt = (v) => `<option value="${v.count}">${v.count / gpn} (${v.count} per ${p.node_term || "node"}, ${(v.plane_options || []).join("/")} planes)</option>`;
  const sel = $("#nicvar"), inp = $("#cfg").elements["_be_nics"];
  sel.innerHTML = [b].concat(vars).map(opt).join("");
  sel.value = String(activeNic(p).count);
  if (!sel.value) sel.value = String(b.count);
  sel.onchange = () => { inp.value = sel.value === String(b.count) ? "" : sel.value; showPlatform(false); schedule(); };
}

// Planes list: the plane counts this platform (and NIC build) supports
function fillPlanes(p) {
  const sel = $("select[name='backend.planes']"), cur = sel.value;
  const list = activeNic(p).plane_options || [1, 2, 3, 4, 8];
  sel.innerHTML = `<option value="auto">auto (best)</option>` + list.map((n) => `<option>${n}</option>`).join("");
  sel.value = list.map(String).includes(cur) ? cur : "auto";
}

function showPlatform(apply = true) {
  const p = CAT.platforms.find((x) => x.key === $("#platform").value);
  if (!p) return;
  if (apply) { applyPlatformDefaults(p); $("#cfg").elements["_be_nics"].value = ""; }
  showNicVariants(p);
  fillPlanes(p);
  const b = activeNic(p), f = p.frontend_nic;
  const lanes = (b.lane_options || [b.lane_gbps]).join("/");
  const planes = (b.plane_options || [1]).join("/");
  const d = p.default_backend ? ` Default back-end switch: ${p.default_backend.leaf}.` : "";
  $("#platinfo").textContent = `${p.gpus_per_node} GPUs/node, ${p.nodes_per_rack} nodes/rack. Back-end ${b.count}x${b.speed}G ${b.cage} (${b.model}), ${lanes}G lanes, plane split ${planes}; front-end ${f.count}x${f.speed}G. ${p.scale_up}.${d}`;
  showSwitch();
}

function showSwitch() {
  const m = $("select[name='backend.leaf']").value;
  const p = CAT.platforms.find((x) => x.key === $("#platform").value);
  const model = m || (p && p.default_backend && p.default_backend.leaf) || "SSE-T8164";
  const s = CAT.switches.find((x) => x.model === model);
  $("#swinfo").textContent = s ? `${s.model}: ${s.optics || s.description}` : "";
  showGrowth();
}

// growth: label the day-1 / expansion inputs in the chosen unit
// growth: HGX / OAM server designs grow by SU or GPU node; rack-scale platforms (NVL72/NVL144/Helios) by SU or rack
function showGrowth() {
  const p = CAT.platforms.find((x) => x.key === $("#platform").value);
  const rackScale = !!(p && p.node_term);
  const sel = $("#growunit"), nodes = $("#grownodes"), gpus = $("#growgpus"), racks = $("#growracks");
  nodes.hidden = nodes.disabled = gpus.hidden = gpus.disabled = rackScale;
  racks.hidden = racks.disabled = !rackScale;
  if (sel.selectedOptions[0] && sel.selectedOptions[0].disabled) { sel.value = rackScale ? "racks" : "nodes"; schedule(); }
  const u = sel.value;
  const word = { sus: "SUs", racks: "racks", nodes: "GPU nodes", gpus: "GPUs" }[u];
  $("#growinit").textContent = `Day-1 ${word}`;
  $("#growstep").textContent = `${word[0].toUpperCase() + word.slice(1)} per expansion`;
  $("#growhint").textContent = "Spines are sized for the full cluster and deployed on day 1; leaves, optics and patching are added per SU." +
    (u === "sus" ? "" : ` Growing by ${word}: the phase that starts an SU buys that SU's leaves; NIC optics, cables and per-rack items follow the ${word} deployed.`);
}

function schedule(e) {
  if (e && e.target && e.target.id === "platform") showPlatform();
  if (e && e.target && e.target.id === "growunit") showGrowth();
  if (e && e.target && e.target.name === "backend.leaf") showSwitch();
  clearTimeout(timer);
  timer = setTimeout(run, 250);
}

function setPath(obj, path, val) {
  const keys = path.split(".");
  let o = obj;
  for (const k of keys.slice(0, -1)) o = o[k] ??= {};
  o[keys.at(-1)] = val;
}

function config() {
  const cfg = {};
  const form = $("#cfg");
  for (const el of form.elements) {
    if (!el.name || el.name.startsWith("_")) continue;
    let v;
    if (el.type === "checkbox") v = el.checked;
    else if (el.type === "number") { if (el.value === "") continue; v = Number(el.value); }
    else {
      v = el.value;
      if (v === "" && el.tagName === "SELECT") v = null;
      else if (el.name === "backend.planes" && v !== "auto") v = Number(v);
    }
    setPath(cfg, el.name, v);
  }
  const by = form.elements["_sizeby"].value;
  setPath(cfg, "cluster." + by, Number(form.elements["_size"].value) || 1);
  const nics = form.elements["_be_nics"].value;
  if (nics) setPath(cfg, "cluster.overrides", { backend_nic: { count: Number(nics) } });
  const svc = Number(form.elements["_svc_count"].value) || 0;
  cfg.frontend.extra_endpoints = svc ? [{ name: "Head / login / service nodes", count: svc, ports: 2,
    speed: Number(form.elements["_svc_speed"].value) || 200, cage: "QSFP112", lane_gbps: 100 }] : [];
  return cfg;
}

async function run() {
  const res = await fetch("/api/design", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(config()) });
  const d = await res.json();
  if (!d.ok) {
    $("#err").hidden = false; $("#err").textContent = d.error || "Design failed";
    $("#dl").hidden = true; return;
  }
  $("#err").hidden = true; $("#dl").hidden = false;
  LAST = d; render(d);
}

async function download(fmtName) {
  const res = await fetch("/api/export/" + fmtName, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(config()) });
  if (!res.ok) return alert("Export failed: " + ((await res.json().catch(() => ({}))).error || res.status));
  const cd = res.headers.get("Content-Disposition") || "";
  const name = (cd.match(/filename="([^"]+)"/) || [])[1] || (fmtName.startsWith("portmap") ? fmtName + ".csv" :
    fmtName.startsWith("topology-") ? "topology." + fmtName.slice(9) : "design." + fmtName);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(await res.blob()); a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

function table(headers, rows, numeric = []) {
  const kv = headers.length === 2 && headers[0] === "Parameter";
  return `<table${kv ? ' class="kv"' : ""}><thead><tr>${headers.map((h, i) => `<th${numeric.includes(i) ? ' class="n"' : ""}>${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows
    .map((r) => (r.sec ? `<tr class="sec"><td colspan="${headers.length}">${esc(r.sec)}</td></tr>` :
      `<tr>${r.map((v, i) => `<td class="${numeric.includes(i) ? "n" : ""}">${typeof v === "number" ? fmt(v) : esc(v)}</td>`).join("")}</tr>`))
    .join("")}</tbody></table>`;
}
const notes = (arr, warn = []) => `<ul class="notes">${arr.map((n) => `<li>${esc(n)}</li>`).join("")}${warn.map((n) => `<li class="warn">${esc(n)}</li>`).join("")}</ul>`;

// Growth > Show results for: Day-1, then for each later phase "<phase> only" (what it adds) and
// "Day-1 through <phase>" (everything installed so far; through the last phase is the full build)
function fillViews(d) {
  const sel = $("#growview"), v = d.view;
  const want = v ? (v.mode === "only" ? `${v.phase} only` : String(v.phase)) : "";
  const ph = d.growth ? d.growth.phases : [];
  const opts = [["", "Full build (all phases)"]];
  ph.forEach((p, i) => {
    if (ph.length < 2) return;
    if (i === 0) { opts.push(["1", `${p.name} only`]); return; }
    opts.push([`${i + 1} only`, `${p.name} only`]);
    if (i < ph.length - 1) opts.push([String(i + 1), `${ph[0].name} through ${p.name}`]);
  });
  sel.innerHTML = opts.map(([v, t]) => `<option value="${v}">${esc(t)}</option>`).join("");
  sel.value = want;
  sel.disabled = opts.length < 2;
  if (d.growth) {                                   // what the Day-1 / expansion amounts are measured against
    const g = d.growth.su, c = d.cluster, rs = !!(d.platform && d.platform.node_term);
    $("#growtarget").textContent = `Whole cluster: ${fmt(g.num_su)} SU(s) · ${fmt(c.racks)} racks · ` +
      (rs ? "" : `${fmt(c.nodes)} GPU nodes · `) + `${fmt(c.gpus)} GPUs (1 SU = ${fmt(g.su_racks)} racks${rs ? "" : ` = ${fmt(g.su_nodes)} GPU nodes`}).`;
  }
}

function render(d) {
  const s = d.summary;
  const cards = [
    ["GPUs", s.gpus], ["Nodes / trays", s.nodes], ["Compute racks", s.compute_racks],
    ["Back-end", `${s.backend_planes}P · ${s.backend_tiers}-tier`], ["Injection Tb/s", s.backend_bandwidth_tbps],
    ["Scalable units", s.su_count], ["Growth phases", s.phases],
    ["Switches", s.switch_count], ["Network racks", s.network_racks], ["Optics", s.optics_total], ["Cables", s.cables_total],
  ];
  fillViews(d);
  const v = d.view;
  $("#viewnote").hidden = !v;
  if (v && v.mode === "only") $("#viewnote").textContent = `Showing ${v.label}: adds ${fmt(v.racks_added)} racks and ${fmt(v.gpus_added)} GPUs ` +
    `(GPUs ${fmt(v.gpus_from + 1)}-${fmt(v.gpus_cum)} of ${fmt(v.gpus_total)}). Summary, BOM, topology and downloads cover only what this phase adds; spines and core were bought on Day-1.`;
  else if (v) $("#viewnote").textContent = `Showing ${v.label}: ${fmt(v.racks_cum)} of ${fmt(v.racks_total)} racks, ${fmt(v.gpus_cum)} of ${fmt(v.gpus_total)} GPUs. ` +
    "Summary, BOM, topology and downloads cover what is installed through this phase; spines and core are sized for the full build.";
  $("#cards").innerHTML = cards.map(([k, v]) => `<div class="card"><div class="v">${fmt(v)}</div><div class="k">${esc(k)}</div></div>`).join("") +
    `<div class="card ${s.checks_passed ? "ok" : "bad"}"><div class="v">${s.checks_passed ? "PASS" : "FAIL"}</div><div class="k">Validation</div></div>`;

  const panes = {};
  const n = d.networks;
  if (n.backend.skipped === "single_rack")
    panes["Back-end"] = `<p class="hint">${esc(d.assumptions.find((a) => a.startsWith("Back-end (scale-out) fabric not built")) || "")}</p>`;
  if (n.backend.enabled) {
    const be = n.backend, pl = be.plane;
    panes["Back-end"] = table(["Parameter", "Value"], [
      ["NIC", be.nic_desc],
      ["Plane design", be.plane_desc],
      ["Scalable unit (SU)", `${be.su_nodes} nodes = ${be.su_racks} racks = ${be.su_gpus} GPUs`],
      ["Endpoint speed / rails per plane", `${be.endpoint_speed}G / ${be.rails_per_plane}`],
      ["Per rack, per rail, per plane", `${be.rack_rail_plane_links} x ${be.endpoint_speed}G (${be.rails_per_plane} rails)`],
      ["Uplinks", be.uplinks], ["Max GPUs at 2 tiers (this option)", be.max_gpus_2tier],
      ["Endpoints", `${fmt(be.endpoints_total)} total, ${fmt(be.endpoints_per_plane)} per plane`],
      ["Tiers", pl.tiers], ["Leaf (per plane)", `${pl.leaf_model} x ${pl.leaves}`],
      ["Spine (per plane)", pl.spines ? `${pl.spine_model} x ${pl.spines}` : "—"],
      ["Super-spine (per plane)", pl.superspines ? `${pl.superspine_model} x ${pl.superspines}` : "—"],
      ["Scalable unit", `${pl.su_nodes} nodes · ${pl.num_su} SU · ${pl.rails_per_leaf} rail(s)/leaf`],
      ["Leaf uplinks", pl.up_per_leaf ? `${pl.up_per_leaf} x ${pl.up_speed}G` : "—"],
      ["Links per leaf–spine pair", pl.links_per_leaf_spine || "—"],
      ["Achieved oversubscription", pl.tiers > 1 ? `${pl.achieved_oversub}:1` : "n/a"],
      ["Leaf downlink ports used", `${pl.leaf_down_ports_used_max} / ${pl.leaf_down_ports}`],
      ["Spine ports used", pl.spines ? `${pl.spine_ports_used} / ${pl.spine_ports}` : "—"],
    ]) + notes(be.notes);
  }
  if (n.backend.enabled) {
    const be = n.backend;
    panes["Plane options"] = `<p class="hint">Every plane split this NIC and switch support, sized and ranked (fewest tiers, then switches, then optics). Pick one with Planes / Plane mode / Uplink speed.</p>` +
      table(["Option", "Uplinks", "SU racks", "Tiers", "Leaves", "Spines", "Super-spines", "Switches", "Optics", "Max GPUs @2-tier", "Compatible", "Chosen"],
        be.options.map((o) => o.error ? [o.label, "", "", "—", "", "", "", "", "", "", "n/a: " + o.error, ""] :
          [o.label, o.uplinks, o.su_racks, o.tiers, o.leaves, o.spines, o.superspines, o.switches, o.optics, o.max_gpus_2tier,
           o.compatible ? "yes" : "no — " + (o.issues[0] || ""), o.selected ? "✔" : ""]), [2, 3, 4, 5, 6, 7, 8, 9]);
    panes["Switch options"] = `<p class="hint">Best plane option for each Supermicro back-end switch (leaf = spine). Pluggable switches use MPO-12 / MPO-16 optics; SSE-T8264C uses co-packaged optics with MMC-16 faceplate connectors and 200G lanes (200G-lane NICs only).</p>` +
      table(["Switch", "Gen", "Optics / connector", "Best option", "Tiers", "Switches", "RU", "Optics", "Compatible", ""],
        be.switch_options.map((o) => o.error ? [o.model, o.generation, o.optics_desc, "n/a: " + o.error, "", "", "", "", "", ""] :
          [o.model, o.generation, o.optics_desc, o.label, o.tiers, o.switches, o.rack_units, o.optics,
           o.compatible ? "yes" : "no — " + o.issue, o.selected ? "in use" : "USE:" + o.model]), [4, 5, 6, 7]);
  }
  for (const [key, title] of [["frontend", "Front-end"], ["storage", "Storage"]]) {
    const x = n[key];
    if (!x.enabled) continue;
    if (x.mode === "converged") { panes[title] = notes(x.notes); continue; }
    panes[title] = table(["Endpoint class", "Count", "Ports", "Speed (G)", "NIC"], x.classes.map((c) => [c.name, c.count, c.ports, c.speed, c.model]), [1, 2, 3]) +
      "<h3>Switching</h3>" + table(["Parameter", "Value"], [
        ["Leaves", `${x.leaf_model} x ${x.leaves} (+${x.border_leaves} border${x.service_leaves ? `, +${x.service_leaves} service` : ""})`],
        ["Spines", x.spines ? `${x.spine_model} x ${x.spines}` : "collapsed pair"],
        ["Super-spines", x.superspines ? `${x.spine_model} x ${x.superspines}` : "—"],
        ["Leaf uplinks", `${x.up_per_leaf} x ${x.up_speed}G`], ["Achieved oversubscription", `${x.achieved_oversub}:1`],
        ...(x.dual_homing ? [["Homing", `dual-homed — ${x.dual_homing}`]] : []),
        ...(x.leaf_scope ? [["Leaf scope", x.leaf_scope === "su" ? "back-end SU based — leaf pairs per back-end SU" : "port optimized — leaf ports filled across the cluster"]] : []),
      ]) + (x.leaf_groups ? `<h3>Racks → compute leaf ${x.leaf_groups.group_size === 2 ? "pairs" : "groups"}</h3>` +
        table([x.leaf_groups.group_size === 2 ? "Leaf pair" : "Leaf", "SU", "Racks (nodes)", "Nodes", "Links per leaf", "Also on this pair"],
          x.leaf_groups.groups.map((g) => [g.name, g.su || "—", g.racks.map((r) => `${r.rack} (${r.nodes})`).join(", ") || "—",
            g.nodes, `${g.links_per_leaf} / ${x.leaf_groups.links_per_leaf_max}`,
            Object.entries(g.others || {}).map(([k, v]) => `${v} ${k}`).join(", ") || "—"]), [3]) : "") + notes(x.notes);
    if (key === "frontend" && x.design_choice) {
      const ch = x.design_choice;
      panes[title] = `<h3>Front-end design</h3><p class="hint">${fmt(ch.racks)} racks (≤ ${ch.max_racks}) on ${ch.su_racks}-rack back-end SUs: ` +
        `choose leaf pairs per back-end SU (racked with each SU, grows SU by SU) or a port-optimized design (leaf ports filled across the cluster, fewest leaves).</p>` +
        table(["Design", "Tiers", "Compute leaves", "All leaves", "Spines", "Switches", "Ports used / leaf (avg)", ""],
          ch.options.map((o) => [o.label, o.tiers, o.compute_leaves, o.leaves_total, o.spines, o.switches,
            `${o.ports_used_avg} / ${o.ports_per_leaf}`, o.selected ? "in use" : "FESCOPE:" + o.scope]), [1, 2, 3, 4, 5]) +
        "<h3>Endpoints</h3>" + panes[title];
    }
  }
  const swTable = (x) => table(["Role", "Model", "Qty"], x.switches.map((s) => [s.role, s.model, s.qty]), [2]);
  if (n.oob.enabled) {
    const o = n.oob;
    panes["OOB"] = table(["Parameter", "Value"], [["Management ports", `${o.ports} (compute racks ${o.compute_ports}, network racks / infra ${o.infra_ports})`],
      ...(o.scheme === "tiered" ? [["Compute-rack access", `${o.compute_access} x ${o.compute_access_model}`], ["Network racks", o.network_racks]] : []),
      ...(o.agg_groups ? [
        ["Compute-rack uplinks", `${o.compute_uplinks} per rack, dual-homed to an aggregation MC-LAG pair`],
        ["Network-rack uplinks", `${o.network_uplinks} per ${o.network_access_model}, dual-homed to an aggregation MC-LAG pair`],
        o.dists ? ["Aggregation → distribution → core", `1 x 100G from each aggregation switch to each switch of a distribution MC-LAG pair (${o.dists} x ${o.dist_model}, ${o.dist_ports_used} of ${o.dist_ports} ports); each distribution switch 1 x 100G to each core switch (${o.core_ports_used} of ${o.core_ports} ports)`]
          : ["Aggregation → core", `1 x 100G from each aggregation switch to each core switch (core MC-LAG pair, ${o.core_ports_used} of ${o.core_ports} ports)`],
        ["MC-LAG peer links", `${o.mclag_peer_links} x 100G per pair`]] : []),
      ["Console servers", o.console_servers]]) + "<h3>Switches</h3>" + swTable(o) +
      (o.agg_groups ? "<h3>Racks → aggregation MC-LAG pairs</h3>" + table(["Aggregation pair", "Racks", "Count", "Uplinks per rack"],
        o.agg_groups.map((g) => [g.name, `${g.kind}: ${g.racks[0]} – ${g.racks[g.racks.length - 1]}`, g.racks.length,
          g.kind === "compute" ? o.compute_uplinks : o.network_uplinks]), [2]) : "") + notes(o.notes);
  }
  if (n.inband && n.inband.enabled) {
    const x = n.inband;
    panes["In-band"] = table(["Parameter", "Value"], [["In-band ports", x.ports], ["Access", `${x.access} x ${x.access_model}`],
      ["Aggregation", `${x.aggs} x ${x.agg_model}`], ["Core", `${x.cores} x ${x.core_model}`]]) + notes(x.notes);
  }
  const rows = [];
  let sec = null;
  for (const c of d.bom.consolidated) {
    if (c.section !== sec) { sec = c.section; rows.push({ sec }); }
    rows.push([c.part, c.description, c.qty, c.spares, c.total, c.unit_price ?? "", c.ext_price ?? "", c.networks, c.scope || ""]);
  }
  panes["BOM"] = table(["Part", "Description", "Qty", "Spares", "Total", "Unit $", "Ext $", "Networks", "Scope"], rows, [2, 3, 4, 5, 6]) +
    (d.bom.unpriced_lines ? `<p class="hint">${d.bom.unpriced_lines} line(s) unpriced — the CLI takes a price list with --prices.</p>` : "");
  if (d.growth) {
    const g = d.growth, geo = g.su;
    const term = (CAT.platforms.find((x) => x.key === $("#platform").value) || {}).node_term || "node";
    const Nodes = term === "node" ? "GPU nodes" : term.split(" ").pop()[0].toUpperCase() + term.split(" ").pop().slice(1) + "s";
    const blk = (items) => table(["Section", "Part", "Qty", "Spares", "Total"],
      items.map((i) => [i.section, i.part, i.qty, i.spares, i.total]), [2, 3, 4]);
    panes["Growth"] = `<p class="hint">SU = ${geo.su_nodes} nodes = ${geo.su_racks} racks = ${geo.su_gpus} GPUs; ${geo.num_su} SU(s) in the target. ${esc(g.policy)}</p>` +
      table(["Phase", "SUs added", "Racks added", `${Nodes} added`, "SUs total", "Racks total", `${Nodes} total`, "GPUs total", "Switches added", "Optics added", "Cables added"],
        g.phases.map((p) => [p.name + (p.note ? ` (${p.note})` : ""), p.sus_added, p.racks_added, p.nodes_added, p.sus_cum, p.racks_cum, p.nodes_cum, p.gpus_cum,
          `${p.switch_count_added} — ${Object.entries(p.switches_added).map(([k, v]) => `${k} x${v}`).join(", ")}`,
          p.optics_added, p.cables_added]), [1, 2, 3, 4, 5, 6, 7, 9, 10]) +
      "<h3>One scalable unit</h3>" + blk(g.su_bom) +
      "<h3>Core (day 1)</h3>" + blk(g.core_bom) +
      "<h3>Common (day 1)</h3>" + blk(g.common_bom);
  }
  if (d.portmap) {
    const pm = d.portmap;
    const pick = (cols, names) => names.map((n) => cols.indexOf(n));
    const nicIdx = pick(pm.nic_cols, ["cable_id", "plane", "rack", "node", "gpu", "nic", "nic_port", "nic_leg", "rail", "shuffle", "shuffle_in", "shuffle_out", "leaf", "leaf_port", "leaf_conn", "nic_optic", "leaf_optic", "cable", "len_nic_std_m", "len_leaf_std_m"]);
    const fabIdx = pick(pm.fabric_cols, ["cable_id", "plane", "tier", "a_device", "a_port", "b_device", "b_port", "a_optic", "b_optic", "cable", "length_std_m"]);
    panes["Port map"] = `<p class="hint">Back-end cabling for SU 1 (first ${pm.nic.length} rows shown). Full maps: ${pm.counts.nic_leaf.toLocaleString()} NIC-leaf links and ${pm.counts.fabric.toLocaleString()} fabric links.</p>
      <div class="dl"><button type="button" data-pm="portmap-nic">Download NIC-leaf CSV</button><button type="button" data-pm="portmap-fabric">Download leaf-spine CSV</button></div>` +
      "<h3>NIC → leaf</h3>" + table(["Cable", "Plane", "Rack", "Node", "GPU", "NIC", "Port", "Leg", "Rail", "Shuffle", "In", "Out", "Leaf", "Leaf port", "Conn", "NIC optic", "Leaf optic", "Fiber", "Len NIC (m)", "Len leaf (m)"], pm.nic.map((r) => nicIdx.map((i) => r[i]))) +
      (pm.fabric.length ? "<h3>Leaf → spine</h3>" + table(["Cable", "Plane", "Tier", "From", "Port", "To", "Port", "Optic A", "Optic B", "Fiber", "Length (m)"], pm.fabric.map((r) => fabIdx.map((i) => r[i]))) : "");
  }
  if (d.layout && d.layout.options) {
    const lo = d.layout;
    const kinds = Object.keys(lo.cable_lengths);
    const bins = [...new Set(kinds.flatMap((k) => Object.keys(lo.cable_lengths[k])))].sort((a, b) => a - b);
    const kindName = { nic: "NIC → shuffle/leaf", sw: "Shuffle → leaf", "leaf-spine": "Leaf → spine", "spine-superspine": "Spine → super-spine" };
    panes["Layout"] = `<p class="hint">Hall about ${lo.hall_m[0]} m x ${lo.hall_m[1]} m: ${lo.compute_racks} compute racks, ${lo.patch_racks} shuffle/patch racks, ${lo.leaf_racks} leaf racks, ${lo.core_racks} core racks (${lo.core_racks_per_row} per row; compute racks ${lo.compute_rack_width_m} m wide, network racks ${lo.options.rack_width_m} m). Lengths = tray route + ${lo.options.vertical_m} m rise/drop + ${lo.options.slack_m} m slack, rounded up to standard lengths.</p>` +
      `<div class="svg">${d.svgs.floorplan || ""}</div>` +
      "<h3>Back-end cable lengths</h3>" + table(["Length (m)", ...kinds.map((k) => kindName[k] || k)],
        bins.map((b) => [b + " m", ...kinds.map((k) => lo.cable_lengths[k][b] || 0)]), kinds.map((_, i) => i + 1)) +
      "<h3>Rows</h3>" + table(["Row", "Kind", "SU", "Compute racks", "Network racks"],
        lo.rows.map((r) => [r.row, r.kind, r.su || "", r.compute_racks, r.network_racks]), [3, 4]) +
      "<h3>Network rack elevations</h3>" + table(["Rack", "Kind", "Row", "U", "Device", "Model"],
        lo.racks.flatMap((rk) => rk.devices.map((dv) => [rk.rack, rk.kind, rk.row, dv.u, dv.name, dv.model])).slice(0, 400));
  }
  panes["Cabling"] = table(["Network", "Tier", "A end", "B end", "Speed", "Media", "Links"],
    Object.values(n).flatMap((x) => (x.links || []).map((l) => [l.network, l.tier + (l.note ? ` (${l.note})` : ""),
      `${l.a.model} [${l.a.cage}]`, `${l.b.model} [${l.b.cage}]`, `${l.speed}G`, l.media.toUpperCase(), l.links * l.multiplier])), [6]);
  panes["Topology"] = `<div class="svg">${Object.entries(d.svgs).filter(([k]) => k !== "floorplan").map(([, v]) => v).join("")}</div>`;
  // BOM summary tab (next to Topology): switches, optics and cables per network and role
  const br = s.by_role;
  if (br && br.rows.length) {
    const cell = (items, total) => items.map((x) => `<div class="it"><span>${esc(x.role)}</span><span>${fmt(x.qty)}</span></div>`).join("") +
      (items.length > 1 ? `<div class="it tot"><span>Total</span><span>${fmt(total)}</span></div>` : "");
    const rows = br.rows.map((r) => `<tr><td class="net">${esc(r.label)}</td>` +
      ["switches", "optics", "cables"].map((k) => `<td>${r[k].length ? cell(r[k], r[k + "_total"]) : "—"}</td>`).join("") + "</tr>");
    const sum = (k) => br.rows.reduce((a, r) => a + r[k + "_total"], 0);
    rows.push(`<tr class="foot"><td>Spares</td><td class="num">${fmt(br.spares.switches)} (not in the Switches total)</td>` +
      `<td class="num">${fmt(br.spares.optics)}</td><td class="num">${fmt(br.spares.cables)}</td></tr>`);
    rows.push(`<tr><td class="net">All networks</td><td class="tot">${fmt(sum("switches"))}</td>` +
      `<td class="tot">${fmt(sum("optics") + br.spares.optics)} incl. spares</td><td class="tot">${fmt(sum("cables") + br.spares.cables)} incl. spares</td></tr>`);
    panes["BOM summary"] = `<p class="hint">Switches by role and optics / cables by link, per network${d.view ? " (" + esc(d.view.label) + ")" : ""}. Role counts exclude spares; the Spares row brings optics and cables to the summary totals.</p>` +
      `<div class="byrole"><table><thead><tr><th>Network</th><th>Switches by role</th><th>Optics by link</th><th>Cables by link</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
  }
  panes["Validation"] = table(["Check", "Result", "Detail"], d.checks.map((c) => [c.check, c.ok ? "PASS" : "FAIL", c.detail])) +
    "<h3>Assumptions</h3>" + notes(d.assumptions, d.bom.warnings);

  const names = Object.keys(panes);
  if (!names.includes(activeTab)) activeTab = names[0];
  $("#tabs").innerHTML = names.map((t) => `<button type="button" class="${t === activeTab ? "on" : ""}">${esc(t)}</button>`).join("");
  $("#panes").innerHTML = `<div class="pane">${panes[activeTab]}</div>`;
  $$("#tabs button").forEach((b) => (b.onclick = () => { activeTab = b.textContent; render(LAST); }));
  $$("#panes button[data-pm]").forEach((b) => (b.onclick = () => download(b.dataset.pm)));
  $$("#panes td").forEach((td) => {
    const t = td.textContent;
    if (t === "PASS" || t === "yes") td.classList.add("pass");
    if (t === "FAIL" || t.startsWith("no — ")) td.classList.add("fail");
    if (t.startsWith("FESCOPE:")) {
      const scope = t.slice(8);
      td.innerHTML = `<button type="button">Use ${scope === "su" ? "back-end SU based" : "port optimized"}</button>`;
      td.firstChild.onclick = () => { $("select[name='frontend.leaf_scope']").value = scope; run(); };
    }
    if (t.startsWith("USE:")) {
      const model = t.slice(4);
      td.innerHTML = `<button type="button">Use ${esc(model)}</button>`;
      td.firstChild.onclick = () => {
        for (const nm of ["backend.leaf", "backend.spine"]) $(`select[name='${nm}']`).value = model;
        $("select[name='backend.superspine']").value = "";
        showSwitch(); run();
      };
    }
  });
}

init();
