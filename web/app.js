// AI Fabric Designer UI — talks to the Python engine via /api/*
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = (n) => (typeof n === "number" ? n.toLocaleString() : esc(n));

const BASE = {};   // form values as shipped, restored before a platform's config_defaults are applied
let CAT = null, LAST = null, activeTab = decodeURIComponent(location.hash.slice(1)) || "Back-end", timer = null;

const ROLE_DEFAULT = {
  leaf: "", spine: "", superspine: "", "fe-leaf": "SSE-T8164", "fe-spine": "SSE-T8164",
  "storage-leaf": "SSE-T8164", "storage-spine": "SSE-T8164", "oob-leaf": "SSE-G3748", "oob-agg": "SSE-F3648",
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
  $("#cfg").elements["storage.sizing"].addEventListener("change", lockStorageNodes);
  lockStorageNodes();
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
  const name = (cd.match(/filename="([^"]+)"/) || [])[1] || "AI_Fabric_TG-" + (fmtName.startsWith("portmap") ? fmtName + ".csv" :
    fmtName.startsWith("topology-") ? "topology." + fmtName.slice(9) : fmtName === "bom-summary" ? "bom-summary.xlsx" : "design." + fmtName);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(await res.blob()); a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

// ---- zoomable diagrams: + / − / fit / 1:1 / full screen, Ctrl+wheel or pinch at the pointer, double-click to
// zoom in, drag to pan. The view of each diagram is kept across re-renders (ZOOM[key]).
const ZOOM = {};
function zoomable(box) {
  const svg = box.querySelector("svg");
  if (!svg) return;
  const key = box.dataset.zoom;
  const vb = (svg.getAttribute("viewBox") || "").split(/[ ,]+/).map(Number);
  const W = vb[2] || Number(svg.getAttribute("width")) || 1000, H = vb[3] || Number(svg.getAttribute("height")) || 600;
  svg.setAttribute("width", W); svg.setAttribute("height", H);
  box.innerHTML = `<div class="zbar"><button type="button" data-z="in" title="Zoom in">+</button>` +
    `<button type="button" data-z="out" title="Zoom out">−</button><button type="button" data-z="fit" title="Fit to view">Fit</button>` +
    `<button type="button" data-z="one" title="Actual size">1:1</button><span class="zpct"></span>` +
    `<button type="button" data-z="full" title="Full screen (Esc to leave)">Full screen</button></div><div class="zview"></div>`;
  const view = box.querySelector(".zview"), pct = box.querySelector(".zpct");
  view.appendChild(svg);
  let st = ZOOM[key];
  const size = () => {                                   // viewport: diagram aspect, at most 80% of the screen
    const full = document.fullscreenElement === box;
    const vw = view.clientWidth || box.clientWidth || W;
    view.style.height = full ? "" : Math.round(Math.min(vw * H / W, window.innerHeight * 0.8)) + "px";
    return [view.clientWidth || vw, view.clientHeight || vw * H / W];
  };
  const fitS = () => { const [vw, vh] = size(); return Math.min(vw / W, vh / H); };
  const apply = () => {
    const [vw, vh] = [view.clientWidth, view.clientHeight];
    const sw = W * st.s, sh = H * st.s;               // keep the diagram on screen; centre it when smaller
    st.x = sw <= vw ? (vw - sw) / 2 : Math.min(0, Math.max(vw - sw, st.x));
    st.y = sh <= vh ? (vh - sh) / 2 : Math.min(0, Math.max(vh - sh, st.y));
    svg.style.transform = `translate(${st.x}px, ${st.y}px) scale(${st.s})`;
    pct.textContent = Math.round(st.s * 100) + "%";
    view.classList.toggle("pannable", sw > vw + 1 || sh > vh + 1);
    ZOOM[key] = st;
  };
  const fit = () => { st = { s: fitS(), x: 0, y: 0, fit: true }; apply(); };
  const zoomAt = (f, cx, cy) => {
    const s2 = Math.min(Math.max(st.s * f, fitS() * 0.5), 8);
    st.x = cx - (cx - st.x) * s2 / st.s; st.y = cy - (cy - st.y) * s2 / st.s; st.s = s2; st.fit = false; apply();
  };
  const centre = () => [view.clientWidth / 2, view.clientHeight / 2];
  size();
  if (!st || st.fit) fit(); else apply();
  box.querySelector(".zbar").onclick = (e) => {
    const z = e.target.dataset.z;
    if (z === "in") zoomAt(1.5, ...centre());
    else if (z === "out") zoomAt(1 / 1.5, ...centre());
    else if (z === "fit") fit();
    else if (z === "one") zoomAt(1 / st.s, ...centre());
    else if (z === "full") document.fullscreenElement === box ? document.exitFullscreen() : box.requestFullscreen && box.requestFullscreen();
  };
  view.addEventListener("wheel", (e) => {
    if (!e.ctrlKey && !e.metaKey) return;              // plain scroll still scrolls the page
    e.preventDefault();
    const r = view.getBoundingClientRect();
    zoomAt(Math.exp(-e.deltaY * 0.0025), e.clientX - r.left, e.clientY - r.top);
  }, { passive: false });
  view.addEventListener("dblclick", (e) => {
    const r = view.getBoundingClientRect();
    zoomAt(e.shiftKey ? 1 / 2 : 2, e.clientX - r.left, e.clientY - r.top);
  });
  let drag = null;
  view.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    drag = { x: e.clientX, y: e.clientY, sx: st.x, sy: st.y };
    view.setPointerCapture(e.pointerId); view.classList.add("dragging");
  });
  view.addEventListener("pointermove", (e) => {
    if (!drag) return;
    st.x = drag.sx + e.clientX - drag.x; st.y = drag.sy + e.clientY - drag.y; st.fit = false; apply();
  });
  const end = () => { drag = null; view.classList.remove("dragging"); };
  view.addEventListener("pointerup", end); view.addEventListener("pointercancel", end);
  box.addEventListener("fullscreenchange", () => { size(); st.fit ? fit() : apply(); });
}
window.addEventListener("resize", () => $$("#panes .svg[data-zoom]").forEach((b) => {
  const k = b.dataset.zoom; if (ZOOM[k] && ZOOM[k].fit) delete ZOOM[k];
}));

