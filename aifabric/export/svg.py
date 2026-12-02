"""Tiered topology diagrams as standalone SVG (one per network)."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Tuple
from xml.sax.saxutils import escape

from ..portmap import nic_slot, node_term

W = 1100
BOX_W, BOX_H = 74, 30
MAX_SHOWN = 10
LABEL_W = 190
RAIL_COLORS = ["#2563eb", "#16a34a", "#d97706", "#dc2626", "#7c3aed", "#0891b2", "#db2777", "#65a30d"]
INK, MUTED, LINE, FILL = "#1f2937", "#6b7280", "#cbd5e1", "#f8fafc"


def _row(n: int, y: int, label: str, prefix: str, colors=None) -> Tuple[List[str], List[Tuple[float, float]]]:
    shown = min(n, MAX_SHOWN)
    gap = 10
    total = shown * BOX_W + (shown - 1) * gap + (60 if n > shown else 0)
    x0 = LABEL_W + (W - LABEL_W - 20 - total) / 2.0
    out, centers = [], []
    out.append('<text x="20" y="%d" font-size="13" font-weight="600" fill="%s">%s</text>' % (
        y + 19, INK, escape(label)))
    out.append('<text x="20" y="%d" font-size="11" fill="%s">x%d</text>' % (y + 34, MUTED, n))
    for i in range(shown):
        idx = i if (n <= shown or i < shown - 2) else n - (shown - i)
        x = x0 + i * (BOX_W + gap) + (60 if n > shown and i >= shown - 2 else 0)
        stroke = colors[idx % len(colors)] if colors else "#475569"
        out.append('<rect x="%.1f" y="%d" width="%d" height="%d" rx="5" fill="%s" stroke="%s" stroke-width="1.5"/>'
                   % (x, y, BOX_W, BOX_H, FILL, stroke))
        out.append('<text x="%.1f" y="%d" font-size="10" text-anchor="middle" fill="%s">%s%d</text>'
                   % (x + BOX_W / 2, y + 19, INK, prefix, idx + 1))
        centers.append((x + BOX_W / 2, y, idx))
    if n > shown:
        xe = x0 + (shown - 2) * (BOX_W + gap) - gap / 2 + 30
        out.append('<text x="%.1f" y="%d" font-size="16" text-anchor="middle" fill="%s">…</text>'
                   % (xe, y + 20, MUTED))
    return out, centers


def _mesh(top, bottom, rail=None, width=0.8) -> List[str]:
    """Full mesh between two rows, or rail wiring when rail=(su_nodes, leaves_per_su, colors)."""
    out = []
    for (x1, y1, i1) in top:
        for (x2, y2, i2) in bottom:
            color = LINE
            if rail:
                su_nodes, lps, colors = rail
                if i2 // su_nodes != i1 // lps:
                    continue
                color = colors[(i1 % lps) % len(colors)] if colors else "#94a3b8"
            out.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="%s" stroke-width="%s" '
                       'stroke-opacity="%s"/>' % (x1, y1 + BOX_H, x2, y2, color, width, 0.55 if rail else 1))
    return out


def network_svg(title: str, tiers: List[Dict[str, Any]], footer: List[str]) -> str:
    """tiers: top-down list of {n, label, prefix, colors?}."""
    y = 60
    body: List[str] = []
    lines: List[str] = []
    prev = None
    for t in tiers:
        rows, centers = _row(t["n"], y, t["label"], t["prefix"], t.get("colors"))
        if prev is not None:
            lines += _mesh(prev, centers, t.get("rail"))
        body += rows
        prev = centers
        y += 95
    h = y + 20 + 16 * len(footer)
    foot = ['<text x="20" y="%d" font-size="11" fill="%s">%s</text>' % (y + 10 + 16 * i, MUTED, escape(f))
            for i, f in enumerate(footer)]
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
            'font-family="Inter, Segoe UI, Helvetica, Arial, sans-serif">'
            '<rect width="100%%" height="100%%" fill="#ffffff"/>'
            '<text x="20" y="32" font-size="18" font-weight="700" fill="%s">%s</text>%s%s%s</svg>') % (
        W, h, W, h, INK, escape(title), "".join(lines), "".join(body), "".join(foot))


PLANE_COLORS = ["#0f766e", "#7c3aed", "#b45309", "#be123c", "#1d4ed8", "#4d7c0f", "#c2410c", "#0e7490"]


def _t(x, y, s, size=11, fill=INK, anchor="start", weight="400"):
    return '<text x="%.1f" y="%.1f" font-size="%s" text-anchor="%s" font-weight="%s" fill="%s">%s</text>' % (
        x, y, size, anchor, weight, fill, escape(str(s)))


def _r(x, y, w, h, fill, stroke, sw=1.2, rx=4, dash=None, op=None):
    return '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="%s" fill="%s" stroke="%s" stroke-width="%s"%s%s/>' % (
        x, y, w, h, rx, fill, stroke, sw, ' stroke-dasharray="%s"' % dash if dash else "",
        ' fill-opacity="%s"' % op if op is not None else "")


def _l(x1, y1, x2, y2, color, w=1.0, op=1.0, dash=None):
    return '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%s" stroke-opacity="%s"%s/>' % (
        x1, y1, x2, y2, color, w, op, ' stroke-dasharray="%s"' % dash if dash else "")


def _pick(n: int, keep: int = 3) -> List[Any]:
    """Indices to draw for n items: all if few, else first keep-1, an ellipsis (None), and the last."""
    if n <= keep:
        return list(range(n))
    return list(range(keep - 1)) + [None, n - 1]


def backend_svg(d: Dict[str, Any]) -> str:
    """Back-end fabric with planes, scalable units and rails in one picture."""
    be = d["networks"]["backend"]
    pl, cl = be["plane"], d["cluster"]
    P, G, S = be["planes"], be["nic_groups"], be["port_split"]
    rails, rpl = be["rails_per_plane"], max(pl["rails_per_leaf"], 1)
    nic = be["nic"]
    n_nics, ppc = int(nic["count"]), int(nic.get("ports_per_cage", 1))
    gpn, npr = cl["gpus_per_node"], cl["nodes_per_rack"]
    term = node_term(d)
    num_su, su_nodes = max(pl["num_su"], 1), pl["su_nodes"]
    slots_t = [nic_slot(i, nic, gpn, G) for i in range(n_nics)]
    lps = max(int(math.ceil(pl["leaves"] / float(num_su))), 1)            # leaves per plane per SU
    nl = [l for l in be["links"] if l["tier"] == "nic-leaf"][0]
    sh = nl.get("shuffle")
    pc = [PLANE_COLORS[p % len(PLANE_COLORS)] for p in range(P)]
    rc = RAIL_COLORS
    Wd = 1400
    out: List[str] = []

    # ---------------------------------------------------------------- title
    title = "Back-end scale-out fabric — %s" % d["summary"]["platform"]
    out.append(_t(20, 30, title, 18, weight="700"))
    out.append(_t(20, 50, "%d plane(s) · %d-tier · %d SU(s) of %s racks · %d rails per plane · %s" % (
        P, pl["tiers"], num_su, ("%g" % (su_nodes / float(npr))), rails, be["plane_desc"]), 12, MUTED))

    # ---------------------------------------------------------------- plane bands (spine tier)
    y_band = 68
    band_h = 0
    band_x: List[Tuple[float, float]] = []
    if pl["tiers"] >= 2:
        band_h = 104 if pl["tiers"] == 3 else 78
        gap = 12
        bw = (Wd - 40 - gap * (P - 1)) / float(P)
        for p in range(P):
            x = 20 + p * (bw + gap)
            band_x.append((x, bw))
            out.append(_r(x, y_band, bw, band_h, pc[p], pc[p], 1.5, 8, op=0.07))
            out.append(_t(x + 10, y_band + 18, "Plane %d" % (p + 1), 13, pc[p], weight="700"))
            yy = y_band + 28
            if pl["tiers"] == 3:
                out += _mini_row(x + 10, yy, bw - 20, pl["superspines"], "SS", pc[p])
                out.append(_t(x + bw - 8, yy - 3, "%d super-spines" % pl["superspines"], 9, MUTED, "end"))
                yy += 26
            out += _mini_row(x + 10, yy, bw - 20, pl["spines"], "S", pc[p])
            yy += 30
            sp_lbl = "%d spines" % pl["spines"] if pl["tiers"] == 2 else "%d pods x %d spines" % (
                pl["pods"], pl["spines"] // max(pl["pods"], 1))
            out.append(_t(x + 10, yy, "%s · %s" % (sp_lbl, pl["spine_model"]), 10, INK))
    else:
        out.append(_t(20, y_band + 14, "Single-switch plane: every plane is one %s, no spine tier." % pl["leaf_model"],
                      12, MUTED))
        band_h = 22

    # ---------------------------------------------------------------- SU blocks
    y_su = y_band + band_h + 84
    sus = _pick(num_su, 3)
    ell_w = 54
    n_real = len([s for s in sus if s is not None])
    gap = 16
    su_w = (Wd - 40 - gap * (len(sus) - 1) - (ell_w if None in sus else 0)) / float(n_real)
    row_h = 22
    shown_l = _pick(lps, 12) if lps > 12 else list(range(lps))
    hdr = 40
    leaf_y0 = y_su + hdr
    sh_y = leaf_y0 + P * row_h + 10
    rack_y = sh_y + (34 if sh else 6)
    su_h = rack_y - y_su + 58
    x = 20.0
    anchors: List[Tuple[float, float, int]] = []
    for s in sus:
        if s is None:
            out.append(_t(x + ell_w / 2, y_su + su_h / 2, "…", 26, MUTED, "middle"))
            out.append(_t(x + ell_w / 2, y_su + su_h / 2 + 20, "%d more" % (num_su - n_real), 9, MUTED, "middle"))
            x += ell_w + gap
            continue
        n_s = min(su_nodes, cl["nodes"] - s * su_nodes)
        racks_s = int(math.ceil(n_s / float(npr)))
        out.append(_r(x, y_su, su_w, su_h, "#f8fafc", "#94a3b8", 1.2, 8))
        lbl = "SU %d" % (s + 1) if num_su > 1 else "Whole cluster (one SU)"
        out.append(_t(x + 10, y_su + 18, lbl, 13, weight="700"))
        out.append(_t(x + 10, y_su + 32, "%d rack%s · %d %ss · %d GPUs · %d leaves" % (
            racks_s, "" if racks_s == 1 else "s", n_s, term, n_s * gpn, lps * P), 10, MUTED))
        lx0, lw_all = x + 40, su_w - 50
        n_box = len(shown_l)
        bwid = min(70.0, (lw_all - 4 * (n_box - 1)) / float(n_box))
        for p in range(P):
            yy = leaf_y0 + p * row_h
            out.append(_t(x + 10, yy + 12, "P%d" % (p + 1), 10, pc[p], weight="700"))
            for k, li in enumerate(shown_l):
                bx = lx0 + k * (bwid + 4)
                if li is None:
                    out.append(_t(bx + bwid / 2, yy + 12, "…", 11, MUTED, "middle"))
                    continue
                r0 = li * rpl
                col = rc[r0 % len(rc)] if rpl == 1 and be["plane"].get("rails_per_leaf", 1) == 1 else "#475569"
                out.append(_r(bx, yy, bwid, 16, "#ffffff", col, 1.6, 3))
                txt = ("R%d" % (r0 + 1)) if rpl == 1 else ("R%d-%d" % (r0 + 1, r0 + rpl))
                if bwid >= 22:
                    out.append(_t(bx + bwid / 2, yy + 12, txt, 9, col, "middle", "600"))
            anchors.append((x + 40 + (p + 0.5) * lw_all / P, y_su, p))
        if sh:
            out.append(_r(lx0, sh_y, lw_all, 24, "#fff7ed", "#c2410c", 1, 4, dash="4 3"))
            per_su = n_s * (sh["count"] // max(cl["nodes"], 1))
            kind = "shuffler trunks" if sh.get("form") == "trunk" else "shuffle cassettes"
            out.append(_t(lx0 + lw_all / 2, sh_y + 16, "%d %s %s · 1 rail of %d %ss -> %d planes" % (
                per_su, kind, sh["size"], sh["group_nodes"], term.split()[-1], sh["sw_conns"]), 10, "#9a3412", "middle"))
        # racks: rail-coloured cages per node
        nr = min(racks_s, 16)
        rw = min(26.0, (lw_all - 3 * (nr - 1)) / float(max(nr, 1)))
        for k in range(nr):
            rx = lx0 + k * (rw + 3)
            out.append(_r(rx, rack_y, rw, 30, "#e5e7eb", "#6b7280", 1, 2))
            cages = n_nics // ppc
            for c in range(min(cages, 8)):
                cy = rack_y + 4 + c * (22.0 / min(cages, 8))
                for k in range(ppc):                       # one stripe per cage port, coloured by its rail
                    sw_ = (rw - 6) / float(ppc)
                    out.append(_r(rx + 3 + k * sw_, cy, sw_, max(2.0, 22.0 / min(cages, 8) - 1),
                                  rc[slots_t[c * ppc + k]["rail"] % len(rc)], "none", 0, 1))
        if racks_s > nr:
            out.append(_t(lx0 + nr * (rw + 3) + 4, rack_y + 19, "+%d" % (racks_s - nr), 10, MUTED))
        out.append(_t(lx0, rack_y + 46, "Compute racks (%d %ss/rack); bars = NIC cages, coloured by rail" % (npr, term),
                      9, MUTED))
        x += su_w + gap

    # spine links: each SU's plane row -> that plane's band
    if band_x:
        for (ax, ay, p) in anchors:
            bx, bw = band_x[p]
            out.insert(1, '<path d="M %.1f %.1f C %.1f %.1f, %.1f %.1f, %.1f %.1f" fill="none" stroke="%s" '
                          'stroke-width="1.6" stroke-opacity="0.55"/>' % (
                              ax, ay, ax, ay - 45, bx + bw / 2, y_band + band_h + 45, bx + bw / 2,
                              y_band + band_h, pc[p]))
        lk = pl.get("links_per_leaf_spine", 1)
        up = "%d x %dG per leaf, %d link%s to every spine of its plane" % (
            pl["up_per_leaf"], pl["up_speed"], lk, "" if lk == 1 else "s") if pl["tiers"] == 2 else \
            "%d x %dG per leaf to the spines of its pod" % (pl["up_per_leaf"], pl["up_speed"])
        cap = "Leaf uplinks: " + up + " — a leaf connects only to spines of its own plane"
        cy = y_band + band_h + 42
        out.append(_r(Wd / 2 - len(cap) * 3.1, cy - 13, len(cap) * 6.2, 19, "#ffffff", "#e2e8f0", 1, 9))
        out.append(_t(Wd / 2, cy, cap, 11, INK, "middle"))

    # ---------------------------------------------------------------- node wiring detail
    y_det = y_su + su_h + 30
    rows = n_nics
    rh = 22 if rows <= 8 else 15
    det_h = 50 + rows * rh + 20
    det_h = max(det_h, 44 + (8 if sh else 7) * 30 + 30)     # room for the legend panel
    out.append(_r(20, y_det, 760, det_h, "#ffffff", "#94a3b8", 1, 8))
    out.append(_t(34, y_det + 22, "One %s: GPU → NIC → cage / rail → plane legs" % term, 13, weight="700"))
    y0 = y_det + 40
    xs_gpu, xs_nic, xs_cage, xs_sh, xs_pl = 34, 130, 300, 440, 640
    npg = max(n_nics // gpn, 1)
    slots = [nic_slot(i, nic, gpn, G) for i in range(n_nics)]
    order = sorted(range(n_nics), key=lambda i: slots[i]["nic"])      # NIC rows in GPU order (adjacent NICs)
    row_of = {i: k for k, i in enumerate(order)}
    n_cage = max(n_nics // ppc, 1)
    cage_h = rows * rh / float(n_cage)
    cage_y = [y0 + (c + 0.5) * cage_h for c in range(n_cage)]
    gh = min(npg * rh - 4, 34)
    gpu_y = [y0 + (g + 0.5) * rows * rh / float(gpn) for g in range(gpn)]
    plane_y = [y0 + (p + 0.5) * (rows * rh / float(P)) for p in range(P)]
    if sh:
        out.append(_r(xs_sh, y0 - 4, 100, rows * rh + 8, "#fff7ed", "#c2410c", 1, 4, dash="4 3"))
        out.append(_t(xs_sh + 50, y0 + rows * rh + 16, "%s %s" % (
            "trunk" if sh.get("form") == "trunk" else "cassette", sh["size"]), 9, "#9a3412", "middle"))
    for i in range(n_nics):
        x = slots[i]
        g, r, c, k = x["group"], x["rail"], x["cage"], x["port"]
        ny = y0 + row_of[i] * rh
        col = rc[r % len(rc)]
        cy = cage_y[c] + (k - (ppc - 1) / 2.0) * min(8.0, cage_h / (ppc + 1))   # this port's spot on its cage
        out.append(_l(xs_gpu + 64, gpu_y[x["gpu"]], xs_nic, ny + rh / 2, "#475569", 1.1, 0.8))
        out.append(_l(xs_nic + 120, ny + rh / 2, xs_cage, cy, col, 1.4))
        out.append(_r(xs_nic, ny + 2, 120, rh - 4, "#ffffff", col, 1.6, 3))
        out.append(_t(xs_nic + 60, ny + rh / 2 + 4, "NIC%d -> %s · R%d" % (
            x["nic"] + 1, ("OSFP%d/%d" % (c + 1, k + 1)) if ppc > 1 else "cage %d" % (c + 1), r + 1),
            9, INK, "middle"))
        for leg in range(S):
            p = g * S + leg
            yl = cy + (leg - (S - 1) / 2.0) * 2
            out.append(_l(xs_cage + 110, yl, xs_pl, plane_y[p], pc[p], 1.3, 0.75))
    for c in range(n_cage):
        cs = [slots[c * ppc + k] for k in range(ppc)]
        grps = sorted({x["group"] for x in cs})
        col = pc[grps[0] * S] if len(grps) == 1 else rc[cs[0]["rail"] % len(rc)]
        hh = min(cage_h - 6, 40)
        out.append(_r(xs_cage, cage_y[c] - hh / 2, 110, hh, col, col, 1.2, 4, op=0.12))
        if len(grps) == 1 and ppc > 1:                    # whole cage feeds one plane group
            p0 = grps[0] * S
            pl_txt = "P%d" % (p0 + 1) if S == 1 else "P%d-%d" % (p0 + 1, p0 + S)
            lbl = "OSFP%d -> %s" % (c + 1, pl_txt)
        elif ppc > 1:
            lbl = "OSFP%d · Rail %d" % (c + 1, cs[0]["rail"] + 1)
        else:
            lbl = "Rail %d" % (cs[0]["rail"] + 1)
        out.append(_t(xs_cage + 55, cage_y[c] + 4, lbl, 10, col, "middle", "700"))
    for g in range(gpn):
        out.append(_r(xs_gpu, gpu_y[g] - gh / 2, 64, gh, "#f1f5f9", "#475569", 1, 4))
        out.append(_t(xs_gpu + 32, gpu_y[g] + 4, "GPU%d" % (g + 1), 10, INK, "middle", "600"))
    if nic.get("cage_map") == "paired" and ppc > 1:
        out.append(_t(34, y0 + rows * rh + 34, "Each GPU's %d NICs land in %d different cages (fault tolerance); each cage serves one plane "
                      "group, so every GPU reaches every plane." % (npg, npg),
                      9, MUTED))
    for p in range(P):
        out.append(_r(xs_pl, plane_y[p] - 9, 110, 18, pc[p], pc[p], 1, 9, op=0.15))
        out.append(_t(xs_pl + 55, plane_y[p] + 4, "Plane %d · %dG" % (p + 1, be["endpoint_speed"]), 10, pc[p],
                      "middle", "700"))

    # ---------------------------------------------------------------- legend / numbers
    lx = 800
    out.append(_r(lx, y_det, Wd - 20 - lx, det_h, "#ffffff", "#94a3b8", 1, 8))
    out.append(_t(lx + 14, y_det + 22, "How to read it", 13, weight="700"))
    facts = [
        "Plane = colour. %d planes = %d NIC port group(s) x %d leg(s) per port at %dG." % (
            P, G, S, be["endpoint_speed"]),
        "Rail = leaf outline colour = NIC port position, the same on every %s." % term,
        "Rail-k port of every %s in an SU lands on that SU's rail-k leaf of each plane it serves." % term,
        "SU = %d %ss (%g racks): %d leaves per plane, %d per SU." % (
            su_nodes, term, su_nodes / float(npr), lps, lps * P),
        "Per plane: %d leaves + %d spines%s (%s)." % (
            pl["leaves"], pl["spines"], (" + %d super-spines" % pl["superspines"]) if pl["superspines"] else "",
            pl["leaf_model"]),
        "Cluster: %d SUs, %d leaves + %d spines%s in total." % (
            num_su, pl["leaves"] * P, pl["spines"] * P,
            (" + %d super-spines" % (pl["superspines"] * P)) if pl["superspines"] else ""),
        "Leaf downlinks used %d of %d per leaf; oversubscription %s:1." % (
            max(pl["leaf_down_links"]) if pl["leaf_down_links"] else 0,
            pl["leaf_down_ports"] * nl["b"]["split"], pl["achieved_oversub"] or "n/a"),
    ]
    if sh:
        facts.append("Shuffle %s: legs of %d %ss' same rail merge per plane (%d %s in total)." % (
            sh["size"], sh["group_nodes"], term, sh["count"], "trunks" if sh.get("form") == "trunk" else "cassettes"))
    for i, f in enumerate(facts):
        out += _wrap(lx + 14, y_det + 44 + i * 30, f, 70)
    yy = y_det + 44 + len(facts) * 30 + 4
    for r in range(min(rails, 8)):
        out.append(_r(lx + 14 + r * 66, yy, 14, 12, "#ffffff", rc[r % len(rc)], 2, 2))
        out.append(_t(lx + 32 + r * 66, yy + 10, "Rail %d" % (r + 1), 9))
    h = y_det + max(det_h, yy - y_det + 24) + 20
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
            'font-family="Inter, Segoe UI, Helvetica, Arial, sans-serif"><rect width="100%%" height="100%%" '
            'fill="#ffffff"/>%s</svg>') % (Wd, h, Wd, h, "".join(out))


def _wrap(x, y, s, n):
    words, lines, cur = s.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > n:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    lines.append(cur)
    return [_t(x, y + i * 13, ln, 10) for i, ln in enumerate(lines[:2])]


def _mini_row(x, y, w, n, prefix, color):
    """A row of small switch boxes: first few, an ellipsis, the last."""
    idx = _pick(n, 6) if n > 6 else list(range(n))
    k = len(idx)
    bw = min(34.0, (w - 3 * (k - 1)) / float(max(k, 1)))
    out = []
    for i, v in enumerate(idx):
        bx = x + i * (bw + 3)
        if v is None:
            out.append(_t(bx + bw / 2, y + 13, "…", 11, MUTED, "middle"))
            continue
        out.append(_r(bx, y, bw, 18, "#ffffff", color, 1.2, 3))
        if bw >= 24:
            out.append(_t(bx + bw / 2, y + 13, "%s%d" % (prefix, v + 1), 8, color, "middle"))
    return out


def ethernet_svg(d: Dict[str, Any], name: str, title: str) -> str:
    n = d["networks"][name]
    tiers = []
    if n.get("superspines"):
        tiers.append({"n": n["superspines"], "label": "Super-spine (%s)" % n["spine_model"], "prefix": "SS"})
    if n.get("spines"):
        tiers.append({"n": n["spines"], "label": "Spine (%s)" % n["spine_model"], "prefix": "S"})
    tiers.append({"n": n["leaves"] + n.get("border_leaves", 0),
                  "label": "Leaf + border (%s)" % n["leaf_model"], "prefix": "L"})
    eps = sum(c["count"] for c in n["classes"])
    tiers.append({"n": eps, "label": "Endpoints", "prefix": "E"})
    foot = ["; ".join("%s: %d x %dx%dG" % (c["name"], c["count"], c["ports"], c["speed"]) for c in n["classes"])]
    return network_svg(title, tiers, foot)


def oob_svg(d: Dict[str, Any]) -> str:
    o = d["networks"]["oob"]
    if o.get("scheme") == "tiered":
        tiers = [{"n": o["cores"], "label": "OOB core", "prefix": "C"},
                 {"n": o["aggs"], "label": "OOB aggregation", "prefix": "A"},
                 {"n": o["leaves"] + o["compute_access"], "label": "OOB access (network + compute racks)",
                  "prefix": "M"}]
    else:
        tiers = [{"n": o["aggs"], "label": "OOB aggregation", "prefix": "A"},
                 {"n": o["leaves"], "label": "OOB leaf (1G)", "prefix": "M"}]
    return network_svg("Out-of-band management", tiers, ["%d 1G management ports in total." % o["ports"]])


def inband_svg(d: Dict[str, Any]) -> str:
    x = d["networks"]["inband"]
    tiers = [{"n": x["cores"], "label": "In-band core", "prefix": "C"},
             {"n": x["aggs"], "label": "In-band aggregation", "prefix": "A"},
             {"n": x["access"], "label": "In-band access", "prefix": "I"}]
    return network_svg("In-band management", tiers, ["%d in-band node ports." % x["ports"]])


def floorplan_svg(d: Dict[str, Any], max_rows: int = 40) -> str:
    lo = d["layout"]
    cell, gap_y, left = 14, 10, 150
    rows = sorted({r["row"] for r in lo["racks"]} | {r["row"] for r in lo["compute_rack_positions"]})
    shown = rows[:max_rows]
    racks = [dict(r, kind="compute") for r in lo["compute_rack_positions"]] + lo["racks"]
    ppm = cell / float(lo["options"]["rack_width_m"])          # pixels per metre: a network rack = one cell
    max_x = max(r.get("x_m", (r["slot"] - 1) * 0.6) + r.get("w_m", 0.6) for r in racks)
    w = max(int(left + max_x * ppm + 40), 760)
    h = 70 + len(shown) * (cell + gap_y) + 60
    col = {"compute": ("#e5e7eb", "#9ca3af"), "patch": ("#ccfbf1", "#0f766e"), "leaf": ("#ede9fe", "#6d28d9"),
           "core": ("#ffedd5", "#c2410c")}
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
           'font-family="Inter, Segoe UI, Helvetica, Arial, sans-serif"><rect width="100%%" height="100%%" fill="#fff"/>'
           % (w, h, w, h),
           '<text x="20" y="30" font-size="18" font-weight="700" fill="%s">Data hall layout (top view)</text>' % INK]
    by_row = {}
    for r in racks:
        by_row.setdefault(r["row"], []).append(r)
    info = {r["row"]: r for r in lo["rows"]}
    for i, rw in enumerate(shown):
        y = 55 + i * (cell + gap_y)
        meta = info.get(rw, {})
        label = "Row %d%s" % (rw, (" · SU %s" % meta["su"]) if meta.get("su") else (" · core" if meta.get("kind") == "core" else ""))
        out.append('<text x="20" y="%d" font-size="11" fill="%s">%s</text>' % (y + 11, MUTED, escape(label)))
        for r in by_row.get(rw, []):
            fill, stroke = col[r["kind"]]
            out.append('<rect x="%d" y="%d" width="%d" height="%d" rx="2" fill="%s" stroke="%s" stroke-width="1"/>'
                       % (left + r["x_m"] * ppm, y, r["w_m"] * ppm - 2, cell, fill, stroke))
    y = 55 + len(shown) * (cell + gap_y) + 12
    lx = 20
    for k, lab in (("compute", "Compute rack"), ("patch", "Shuffle / patch rack"), ("leaf", "SU leaf rack"),
                   ("core", "Core rack (spines, shared)")):
        fill, stroke = col[k]
        out.append('<rect x="%d" y="%d" width="12" height="12" rx="2" fill="%s" stroke="%s"/>' % (lx, y, fill, stroke))
        out.append('<text x="%d" y="%d" font-size="11" fill="%s">%s</text>' % (lx + 18, y + 10, INK, lab))
        lx += 180
    more = " — first %d of %d rows shown" % (max_rows, len(rows)) if len(rows) > max_rows else ""
    out.append('<text x="20" y="%d" font-size="11" fill="%s">Hall about %g m x %g m%s</text>' % (
        y + 34, MUTED, lo["hall_m"][0], lo["hall_m"][1], more))
    out.append("</svg>")
    return "".join(out)


def all_svgs(d: Dict[str, Any]) -> Dict[str, str]:
    out = {}
    if d.get("layout") and "options" in d["layout"]:
        out["floorplan"] = floorplan_svg(d)
    nets = d["networks"]
    if nets["backend"].get("enabled"):
        out["backend"] = backend_svg(d)
    if nets["frontend"].get("enabled"):
        out["frontend"] = ethernet_svg(d, "frontend", "Front-end / converged storage fabric")
    if nets["storage"].get("enabled") and nets["storage"].get("mode") == "dedicated":
        out["storage"] = ethernet_svg(d, "storage", "Dedicated storage fabric")
    if nets["oob"].get("enabled"):
        out["oob"] = oob_svg(d)
    if (nets.get("inband") or {}).get("enabled"):
        out["inband"] = inband_svg(d)
    return out
