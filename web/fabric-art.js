// Shared brand-panel illustration for the sign-in pages: 4 spines, 8 rail leaves, one link from every leaf to
// every spine, NIC ports under each leaf coloured by rail (rails are never converged).
(function () {
  const svg = document.getElementById("fabric");
  if (!svg) return;

  const NS = "http://www.w3.org/2000/svg";
  const rail = ["#60a5fa", "#34d399", "#fbbf24", "#f472b6", "#a78bfa", "#22d3ee", "#fb923c", "#a3e635"];
  const el = (tag, attrs, parent = svg) => {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    parent.appendChild(e);
    return e;
  };
  const spines = [0, 1, 2, 3].map((i) => ({ x: 95 + i * 83, y: 46 }));
  const leaves = rail.map((c, i) => ({ x: 34 + i * 53, y: 168, c }));
  el("text", { x: -92, y: 50, class: "tag" }).textContent = "SPINE";
  el("text", { x: -92, y: 166, class: "tag" }).textContent = "LEAF";
  el("text", { x: -92, y: 178, class: "tag" }).textContent = "1 PER RAIL";
  el("text", { x: -92, y: 247, class: "tag" }).textContent = "NIC PORTS";
  const links = el("g", {}), pulses = el("g", {});
  leaves.forEach((l, li) => spines.forEach((s, si) => {
    const d = `M${l.x},${l.y - 9} C${l.x},${l.y - 60} ${s.x},${s.y + 60} ${s.x},${s.y + 9}`;
    el("path", { d, class: "link" }, links);
    if ((li + si) % 3 === 0) {
      const p = el("path", { d, class: "pulse", stroke: l.c }, pulses);
      p.style.animationDelay = `${-((li * 4 + si) * 0.37) % 3.2}s`;
    }
  }));
  spines.forEach((s) => el("rect", { x: s.x - 26, y: s.y - 9, width: 52, height: 18, rx: 4, class: "sw spine" }));
  leaves.forEach((l) => {
    el("rect", { x: l.x - 20, y: l.y - 9, width: 40, height: 18, rx: 4, class: "sw", stroke: l.c });
    for (let k = 0; k < 4; k++) {
      el("line", { x1: l.x, y1: l.y + 9, x2: l.x - 15 + k * 10, y2: 240, stroke: l.c, "stroke-opacity": 0.35 });
      el("circle", { cx: l.x - 15 + k * 10, cy: 244, r: 3.2, class: "nic", fill: l.c });
    }
  });
  for (let r = 0; r < 4; r++) el("rect", { x: 14 + r * 106, y: 258, width: 94, height: 30, rx: 5, fill: "none", stroke: "rgba(148,163,184,.35)", "stroke-dasharray": "3 3" });
  el("text", { x: -92, y: 277, class: "tag" }).textContent = "RACKS";
})();