function storagePlan(p) {
  if (!p) return "";
  const g = (v) => (v >= 100 ? fmt(Math.round(v)) : Number(v).toFixed(2).replace(/\.?0+$/, ""));
  const secs = (v) => (v == null ? "—" : v < 120 ? `${v} s` : `${(v / 60).toFixed(1)} min`);
  const ck = p.checkpoint;
  return `<h3>Storage sizing</h3><p class="hint">${p.sizing === "per_gpu" ? `Storage nodes sized from the ${esc(p.tier)} tier (${esc(p.tier_use)}).` : "Fixed storage node count; checked against the target."}</p>` +
    table(["Parameter", "Value"], [
      ["Target per GPU (read / write)", `${g(p.read_gbps_per_gpu)} / ${g(p.write_gbps_per_gpu)} GB/s`],
      ["Cluster target (read / write)", `${g(p.need_read_gbps)} / ${g(p.need_write_gbps)} GB/s for ${fmt(p.gpus)} GPUs`],
      ["Per storage node (read / write, sustained)", `${g(p.node_read_gbps)} / ${g(p.node_write_gbps)} GB/s; NIC line rate ${g(p.node_link_gbps)} GB/s`],
      ["Nodes needed (read / write / minimum)", `${p.nodes_by_read} / ${p.nodes_by_write} / ${p.min_nodes}`],
      ["Storage nodes", `${p.nodes}${p.sizing === "fixed" && p.nodes !== p.nodes_sized ? ` (target needs ${p.nodes_sized})` : ""}`],
      ["Delivered (read / write)", `${g(p.delivered_read_gbps)} / ${g(p.delivered_write_gbps)} GB/s = ${g(p.delivered_read_per_gpu)} / ${g(p.delivered_write_per_gpu)} GB/s per GPU`],
      ["Network ceiling per GPU", `${g(p.nic_ceiling_per_gpu)} GB/s (${esc(p.nic)}, ${p.nic_gbit_per_node}G per node, line rate)`],
      ...(ck ? [["Checkpoint", `${g(ck.params_b)}B params x ${ck.bytes_per_param} B = ${g(ck.size_tb)} TB; write ${secs(ck.write_s)}, restore ${secs(ck.restore_s)}`]] : []),
    ]) + (p.warnings.length ? notes([], p.warnings) : "") +
    "<h3>Bandwidth tiers</h3>" + table(["Tier", "Read GB/s per GPU", "Write GB/s per GPU", "Typical use"],
      p.tiers.map((t) => [t.tier + (t.tier === p.tier ? " ✔" : ""), t.read, t.write, t.use]), [1, 2]) +
    "<h3>Design guidelines</h3><ol class=\"guide\">" + p.guidelines.map(([h, t]) => `<li><b>${esc(h)}.</b> ${esc(t)}</li>`).join("") + "</ol>";
}

// Cabling tab: one A end -> cable(s) -> (shuffler) -> B end card per link, with the wiring of one example shuffler
function cablingPane(list) {
  if (!list.length) return "";
  const endBox = (e, side) => `<div class="cend"><div class="ctag">${side} end</div><div class="crole">${esc(e.role)}</div>` +
    (e.detail ? `<div class="cdet">${esc(e.detail)}</div>` : "") + `<div class="cmod">${esc(e.model)}</div>` +
    `<div class="cdet">Port: ${esc(e.port)}</div>` + (e.optic ? `<div class="cdet">Optic: ${esc(e.optic)}</div>` : "") +
    `<div class="cqty">${fmt(e.ports)} ports</div></div>`;
  const seg = (c) => {
    if (c.kind === "shuffler") return `<div class="cshuf"><div class="ctag">Shuffler</div><div class="cmod">${esc(c.part)}</div>` +
      `<div class="cqty">${fmt(c.qty)} boxes</div></div>`;
    const cls = c.kind === "shuffler-cable" ? "cseg shuf" : c.kind === "harness" ? "cseg harn" : "cseg";
    const unit = c.kind === "shuffler-cable" ? "shuffler cables" : c.kind === "harness" ? "harnesses" : "cables";
    return `<div class="${cls}" title="${esc(c.desc)}"><div class="cpart">${esc(c.part)}</div><div class="cline"></div>` +
      `<div class="cqty">${fmt(c.qty)} ${unit}</div></div>`;
  };
  const nets = {};
  list.forEach((c) => (nets[c.net_label] = nets[c.net_label] || []).push(c));
  return `<p class="hint">Each card is one link type from its A end to its B end, with the cables (and shuffler, where one is used) in between. ` +
    `Counts are for the whole cluster before spares; the BOM adds spares and splits cables by length. ` +
    `Where a shuffler is used, the drawing below the card shows how one shuffler is wired.</p>` +
    Object.entries(nets).map(([net, cs]) => `<h3>${esc(net)}</h3>` + cs.map((c) => {
      const tot = [c.shufflers ? `${fmt(c.shufflers)} ${c.chain.some((x) => x.kind === "shuffler") ? "shuffler boxes" : "shuffler cables"}` +
          (c.cassettes ? ` (${fmt(c.cassettes)} shuffle cassettes, up to ${c.per_box} per box)` : "") : "",
        c.cables ? `${fmt(c.cables)} cables${c.chain.some((x) => x.kind === "harness") ? " incl. harnesses" : ""}` : ""].filter(Boolean).join(" · ") +
        (c.chain.some((x) => x.kind === "shuffler-cable") ? " (the shuffle is built into the cable)" : "");
      return `<div class="ccard"><div class="chead"><b>${esc(c.tier_label)}</b>${c.note ? " · " + esc(c.note) : ""}` +
        `<span>${esc(c.headline)} · ${esc(c.media)}</span></div>` +
        `<div class="cflow">${endBox(c.a, "A")}${c.chain.map(seg).join("")}${endBox(c.b, "B")}</div>` +
        `<div class="ctot">Total: ${tot}</div>` + (c.wiring ? wiringSvg(c.wiring) : "") + "</div>";
    }).join("")).join("");
}

function wiringSvg(w) {
  const nl = Math.max(1, ...w.ins.concat(w.outs).map((t) => t.split("\n").length));
  const n = Math.max(w.ins.length, w.outs.length), bh = 14 * nl + 16, rh = bh + 14, top = 58, W = 900, bw = 280;
  const H = top + n * rh + 40, xl = 10, xr = W - bw - 10, mx0 = xl + bw + 40, mx1 = xr - 40;
  const y = (i, k) => top + (n - k) * rh / 2 + i * rh + rh / 2;
  const cols = ["#2563eb", "#c2410c", "#15803d", "#7c3aed", "#be185d", "#0e7490", "#a16207", "#4b5563"];
  const one = [...new Set(w.wires.map((x) => x.label))];
  let s = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="${W}" class="cwire">` +
    `<text x="${W / 2}" y="18" text-anchor="middle" font-size="14" font-weight="700" fill="#111827">${esc(w.title)}</text>` +
    `<text x="${xl}" y="${top - 12}" font-size="11" fill="#6b7280">${esc(w.in_title)}</text>` +
    `<text x="${xr + bw}" y="${top - 12}" text-anchor="end" font-size="11" fill="#6b7280">${esc(w.out_title)}</text>` +
    `<rect x="${mx0 - 18}" y="${top - 30}" width="${mx1 - mx0 + 36}" height="${n * rh + 34}" rx="10" fill="#fffbeb" stroke="#b45309" stroke-dasharray="6 4"/>` +
    `<text x="${W / 2}" y="${top - 14}" text-anchor="middle" font-size="11" fill="#92400e">${w.kind === "cable" ? "shuffle built into the cable" : "shuffler"}</text>`;
  w.wires.forEach((x) => {
    const y1 = y(x.a, w.ins.length), y2 = y(x.b, w.outs.length), c = cols[x.a % cols.length];
    s += `<path d="M${xl + bw} ${y1} L${mx0} ${y1} C${(mx0 + mx1) / 2} ${y1} ${(mx0 + mx1) / 2} ${y2} ${mx1} ${y2} L${xr} ${y2}" fill="none" stroke="${c}" stroke-width="2" opacity="0.8"/>`;
    if (one.length > 1 && x.label) s += `<text x="${mx0 + 4}" y="${y1 - 4}" font-size="10" fill="${c}">${esc(x.label)}</text>`;
  });
  const box = (x, yy, t, c) => {
    const ls = t.split("\n"), y0 = yy - (ls.length - 1) * 7 + 4;
    return `<rect x="${x}" y="${yy - bh / 2}" width="${bw}" height="${bh}" rx="6" fill="#fff" stroke="${c}" stroke-width="1.5"/>` +
      ls.map((l, k) => `<text x="${x + bw / 2}" y="${y0 + k * 14}" text-anchor="middle" font-size="${k ? 11 : 12}" ` +
        `font-weight="${k || ls.length === 1 ? 400 : 700}" fill="#111827">${esc(l)}</text>`).join("");
  };
  w.ins.forEach((t, i) => (s += box(xl, y(i, w.ins.length), t, cols[i % cols.length])));
  w.outs.forEach((t, i) => (s += box(xr, y(i, w.outs.length), t, "#374151")));
  const legend = (one.length === 1 && one[0] ? `Each line = ${one[0]}. ` : "") + w.note;
  s += `<foreignObject x="10" y="${H - 34}" width="${W - 20}" height="34"><div xmlns="http://www.w3.org/1999/xhtml" style="font-size:11px;color:#4b5563;line-height:1.3">${esc(legend)}</div></foreignObject></svg>`;
  return `<div class="cwrap">${s}</div>`;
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
// storage sized from GB/s per GPU: the node field shows the computed count, read-only; "fixed" unlocks it
// with that count as the starting value
function lockStorageNodes() {
  const f = $("#cfg").elements, el = f["storage.nodes"], auto = f["storage.sizing"].value === "per_gpu";
  el.readOnly = auto;
  el.title = auto ? "Sized from GB/s per GPU: switch Sizing to fixed node count to edit" : "";
  el.closest("label").firstChild.textContent = auto ? "Storage nodes (sized) " : "Storage nodes (fixed) ";
}

function showStorageNodes(d) {
  const f = $("#cfg").elements, sp = d.networks && d.networks.storage && d.networks.storage.plan;
  if (sp && f["storage.sizing"].value === "per_gpu") f["storage.nodes"].value = sp.nodes;
  lockStorageNodes();
}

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
  showStorageNodes(d);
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
    if (x.mode === "converged") { panes[title] = notes(x.notes) + storagePlan(x.plan); continue; }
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
    if (key === "storage") panes[title] = storagePlan(x.plan) + "<h3>Dedicated storage fabric</h3>" + panes[title];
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
    const unit = lo.unit || "SU";
    const rk = [[lo.compute_racks, "compute"], [lo.patch_racks, "shuffle/patch"], [lo.leaf_racks, unit + " leaf"],
      [lo.be_spine_racks, "back-end spine"], [lo.fe_spine_racks, "front-end spine"], [lo.svc_leaf_racks, "service pod leaf"],
      [lo.storage_racks, `storage node (${lo.storage_nodes} nodes)`], [lo.control_racks, `control / head node (${lo.control_nodes} nodes)`],
      [lo.storage_net_racks, "storage network"], [lo.oob_racks, "OOB (aggregation + core)"]].filter(([v]) => v).map(([v, t]) => `${v} ${t}`).join(", ");
    const halls = (lo.hall_list || []).length > 1
      ? `${lo.halls} data halls (the network design is the same; whole ${unit}s per hall, spine and service pod racks shared out evenly across the halls, cables between halls at the longest standard length): ` +
        lo.hall_list.map((h) => `hall ${h.hall} ${unit} ${h.sus[0]}–${h.sus[h.sus.length - 1]}, ${h.compute_racks} compute + ${h.network_racks} network${h.node_racks ? " + " + h.node_racks + " node" : ""} racks, about ${h.size_m[0]} m x ${h.size_m[1]} m`).join("; ") + ". All halls together: "
      : `Hall about ${lo.hall_m[0]} m x ${lo.hall_m[1]} m: `;
    panes["Layout"] = `<p class="hint">${halls}${rk} racks. Back-end spines, front-end spines and the service pod (its leaf racks, OOB racks, storage and control nodes) each have their own rows; OOB aggregation and core switches have their own OOB racks, other management switches go into free RU of those racks (${lo.core_racks_per_row} racks per row; compute racks ${lo.compute_rack_width_m} m wide, other racks ${lo.options.rack_width_m} m). Storage nodes ${lo.options.storage_node_ru}U, up to ${lo.options.storage_nodes_per_rack} per rack; control nodes ${lo.options.control_node_ru}U, up to ${lo.options.control_nodes_per_rack} per rack (assumed; set them under layout). Lengths = tray route + ${lo.options.vertical_m} m rise/drop + ${lo.options.slack_m} m slack, rounded up to standard lengths.</p>` +
      `<div class="svg" data-zoom="floorplan">${d.svgs.floorplan || ""}</div>` +
      "<h3>Back-end cable lengths</h3>" + table(["Length (m)", ...kinds.map((k) => kindName[k] || k)],
        bins.map((b) => [b + " m", ...kinds.map((k) => lo.cable_lengths[k][b] || 0)]), kinds.map((_, i) => i + 1)) +
      "<h3>Rows</h3>" + table(["Hall", "Row", "Kind", unit, "Compute racks", "Network racks", "Node racks"],
        [...lo.rows].sort((a, b) => (a.hall || 1) - (b.hall || 1) || (a.hall_row || a.row) - (b.hall_row || b.row))
          .map((r) => [r.hall || 1, r.hall_row || r.row, r.label || r.kind, r.su || "", r.compute_racks, r.network_racks, r.node_racks || 0]), [4, 5, 6]) +
      "<h3>Rack elevations (network, storage and control)</h3>" + table(["Rack", "Kind", "Hall", "Row", "U", "Device", "Model"],
        lo.racks.flatMap((rk) => rk.devices.map((dv) => [rk.rack, rk.kind, rk.hall || 1, rk.hall_row || rk.row, dv.u, dv.name, dv.model])).slice(0, 400));
  }
  panes["Cabling"] = cablingPane(d.cabling || []) + "<h3>All links</h3>" +
    table(["Network", "Tier", "A end role", "A end", "B end role", "B end", "Speed", "Media", "Links"],
    (d.cabling || []).map((c) => [c.net_label, c.tier_label + (c.note ? ` (${c.note})` : ""), c.a.role,
      `${c.a.model} [${c.a.port}]`, c.b.role, `${c.b.model} [${c.b.port}]`, `${c.speed}G`, c.media, c.links]), [8]);
  panes["Topology"] = `<p class="hint">Zoom: + / − buttons, Ctrl + scroll or pinch at the pointer, double-click to zoom in; drag to pan; Full screen for a closer look (Esc to leave).</p>` +
    Object.entries(d.svgs).filter(([k]) => k !== "floorplan").map(([k, v]) => `<div class="svg" data-zoom="${esc(k)}">${v}</div>`).join("");
  // BOM summary tab (next to Topology): switches, optics and cables per network and role
  const br = s.by_role;
  if (br && br.rows.length) {
    const cell = (items, total) => items.map((x) => `<div class="it"><span>${esc(x.role)}</span><span>${fmt(x.qty)}</span></div>`).join("") +
      (items.length > 1 ? `<div class="it tot"><span>Total</span><span>${fmt(total)}</span></div>` : "");
    const rows = br.rows.map((r) => `<tr><td class="net">${esc(r.label)}</td>` +
      ["switches", "optics", "cables"].map((k) => `<td>${r[k].length ? cell(r[k], r[k + "_total"]) : "—"}</td>`).join("") + "</tr>");
    rows.push(`<tr class="foot"><td>Spares</td><td class="num">${fmt(br.spares.switches)} (not in the Switches total)</td>` +
      `<td class="num">${fmt(br.spares.optics)}</td><td class="num">${fmt(br.spares.cables)}</td></tr>`);
    const rb = s.rack_blocks;
    let blocks = "";
    if (rb && rb.blocks && rb.blocks.length) {
      const holds = (h) => h.map((x) => `<div class="it"><span>${esc(x.item)}</span><span>${fmt(x.qty)}</span></div>`).join("");
      const brow = rb.blocks.map((b) => {
        const ls = b.lines.length ? b.lines : [{ type: "—", racks: 0, holds: [] }];
        return ls.map((l, i) => `<tr>${i === 0 ? `<td class="net" rowspan="${ls.length}">${b.n}. ${esc(b.block)}</td>` : ""}` +
          `<td>${esc(l.type)}</td><td class="num">${fmt(l.racks)}</td><td>${l.holds.length ? holds(l.holds) : "—"}</td></tr>`).join("");
      }).join("");
      blocks = `<h3>Rack blocks</h3><p class="hint">The cluster as sold, in five rack blocks; rack counts come from the hall layout.</p>` +
        `<div class="byrole"><table><thead><tr><th>Block</th><th>Rack type</th><th>Racks</th><th>Holds</th></tr></thead>` +
        `<tbody>${brow}<tr class="foot"><td>All blocks</td><td>Total racks</td><td class="tot num">${fmt(rb.total)}</td><td></td></tr></tbody></table></div>`;
    }
    panes["BOM summary"] = `<p class="hint">Switches by role and model, optics / cables by link, per network${d.view ? " (" + esc(d.view.label) + ")" : ""}. Role counts exclude spares; spares are listed in the Spares row.</p>` +
      `<div class="dl"><button type="button" data-pm="bom-summary">Download this tab (.xlsx)</button></div>` + blocks +
      `<h3>Switches, optics and cables</h3>` +
      `<div class="byrole"><table><thead><tr><th>Network</th><th>Switches by role (model)</th><th>Optics by link</th><th>Cables by link</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
  }
  panes["Validation"] = table(["Check", "Result", "Detail"], d.checks.map((c) => [c.check, c.ok ? "PASS" : "FAIL", c.detail])) +
    "<h3>Assumptions</h3>" + notes(d.assumptions, d.bom.warnings);

  const names = Object.keys(panes);
  if (!names.includes(activeTab)) activeTab = names[0];
  $("#tabs").innerHTML = names.map((t) => `<button type="button" class="${t === activeTab ? "on" : ""}">${esc(t)}</button>`).join("");
  $("#panes").innerHTML = `<div class="pane">${panes[activeTab]}</div>`;
  $$("#tabs button").forEach((b) => (b.onclick = () => { activeTab = b.textContent; render(LAST); }));
  $$("#panes button[data-pm]").forEach((b) => (b.onclick = () => download(b.dataset.pm)));
  $$("#panes .svg[data-zoom]").forEach(zoomable);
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
