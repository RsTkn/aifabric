"""Tiered topology diagrams as standalone SVG (one per network)."""
from __future__ import annotations

import math
import re
from collections import OrderedDict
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


PLANE_COLORS = ["#0f766e", "#7c3aed", "#b45309", "#be123c", "#1d4ed8", "#4d7c0f", "#c2410c", "#0e7490",
                "#a21caf", "#475569", "#15803d", "#9f1239"]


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
        done = _spines_done(d)                     # later single-phase view: spines already built on Day-1
        for p in range(P):
            x = 20 + p * (bw + gap)
            band_x.append((x, bw))
            band_start = len(out)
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
            if bw >= 190:
                out.append(_t(x + bw / 2, yy, "%s · %s" % (sp_lbl, pl["spine_model"]), 10, INK, "middle"))
            else:                                  # narrow band (many planes): count only; the model is in "How to read it"
                out.append(_t(x + bw / 2, yy, sp_lbl, 9, INK, "middle"))
            if done:
                out.insert(band_start, '<g opacity="0.3">')
                out.append("</g>")
                out.append(_t(x + bw - 10, y_band + 18, "installed on Day-1", 10, MUTED, "end", "700"))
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
        su_start, anchor_start = len(out), len(anchors)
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
            if sh.get("form") == "box":
                per_su = int(math.ceil(n_s / float(sh["group_nodes"]))) * sh["nics_per_node"]
                lbl = ("%d MMC-16 shuffler boxes (%d %s cassettes, %d per box) · each cassette: 1 rail of %d %ss "
                       "(4 Y cables) -> %d leaf ports (one per plane)" % (
                           int(math.ceil(per_su / float(sh.get("per_box") or 1))), per_su, sh["size"],
                           sh.get("per_box") or 1, sh["group_nodes"], term.split()[-1], sh["sw_conns"]))
            elif sh.get("form") == "ydirect":
                per_su = int(math.ceil(n_s / 2.0)) * sh["nics_per_node"]
                lbl = "%d MMC-16 to 2x MPO-8 Y cables · 1 rail of 2 %ss -> 1 leaf port" % (per_su, term.split()[-1])
            else:
                per_su = n_s * (sh["count"] // max(cl["nodes"], 1))
                kind = "shuffler trunks" if sh.get("form") == "trunk" else "shuffle cassettes"
                lbl = "%d %s %s · 1 rail of %d %ss -> %d planes" % (
                    per_su, kind, sh["size"], sh["group_nodes"], term.split()[-1], sh["sw_conns"])
            out.append(_t(lx0 + lw_all / 2, sh_y + 16, lbl, 10, "#9a3412", "middle"))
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
        view = d.get("view")
        if view:                                   # phase view: fade what is not in it
            dep_n = max(0, min(n_s, view["nodes_cum"] - s * su_nodes))
            dep_r = int(math.ceil(dep_n / float(npr)))
            only = view.get("mode") == "only"
            pre_n = max(0, min(n_s, view.get("nodes_from", 0) - s * su_nodes)) if only else 0
            pre_r = pre_n // npr                   # racks finished before this phase (a part-filled rack is in it)
            if not dep_n or pre_n >= n_s:
                del anchors[anchor_start:]             # no spine links drawn to an SU outside the view
                out.insert(su_start, '<g opacity="0.28">')
                out.append('</g>')
                out.append(_t(x + su_w - 10, y_su + 18, "earlier phase" if dep_n else "later phase",
                              11, MUTED, "end", "700"))
            else:
                if dep_r < racks_s:
                    shown_dep = min(dep_r, nr)
                    ox = lx0 + shown_dep * (rw + 3) - 1.5
                    out.append(_r(ox, rack_y - 2, lx0 + lw_all - ox, 34, "#ffffff", "none", 0, 2, op=0.72))
                if pre_r:
                    ex = lx0 + min(pre_r, nr) * (rw + 3) - 1.5
                    out.append(_r(lx0 - 1.5, rack_y - 2, ex - lx0 + 1.5, 34, "#ffffff", "none", 0, 2, op=0.72))
                if only:
                    txt = "%s: rack%s %s of %d" % (
                        view["name"], "" if dep_r - pre_r == 1 else "s",
                        str(dep_r) if dep_r - pre_r == 1 else "%d-%d" % (pre_r + 1, dep_r), racks_s)
                else:
                    txt = "%s: %d of %d rack%s" % (view["name"] if view["phase"] == 1 else "built", dep_r,
                                                   racks_s, "" if racks_s == 1 else "s")
                out.append(_t(x + su_w - 10, y_su + 18, txt, 11, "#15803d", "end", "700"))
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
    pn = int(nic.get("ports_per_nic", 1))
    multi = pn > 1 and pn == ppc and n_nics % pn == 0      # one multi-port NIC per cage (ConnectX-8 / -9)
    if multi:
        short = str(nic.get("model", "NIC")).split(" SuperNIC")[0].split(" (")[0]
        out[[i for i, s in enumerate(out) if "GPU → NIC → cage" in s][0]] = _t(
            34, y_det + 22, "One %s: GPU → %s (1 per GPU, %d ports) → plane legs" % (term, short, pn), 13, weight="700")
        for j in range(n_nics // pn):
            ports = list(range(j * pn, (j + 1) * pn))
            s0 = slots[ports[0]]
            top, bot = y0 + j * pn * rh + 2, y0 + (j + 1) * pn * rh - 2
            out.append(_l(xs_gpu + 64, gpu_y[s0["gpu"]], xs_nic, (top + bot) / 2, "#475569", 1.1, 0.8))
            out.append(_r(xs_nic, top, 150, bot - top, "#f8fafc", rc[s0["rail"] % len(rc)], 1.6, 4))
            out.append(_t(xs_nic + 75, (top + bot) / 2 - 2, "%s #%d" % (short, j + 1), 10, INK, "middle", "700"))
            out.append(_t(xs_nic + 75, (top + bot) / 2 + 10, "OSFP%d · %d x %dG" % (j + 1, pn, nic["speed"]),
                          9, MUTED, "middle"))
            for k, i in enumerate(ports):
                x = slots[i]
                g, r = x["group"], x["rail"]
                ny = y0 + i * rh
                py = ny + rh / 2
                out.append(_l(xs_nic + 150, py, xs_cage, py, rc[r % len(rc)], 1.4))
                out.append(_r(xs_cage, ny + 2, 110, rh - 4, "#ffffff", rc[r % len(rc)], 1.6, 3))
                p0 = g * S
                pl_txt = "P%d" % (p0 + 1) if S == 1 else "P%d-%d" % (p0 + 1, p0 + S)
                out.append(_t(xs_cage + 55, py + 4, "Port %d · R%d → %s" % (k + 1, r + 1, pl_txt), 9, INK, "middle"))
                for leg in range(S):
                    p = p0 + leg
                    out.append(_l(xs_cage + 110, py + (leg - (S - 1) / 2.0) * 2, xs_pl, plane_y[p], pc[p], 1.3, 0.75))
        out.append(_t(34, y0 + rows * rh + 34, "1 x %s per GPU: port 1 -> plane group A, port 2 -> plane group B; "
                      "both ports are that GPU's rail, so every GPU reaches every plane." % short, 9, MUTED))
    for i in ([] if multi else range(n_nics)):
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
    for c in ([] if multi else range(n_cage)):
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
        ("Rail = leaf outline colour = GPU position (both ports of its %s), the same on every %s." % (short, term))
        if multi else "Rail = leaf outline colour = NIC port position, the same on every %s." % term,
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
    x += (w - (k * bw + 3 * (k - 1))) / 2.0           # centre the row in its band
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


PORT_A, PORT_B, SPINE_C, SVC_C = "#2563eb", "#d97706", "#475569", "#7c3aed"


def _gs(speed: int) -> str:
    return "%gT" % (speed / 1000.0) if speed >= 1000 else "%dG" % speed


def frontend_svg(d: Dict[str, Any], title: str) -> str:
    """Front-end fabric: spines, dual-homed leaf pairs, and compute racks as endpoints.
    Each rack's node port 1 goes to leaf A and port 2 to leaf B of its leaf pair."""
    n = d["networks"]["frontend"]
    lg = n.get("leaf_groups")
    if not lg:
        return ethernet_svg(d, "frontend", title)
    cl = d["cluster"]
    term = node_term(d)
    dual = lg["group_size"] == 2
    groups = lg["groups"]
    comp = n["classes"][0]
    svc = n.get("service_leaf_groups") or {}
    border = int(n.get("border_leaves") or 0)

    # ---- leaf-layer items: compute groups (first, ..., last) + border + service pairs
    items: List[Dict[str, Any]] = []
    # with leaves per back-end SU, one item per SU (its leaf pairs side by side, its racks below); else per pair
    su_mode = n.get("leaf_scope") == "su" and all(g.get("su") for g in groups)
    units: List[List[int]] = []
    for gi, g in enumerate(groups):
        if su_mode and units and groups[units[-1][0]]["su"] == g["su"]:
            units[-1].append(gi)
        else:
            units.append([gi])
    pp = n.get("pod_plan") or []
    # compute groups fill the compute pods in order (leaf index -> pod)
    starts, acc = [], 0
    for g in groups:
        starts.append(acc)
        acc += g["leaves"]
    ends, acc = [], 0
    for pd in pp:
        acc += pd["roles"].get("compute", 0)
        ends.append((acc, pd["pod"]))

    def pod_of_leaf(i):
        return next((pn for e, pn in ends if i < e), pp[-1]["pod"])

    def unit_item(ui):
        gs = [groups[i] for i in units[ui]]
        rs: List[Dict[str, Any]] = []
        for k_, g in enumerate(gs):
            for rk in g["racks"]:
                if rs and rs[-1]["rack"] == rk["rack"]:
                    rs[-1]["nodes"] += rk["nodes"]
                    rs[-1]["pairs"].append(k_)
                else:
                    rs.append({"rack": rk["rack"], "nodes": rk["nodes"], "pairs": [k_]})
        nr = len(rs)
        return {"kind": "compute", "g": gs[0], "gs": gs, "gis": units[ui], "racks": rs, "su": gs[0].get("su")
                if su_mode else None, "w": max(200, min(nr, 8) * 50 + 40, len(gs) * 180)}

    def pod_item(q, uis):
        # a compute pod drawn compactly: its first and last leaf pair, the pair count, one endpoint box for all
        # its racks, and the pod's uplinks to its spines
        gis = [gi for u in uis for gi in units[u]]
        gs_all = [groups[i] for i in gis]
        shown_ = [gis[0], gis[-1]] if len(gis) > 1 else gis[:1]
        rk_ = []
        for g in gs_all:
            for r in g["racks"]:
                if not rk_ or rk_[-1] != r["rack"]:
                    rk_.append(r["rack"])
        sus_ = sorted({g["su"] for g in gs_all if g.get("su")})
        ps = {"pod": q, "pairs": len(gs_all), "leaves": sum(g["leaves"] for g in gs_all),
              "nodes": sum(g["nodes"] for g in gs_all), "racks": rk_, "sus": sus_,
              "links_max": max(g["links_per_leaf"] for g in gs_all),
              "uplinks": sum(int(g.get("uplinks") or 0) * g["leaves"] for g in gs_all),
              "up_speed": gs_all[0].get("up_speed"),
              "others": {}}
        for g in gs_all:
            for k_, v_ in (g.get("others") or {}).items():
                ps["others"][k_] = ps["others"].get(k_, 0) + v_
        return {"kind": "compute", "g": groups[gis[0]], "gs": [groups[i] for i in shown_], "gis": gis,
                "racks": [], "su": None, "podsum": ps, "w": 440}

    def gap_item(uis, more, what, pod=None):
        it = {"kind": "gap", "w": 70, "more": more, "what": what, "hidden": [gi for u in uis for gi in units[u]]}
        if pod is not None:
            it["pod"] = it["in_pod"] = pod
        return it
    # several compute pods: the leaf layer is drawn pod by pod (first, second, ..., last pod), each pod with its
    # first and last SU (or leaf pair) inside a pod frame, so pod boundaries show at the SU / rack level too
    pod_units: "OrderedDict[int, List[int]]" = OrderedDict()
    if len([pd for pd in pp if pd["kind"] == "compute"]) > 1:
        for ui, u in enumerate(units):
            pod_units.setdefault(pod_of_leaf(starts[u[0]]), []).append(ui)
    pod_frames = len(pod_units) > 1
    unit_word = "SUs" if su_mode else ("leaf pairs" if dual else "leaves")
    if pod_frames:
        pk = list(pod_units)
        pick_p = _pick(len(pk), 3)
        shown_p = [q for q in pick_p if q is not None]
        for pi in pick_p:
            if pi is None:
                hid = [ui for q in pk[shown_p[-2] + 1:shown_p[-1]] for ui in pod_units[q]]
                items.append(gap_item(hid, len(pk) - len(shown_p), "pods"))
                continue
            items.append(pod_item(pk[pi], pod_units[pk[pi]]))
    else:
        pick_u = _pick(len(units), 3 if su_mode else 4)
        shown_u = [u for u in pick_u if u is not None]
        for ui in pick_u:
            if ui is None:
                items.append(gap_item(range(shown_u[-2] + 1, shown_u[-1]), len(units) - len(shown_u),
                                      "SUs" if su_mode else ""))
                continue
            items.append(unit_item(ui))
    storage = [c for c in n["classes"][1:] if "storage" in c["name"].lower()]
    other = [c for c in n["classes"][1:] if c not in storage]
    def pairs_of(kind_, name_, k_, eps_):
        # several leaf pairs of one service / border role: one box per pair (at most 4 drawn), endpoints spread
        np_ = max(k_ // 2, 1) if dual else k_
        if np_ < 2:
            return None
        tot_ = sum(int(c["count"]) for c in eps_)
        tag = {"storage": "ST", "control": "CT"}.get(name_, "BD" if kind_ == "border" else name_[:2].upper())
        shown_ = list(range(np_)) if np_ <= 4 else [0, 1, np_ - 1]
        return [{"name": "%s-LP%02d" % (tag, i + 1),
                 "label": ("%d %s" % (tot_ // np_ + (1 if i < tot_ % np_ else 0), "nodes")) if tot_ else ""}
                for i in shown_], np_
    for name, k in svc.items():
        eps = storage if name == "storage" else other
        pp_ = pairs_of("service", name, k, eps)
        items.append({"kind": "service", "name": name, "leaves": k, "w": 170 if not pp_ else 170 * len(pp_[0]) + 20,
                      "pairs": pp_,
                      "eps": ", ".join("%d %s" % (c["count"], c["name"].lower()) for c in eps) or name})
    if border:
        pp_ = pairs_of("border", "border", border, [])
        items.append({"kind": "border", "leaves": border, "w": 170 if not pp_ else 170 * len(pp_[0]) + 20,
                      "pairs": pp_})
    gap = 34 if pod_frames else 18      # room between pod frames
    pod_racks: Dict[int, List[str]] = {}
    pod_sus: Dict[int, List[int]] = {}
    if pp:
        # service / border pairs sit in the services pod
        for gi_, g_ in enumerate(groups):
            pn_ = pod_of_leaf(starts[gi_])
            for rk_ in g_["racks"]:
                pod_racks.setdefault(pn_, []).append(rk_["rack"])
            if g_.get("su") and g_["su"] not in pod_sus.get(pn_, []):
                pod_sus.setdefault(pn_, []).append(g_["su"])
        for it in items:
            if it["kind"] == "compute":
                it["pod"] = pod_of_leaf(starts[it["gis"][0]])
            elif it["kind"] == "gap":
                it["pods"] = sorted({pod_of_leaf(starts[i]) for i in it["hidden"]})
            else:
                role = it.get("name", "border")
                it["pod"] = next((pd["pod"] for pd in pp if role in pd["roles"]), pp[-1]["pod"])
    Wd = max(1200, int(40 + sum(i["w"] for i in items) + gap * (len(items) - 1)))
    out: List[str] = []

    # ---- title
    out.append(_t(20, 30, title, 18, weight="700"))
    scope = "back-end SU based (leaf pairs per SU)" if n.get("leaf_scope") == "su" else "port optimized (leaf ports filled across the cluster)"
    sub = "%s · %d compute leaf %s (%s) · %s" % (
        d["summary"]["platform"], len(groups), "pairs" if dual else "leaves", n["leaf_model"], scope)
    out.append(_t(20, 50, sub, 12, MUTED))

    # ---- spine row
    y_sp = 80
    lines: List[str] = []
    pod_sp: Dict[int, List[float]] = {}
    if pp:
        y_ss, y_sp = 80, (262 if pod_frames else 210)
        # super-spines, in planes: spine block j of every pod (and services spine j) -> plane j
        nss, P, nsp = n["superspines"], n.get("ss_planes") or 1, n["superspines_per_plane"]
        span = sum(i["w"] for i in items) + gap * (len(items) - 1)
        out.append(_t(20, y_ss + 14, "Super-spine", 13, weight="600"))
        out.append(_t(20, y_ss + 29, "x%d %s" % (nss, n["spine_model"]), 10, MUTED))
        out.append(_t(20, y_ss + 42, "%d plane%s x %d" % (P, "" if P == 1 else "s", nsp), 10, MUTED))
        shown_p = _pick(P, 3)
        x_a = 160.0
        pw = (20 + span - x_a - 30 * (len(shown_p) - 1)) / float(len(shown_p))
        plane_x: Dict[int, List[float]] = {}
        per_plane = n["spines_per_pod"] // P
        for kp, pi in enumerate(shown_p):
            px = x_a + kp * (pw + 30)
            if pi is None:
                out.append(_t(px + pw / 2, y_ss + 22, "…", 16, MUTED, "middle"))
                continue
            out.append(_r(px, y_ss - 22, pw, 58, "#0f172a", "#0f172a", 1.2, 8, op=0.05))
            out.append(_t(px + 8, y_ss - 9, "Plane %d · SS1–SS%d · spines %d–%d of every pod" % (
                pi + 1, nsp, pi * per_plane + 1, (pi + 1) * per_plane), 10, "#0f172a",
                weight="700"))
            sh = _pick(nsp, 6)
            bw_ = min(56.0, (pw - 16) / float(len(sh)) - 6)
            rw_ = len(sh) * (bw_ + 6) - 6
            bx0 = px + (pw - rw_) / 2.0
            xs = []
            for kk, si in enumerate(sh):
                bx = bx0 + kk * (bw_ + 6)
                if si is None:
                    out.append(_t(bx + bw_ / 2, y_ss + 20, "…", 14, MUTED, "middle"))
                    continue
                out.append(_r(bx, y_ss + 2, bw_, 26, FILL, "#0f172a", 1.4, 5))
                out.append(_t(bx + bw_ / 2, y_ss + 19, "SS%d" % (si + 1), 9, INK, "middle"))
                xs.append(bx + bw_ / 2)
            plane_x[pi] = xs
        out.append(_t(Wd - 20, y_ss - 30, "Each spine: %d x %s up, one to every super-spine of its plane "
                      "(= its downlink bandwidth, non-blocking)" % (nsp, _gs(n.get("ss_speed") or n["up_speed"])),
                      10, MUTED, "end"))
        # pod bands over the leaves of each pod
        ss_links = "\u2191 spine -> super-spine links: %s x %s" % (
            "{:,}".format(sum(l["links"] for l in n["links"] if l["tier"] == "spine-superspine")),
            _gs(n.get("ss_speed") or n["up_speed"]))
        if pod_frames:
            # white backing so the tier label reads clear of the super-spine links behind it
            out.append(_r(16, y_sp - 94, 640, 38, "#ffffff", "#ffffff", 0, 4, op=0.85))
            out.append(_t(20, y_sp - 78, "Spine", 13, weight="600"))
            out.append(_t(20, y_sp - 63, "x%d %s in %d pods · each pod frame below holds its spines, leaves "
                          "and racks · %s" % (n["spines"], n["spine_model"], n["pods"], ss_links), 10, MUTED))
        else:
            out.append(_t(20, y_sp - 26, "Spine", 13, weight="600"))
            out.append(_t(20, y_sp - 11, "x%d %s in %d pods" % (n["spines"], n["spine_model"], n["pods"]), 10, MUTED))
        segs: List[List[Any]] = []
        x = 20.0
        for it in items:
            key = it.get("pod") if (it["kind"] != "gap" or it.get("in_pod")) else ("gap",)
            if segs and segs[-1][0] == key:
                segs[-1][2] = x + it["w"]
            else:
                segs.append([key, x, x + it["w"], it])
            x += it["w"] + gap
        for key, xa, xb, it in segs:
            if key == ("gap",):
                ps = it.get("pods") or []
                if ps:
                    out.append(_t((xa + xb) / 2, y_sp + 18, "…", 16, MUTED, "middle"))
                    out.append(_t((xa + xb) / 2, y_sp + 32, "in pod%s %s" % ("s" if len(ps) > 1 else "", "–".join(
                        str(v) for v in ([ps[0], ps[-1]] if len(ps) > 1 else ps))), 9, MUTED, "middle"))
                continue
            pd = next(q for q in pp if q["pod"] == key)
            col = SPINE_C if pd["kind"] == "compute" else SVC_C
            out.append(_r(xa, y_sp - 4, xb - xa, 54, col, col, 1.2, 8, op=0.06))
            rr = pod_racks.get(pd["pod"]) if pd["kind"] == "compute" else None
            if pod_frames:
                out.append(_t(xa + 8, y_sp + 9, "Pod spines · %d x %s" % (pd["spines"], n["spine_model"]),
                              10, col, weight="700"))
            else:
                out.append(_t(xa + 8, y_sp + 8, "%s pod %d · %d spines%s" % (
                    "Compute" if pd["kind"] == "compute" else "Services", pd["pod"], pd["spines"],
                    (" · %s–%s" % (rr[0], rr[-1])) if rr else ""), 10, col, weight="700"))
            out.append(_t(xb - 8, y_sp + 47, "%d down / %d up per spine" % (pd["spine_down"], pd["spine_up"]),
                          8, MUTED, "end"))
            ns_ = pd["spines"]
            sh = _pick(ns_, 5)
            bw_ = min(44.0, (xb - xa - 16) / float(len(sh)) - 6)
            rw_ = len(sh) * (bw_ + 6) - 6
            bx0 = xa + (xb - xa - rw_) / 2.0
            xs = []
            for kk, si in enumerate(sh):
                bx = bx0 + kk * (bw_ + 6)
                if si is None:
                    out.append(_t(bx + bw_ / 2, y_sp + 34, "…", 14, MUTED, "middle"))
                    continue
                out.append(_r(bx, y_sp + 16, bw_, 24, FILL, col, 1.4, 4))
                out.append(_t(bx + bw_ / 2, y_sp + 32, "S%d" % (si + 1), 9, INK, "middle"))
                xs.append(bx + bw_ / 2)
                if pd["kind"] == "compute":
                    plane = min(si // max(pd["spines"] // P, 1), P - 1)
                else:
                    plane = min(si // max(pd["spines"] // P, 1), P - 1)
                tg = plane_x.get(plane) or []
                for sx in (tg[:1] + tg[-1:] if len(tg) > 2 else tg):
                    lines.append(_l(bx + bw_ / 2, y_sp - (46 if pod_frames else 4), sx, y_ss + 28, "#94a3b8", 0.7, 0.7))
            pod_sp[key] = xs
        if not pod_frames:
            out.append(_t(20, y_sp + 70, ss_links, 9, MUTED))
        sp_x = []
        y_sp_bot = y_sp + 40
    elif n.get("spines"):
        ns = n["spines"]
        shown = _pick(ns, 10)
        sw = min(64.0, (Wd - 300) / float(len(shown)) - 8)
        row_w = len(shown) * (sw + 8) - 8
        span = sum(i["w"] for i in items) + gap * (len(items) - 1)      # the leaf layer below, from x = 20
        x0 = max(140.0, 20 + (span - row_w) / 2.0)                       # centred over the leaves, clear of the label
        sp_x = []
        done = _spines_done(d)
        if done:
            out.append('<g opacity="0.3">')
        out.append(_t(20, y_sp + 18, "Spine", 13, weight="600"))
        out.append(_t(20, y_sp + 33, "x%d %s" % (ns, n["spine_model"]), 10, MUTED))
        if n.get("pods"):
            out.append(_t(20, y_sp + 46, "%d pods x %d" % (n["pods"], n["spines_per_pod"]), 10, MUTED))
        for k, si in enumerate(shown):
            x = x0 + k * (sw + 8)
            if si is None:
                out.append(_t(x + sw / 2, y_sp + 20, "…", 16, MUTED, "middle"))
                continue
            out.append(_r(x, y_sp, sw, 28, FILL, SPINE_C, 1.5, 5))
            out.append(_t(x + sw / 2, y_sp + 18, "S%d" % (si + 1), 10, INK, "middle"))
            sp_x.append(x + sw / 2)
        if n.get("superspines"):
            out.append(_t(Wd - 20, y_sp - 8, "+ %d super-spines (3-tier; spine uplinks 1:1)" % n["superspines"],
                              10, MUTED, "end"))
        if done:
            out.append("</g>")
            out.append(_t(20, y_sp + 48, "installed on Day-1", 10, MUTED, weight="700"))
    else:
        sp_x = []
        out.append(_t(20, y_sp + 18, "Collapsed leaf pair — no spine tier; uplinks go straight to the DC core.", 12, MUTED))

    if not pp:
        y_sp_bot = y_sp + 28
    # ---- leaf layer + racks
    y_lf = y_sp + (140 if pod_frames else 120)
    lf_h = 30
    y_rk = y_lf + 120
    if pod_frames:
        # one frame per compute pod around its SUs / leaf pairs and racks
        frames: List[List[Any]] = []
        x = 20.0
        for it in items:
            q = it.get("pod") if (it["kind"] != "gap" or it.get("in_pod")) else None
            if q is not None and frames and frames[-1][0] == q:
                frames[-1][2] = x + it["w"]
            elif q is not None:
                frames.append([q, x, x + it["w"]])
            x += it["w"] + gap
        y_fr = y_sp - 46
        for q, xa, xb in frames:
            pd = next((v for v in pp if v["pod"] == q), {"kind": "compute", "spines": 0, "roles": []})
            fc = SPINE_C if pd["kind"] == "compute" else SVC_C
            out.append(_r(xa - 9, y_fr, xb - xa + 18, y_rk + 92 - y_fr, fc, fc, 1.6, 10, dash="7 4", op=0.03))
            # solid header strip: the pod name reads clear of the super-spine links passing behind it
            out.append(_r(xa - 8, y_fr + 1, xb - xa + 16, 26, "#ffffff", "#ffffff", 0, 9))
            out.append(_r(xa - 8, y_fr + 1, xb - xa + 16, 26, fc, fc, 0, 9, op=0.1))
            if pd["kind"] == "compute":
                rr, su_ = pod_racks.get(q) or [], pod_sus.get(q) or []
                ttl = "Compute pod %d" % q
                sub_ = " · ".join(v for v in (
                    ("SU %d–%d" % (su_[0], su_[-1])) if len(su_) > 1 else ("SU %d" % su_[0]) if su_ else "",
                    ("%s–%s · %d racks" % (rr[0], rr[-1], len(set(rr)))) if rr else "") if v)
            else:
                ttl = "Services pod %d" % q
                sub_ = "%s leaf pairs" % ", ".join(r_ for r_ in pd.get("roles") or []) if pd.get("roles") else ""
            out.append(_t(xa + 2, y_fr + 18, ttl, 13, fc, weight="700"))
            if sub_:
                out.append(_t(xb, y_fr + 18, sub_, 10, fc, "end", "600"))
    x = 20.0
    for it in items:
        w = it["w"]
        if it["kind"] == "gap":
            out.append(_t(x + w / 2, y_lf + 20, "…", 24, MUTED, "middle"))
            what_ = it.get("what") or ""
            if it["more"] == 1 and what_.endswith("s"):
                what_ = what_[:-1]                      # 1 more pod / SU / leaf pair
            out.append(_t(x + w / 2, y_lf + 40, "%d more%s" % (it["more"], (" " + what_) if what_ else ""),
                          9, MUTED, "middle"))
            if it.get("in_pod"):
                out.append(_t(x + w / 2, y_lf + 52, "in pod %d" % it["in_pod"], 9, MUTED, "middle"))
            out.append(_t(x + w / 2, y_rk + 20, "…", 24, MUTED, "middle"))
            x += w + gap
            continue
        col = {"compute": "#0f766e", "service": SVC_C, "border": "#be123c"}[it["kind"]]
        if it.get("podsum"):
            ps_ = it["podsum"]
            head = "%d leaf %s (%d leaves)%s" % (ps_["pairs"], "pairs" if dual else "groups", ps_["leaves"],
                                               ", 2 drawn" if ps_["pairs"] > 2 else "")
        elif it["kind"] == "compute" and it.get("su"):
            head = "SU %d · %s–%s · %d racks · %d leaf pair%s" % (
                it["su"], it["racks"][0]["rack"], it["racks"][-1]["rack"], len(it["racks"]), len(it["gs"]),
                "" if len(it["gs"]) == 1 else "s")
        elif it["kind"] == "compute":
            g = it["g"]
            head = "%s%s" % (g["name"], (" · SU %d" % g["su"]) if g.get("su") else "")
        elif it["kind"] == "service":
            head = "%s leaf pair%s" % (it["name"].capitalize(), "s" if it["leaves"] > 2 else "")
        else:
            head = "Border leaf pair%s" % ("s" if it["leaves"] > 2 else "")
        if it["kind"] != "compute" and it.get("pairs"):
            head += " · %d pairs (%d leaves)%s" % (it["pairs"][1], it["leaves"],
                                                   ", %d drawn" % len(it["pairs"][0]) if it["pairs"][1] > len(it["pairs"][0]) else "")
        out.append(_r(x, y_lf - 22, w, lf_h + 44, col, col, 1.2, 8, op=0.06))
        out.append(_t(x + 8, y_lf - 8, head, 10, col, weight="700"))
        # uplinks per leaf (1:1 with that leaf's downlinks)
        ru = n.get("role_uplinks") or {}
        if it["kind"] == "compute":
            up = (it["g"].get("uplinks"), it["g"].get("up_speed"))
        elif it["kind"] == "service":
            up = ((ru.get(it["name"]) or {}).get("uplinks"), (ru.get(it["name"]) or {}).get("up_speed"))
        else:
            b_ = ru.get("border") or ru.get("other") or {}
            up = (b_.get("uplinks"), b_.get("up_speed"))
        if up[0] and n.get("spines"):
            sp_n = next((q["spines"] for q in pp if q["pod"] == it.get("pod")), n["spines"]) if pp else n["spines"]
            out.append(_t(x + w / 2, y_lf - 30, ("\u2191 %d x %s per leaf \u00b7 %d per %sspine%s" if w < 260 and it["kind"] != "compute" else
                                                 "\u2191 %d x %s per leaf \u00b7 %d to each %sspine%s") % (
                up[0], _gs(up[1]), up[0] // sp_n, "pod " if n.get("spines_per_pod") and (w >= 260 or it["kind"] == "compute") else "",
                (" \u00b7 pod: %s x %s to %d spines" % ("{:,}".format(it["podsum"]["uplinks"]), _gs(up[1]), sp_n))
                if it.get("podsum") else ""), 9, INK, "middle", "600"))
        tgt = pod_sp.get(it.get("pod"), []) if pp else sp_x
        multi = it["gs"] if it["kind"] == "compute" and len(it["gs"]) > 1 else \
            (it["pairs"][0] if it["kind"] != "compute" and it.get("pairs") else None)
        if multi:
            npair = len(multi)
            pw = (w - 16 - 16 * (npair - 1)) / float(npair)
            pair_c = []
            for k_, g in enumerate(multi):
                px0 = x + 8 + k_ * (pw + 16)
                nbx = 2 if dual else 1
                bw = (pw - 20 * (nbx - 1)) / float(nbx)
                cs = []
                for b in range(nbx):
                    bx = px0 + b * (bw + 20)
                    stroke = (PORT_A if b == 0 else PORT_B) if dual else col
                    out.append(_r(bx, y_lf, bw, lf_h, "#ffffff", stroke, 1.8, 4))
                    out.append(_t(bx + bw / 2, y_lf + 19, "%s %s" % (g["name"].replace("FE-", ""), "AB"[b]) if dual
                                  else g["name"].replace("FE-", ""), 10, INK, "middle", "600"))
                    cs.append(bx + bw / 2)
                    for sx in (tgt[:2] + tgt[-1:] if len(tgt) > 3 else tgt):      # uplinks (sample)
                        lines.append(_l(bx + bw / 2, y_lf, sx, y_sp_bot, LINE, 0.8, 0.9))
                if dual:
                    out.append(_l(px0 + bw, y_lf + lf_h / 2, px0 + bw + 20, y_lf + lf_h / 2, col, 2, 1, "4 3"))
                lbl_ = g["label"] if "label" in g else "%d %ss" % (g["nodes"], term.split()[-1])
                if lbl_:
                    out.append(_t(px0 + pw / 2, y_lf + lf_h + 14, lbl_, 8, MUTED, "middle"))
                pair_c.append(cs)
            nb = 0
        else:
            nb = 2 if (dual or it["kind"] != "compute") else 1
            pair_c = None
        bw = (w - 16 - 30 * (max(nb, 1) - 1)) / float(max(nb, 1))
        leaf_c = []
        for b in range(nb):
            bx = x + 8 + b * (bw + 30)
            stroke = (PORT_A if b == 0 else PORT_B) if it["kind"] == "compute" and dual else col
            out.append(_r(bx, y_lf, bw, lf_h, "#ffffff", stroke, 1.8, 4))
            out.append(_t(bx + bw / 2, y_lf + 19, ("Leaf %s" % "AB"[b]) if nb == 2 else "Leaf", 10, INK, "middle", "600"))
            leaf_c.append(bx + bw / 2)
            for sx in (tgt[:2] + tgt[-1:] if len(tgt) > 3 else tgt):      # uplinks (sample)
                lines.append(_l(bx + bw / 2, y_lf, sx, y_sp_bot, LINE, 0.8, 0.9))
        if nb == 2:     # peer link / ESI pair
            px = x + 8 + bw
            out.append(_l(px, y_lf + lf_h / 2, px + 30, y_lf + lf_h / 2, col, 2, 1, "4 3"))
            out.append(_t(x + w / 2, y_lf + lf_h + 14, "leaf pair · MLAG / EVPN-MH", 8, MUTED, "middle"))
        # endpoints
        if pair_c is None and it["kind"] == "compute":
            pair_c = [leaf_c]
        if pair_c and it["kind"] != "compute":
            leaf_c = [c_ for pc in pair_c for c_ in pc]
        if it.get("podsum"):
            ps_ = it["podsum"]
            bx_ = x + 10
            out.append(_r(bx_, y_rk, w - 20, 52, "#ffffff", col, 1, 6, dash="4 3"))
            rr_ = ps_["racks"]
            txt_ = "%d racks%s · %s compute %ss%s" % (
                len(rr_), (" (%s–%s)" % (rr_[0], rr_[-1])) if rr_ else "", "{:,}".format(ps_["nodes"]),
                term.split()[-1], (" · SU %d–%d" % (ps_["sus"][0], ps_["sus"][-1])) if len(ps_["sus"]) > 1 else "")
            out += _wrap(bx_ + 8, y_rk + 16, txt_, 56)
            if ps_["others"]:
                out.append(_t(x + w / 2, y_rk + 44, "+ " + ", ".join("%d %s" % (v, k.lower())
                                                                     for k, v in ps_["others"].items()), 9, SVC_C, "middle"))
            out.append(_t(x + w / 2, y_rk + 68, "up to %d x %s to each leaf · %s" % (
                ps_["links_max"], _gs(int(comp["speed"])),
                "port 1 to leaf A, port 2 to leaf B of its SU's pair" if dual else "to its leaf"), 8, INK, "middle", "600"))
            for lc in [c_ for pc in (pair_c or []) for c_ in pc]:
                lines.append(_l(x + w / 2, y_rk, lc, y_lf + lf_h, col, 1.1, 0.6))
        elif it["kind"] == "compute":
            rs = it["racks"]
            mx = 8 if it.get("su") else 5
            shown = rs[:mx] if len(rs) <= mx else rs[:mx - 1]
            rw = 42.0
            tot = len(shown) * (rw + 8) + (30 if len(rs) > len(shown) else 0)
            rx0 = x + (w - tot) / 2.0
            for k, rk in enumerate(shown):
                rx = rx0 + k * (rw + 8)
                out.append(_r(rx, y_rk, rw, 52, "#e5e7eb", "#6b7280", 1, 3))
                for t in range(6):
                    out.append(_l(rx + 5, y_rk + 8 + t * 6, rx + rw - 5, y_rk + 8 + t * 6, "#9ca3af", 1))
                out.append(_t(rx + rw / 2, y_rk + 66, rk["rack"], 10, INK, "middle", "600"))
                out.append(_t(rx + rw / 2, y_rk + 79, "%d %ss" % (rk["nodes"], term.split()[-1]), 8, MUTED, "middle"))
                per = rk["nodes"] * max(comp["ports"] // (2 if dual else 1), 1)
                out.append(_t(rx + rw / 2, y_rk + 91, "%d x %s" % (per, _gs(comp["speed"])), 8, INK, "middle", "600"))
                names = [it["gs"][q]["name"].replace("FE-", "") for q in rk.get("pairs", [0])]
                out.append(_t(rx + rw / 2, y_rk + 101, ("to A and B" if dual else "to leaf") if len(it["gs"]) == 1
                              else "to " + "+".join(names), 8, MUTED, "middle"))
                for q in rk.get("pairs", [0]):
                    lc_ = pair_c[q]
                    if dual:
                        lines.append(_l(rx + rw / 2 - 5, y_rk, lc_[0], y_lf + lf_h, PORT_A, 1.4, 0.8))
                        lines.append(_l(rx + rw / 2 + 5, y_rk, lc_[1], y_lf + lf_h, PORT_B, 1.4, 0.8))
                    else:
                        lines.append(_l(rx + rw / 2, y_rk, lc_[0], y_lf + lf_h, PORT_A, 1.4, 0.8))
            if len(rs) > len(shown):
                out.append(_t(rx0 + tot - 14, y_rk + 30, "+%d" % (len(rs) - len(shown)), 10, MUTED, "middle"))
            oth: Dict[str, int] = {}
            for g in it["gs"]:
                for k_, v_ in (g.get("others") or {}).items():
                    oth[k_] = oth.get(k_, 0) + v_
            if rs:
                out.append(_t(x + w / 2, y_rk + 118, "%d %ss · %d x %dG per leaf" % (
                    sum(g["nodes"] for g in it["gs"]), term, max(g["links_per_leaf"] for g in it["gs"]), comp["speed"]),
                    9, MUTED, "middle"))
            if oth and rs:
                out.append(_t(x + w / 2, y_rk + 132, "+ " + ", ".join("%d %s" % (v, k.lower()) for k, v in oth.items()),
                              9, SVC_C, "middle"))
            if not rs and oth:
                bx_ = x + 10
                out.append(_r(bx_, y_rk, w - 20, 40, "#ffffff", SVC_C, 1, 6, dash="4 3"))
                out += _wrap(bx_ + 8, y_rk + 16, ", ".join("%d %s" % (v, k.lower()) for k, v in oth.items()), 30)
                for lc in [c_ for pc in pair_c for c_ in pc]:
                    lines.append(_l(x + w / 2, y_rk, lc, y_lf + lf_h, SVC_C, 1.1, 0.6))
        else:
            label = it["eps"] if it["kind"] == "service" else "%d edge router%s" % (
                n.get("edge_routers") or 0, "" if n.get("edge_routers") == 1 else "s") if n.get("edge_routers") \
                else "DC core / edge (not in BOM)"
            out.append(_r(x + 10, y_rk, w - 20, 40, "#ffffff", col, 1, 6, dash="4 3"))
            out += _wrap(x + 18, y_rk + 16, label, 26)
            nl = 2 if dual else 1
            if it["kind"] == "service":
                svc_cls = storage if it["name"] == "storage" else other
                # endpoints spread over the role's leaves: the busiest leaf's share
                per = " + ".join("%d x %s" % (-(-c["count"] * c["ports"] // max(it["leaves"], 1)), _gs(int(c["speed"])))
                                 for c in svc_cls)
            else:
                be_ = [l for l in n.get("links", []) if l["tier"] == "border-edge"]
                per = ("%d x %s" % (be_[0]["links"] // max(it["leaves"], 1), _gs(be_[0]["speed"]))) if be_ else ""
            if per:
                out.append(_t(x + w / 2, y_rk + 56, per, 8, INK, "middle", "600"))
                out.append(_t(x + w / 2, y_rk + 66, "to each leaf" if nl == 2 or it["leaves"] > 1 else "to the leaf",
                              8, MUTED, "middle"))
            for lc in leaf_c:
                lines.append(_l(x + w / 2, y_rk, lc, y_lf + lf_h, col, 1.1, 0.6))
        x += w + gap

    # ---- legend
    y_lg = y_rk + (112 if pod_frames else 150)
    legend = []
    if dual:
        legend.append((PORT_A, "Port 1 -> leaf A"))
        legend.append((PORT_B, "Port 2 -> leaf B"))
    legend.append((LINE, "Leaf uplinks to every spine%s (sample drawn; counts 1:1 with each leaf's downlinks)" % (
        " of its pod" if pp else "")))
    if pp:
        legend.append(("#94a3b8", "Spine uplinks to the super-spines of its plane(s)"))
    lx = 20
    for c, s in legend:
        out.append(_l(lx, y_lg, lx + 26, y_lg, c, 3))
        out.append(_t(lx + 32, y_lg + 4, s, 11))
        lx += 60 + len(s) * 6
    facts = []
    if n.get("dual_homing"):
        facts.append("Dual-homed: %s; %d %ss per leaf pair max." % (n["dual_homing"], lg["nodes_per_group_max"], term))
    facts.append("Endpoints are compute racks (%d %ss/rack, %s). %s." % (
        cl["nodes_per_rack"], term, comp.get("model", ""),
        "Each back-end SU has its own leaf pairs; trays are spread evenly over them" if n.get("leaf_scope") == "su"
        else "Leaf pairs are filled to capacity in rack order, so a rack can span two pairs"))
    facts.append("Totals: %d compute + %d border + %d service leaves, %d spines%s; uplinks %d x %dG per leaf; "
                 "oversubscription %s:1." % (n["leaves"], border, n.get("service_leaves", 0), n.get("spines") or 0,
                                              (" + %d super-spines" % n["superspines"]) if n.get("superspines") else "",
                                              n["up_per_leaf"], n["up_speed"], n["achieved_oversub"]))
    for i, f in enumerate(facts):
        out.append(_t(20, y_lg + 26 + i * 18, f, 11, MUTED))
    h = y_lg + 26 + len(facts) * 18 + 16
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
            'font-family="Inter, Segoe UI, Helvetica, Arial, sans-serif"><rect width="100%%" height="100%%" '
            'fill="#ffffff"/>%s%s</svg>') % (Wd, h, Wd, h, "".join(lines), "".join(out))


def _pair_box(out, lines, x, y, w, head, col, labels=("A", "B"), mclag=True):
    """Two switches side by side in a tinted box with a dashed MC-LAG peer link; returns their x centres."""
    h = 30
    out.append(_r(x, y - 22, w, h + 44, col, col, 1.2, 8, op=0.06))
    out.append(_t(x + 8, y - 8, head, 10, col, weight="700"))
    bw = (w - 16 - 30) / 2.0
    cs = []
    for b in range(2):
        bx = x + 8 + b * (bw + 30)
        stroke = (PORT_A, PORT_B)[b]
        out.append(_r(bx, y, bw, h, "#ffffff", stroke, 1.8, 4))
        out.append(_t(bx + bw / 2, y + 19, labels[b], 10, INK, "middle", "600"))
        cs.append(bx + bw / 2)
    px = x + 8 + bw
    out.append(_l(px, y + h / 2, px + 30, y + h / 2, col, 2, 1, "4 3"))
    if mclag:
        out.append(_t(x + w / 2, y + h + 14, "MC-LAG pair", 8, MUTED, "middle"))
    return cs


def oob_tiered_svg(d: Dict[str, Any]) -> str:
    """Tiered OOB: core MC-LAG pair, aggregation MC-LAG pairs, compute racks and network racks as endpoints."""
    o = d["networks"]["oob"]
    cl = d["cluster"]
    groups = o["agg_groups"]
    comp = [g for g in groups if g["kind"] == "compute"]
    netw = [g for g in groups if g["kind"] == "network"]
    items: List[Dict[str, Any]] = []
    for kind, gs in (("compute", comp), ("network", netw)):
        for gi in _pick(len(gs), 3):
            if gi is None:
                items.append({"kind": "gap", "w": 70, "more": len(gs) - 2})
            else:
                items.append({"kind": kind, "g": gs[gi], "w": 250})
    gap = 18
    Wd = max(1200, int(40 + sum(i["w"] for i in items) + gap * (len(items) - 1)))
    out: List[str] = []
    lines: List[str] = []
    out.append(_t(20, 30, "Out-of-band management (tiered)", 18, weight="700"))
    dist_txt = ("%d distribution MC-LAG pair(s) · " % (o["dists"] // 2)) if o.get("dists") else ""
    out.append(_t(20, 50, "%d compute racks + %d network racks · %d aggregation MC-LAG pair(s) · %score MC-LAG pair · "
                  "all uplinks dual-homed at 100G" % (cl["racks"], o["leaves"], o["aggs"] // 2, dist_txt), 12, MUTED))
    # core pair
    y_core, y_agg, y_rk = 90, 230, 360
    cw = 300
    core_c = _pair_box(out, lines, (Wd - cw) / 2.0, y_core, cw, "OOB core · %s x %d" % (o["core_model"], o["cores"]),
                       "#be123c", ("Core 1", "Core 2"))
    out.append(_t((Wd + cw) / 2.0 + 12, y_core + 19, "uplinks to DC management network / firewall (not in BOM)",
                  9, MUTED))
    if o.get("dists"):                                   # distribution tier between aggregation and core
        cap = "via %d distribution MC-LAG pairs · %d x %s · up to %d aggregation switches per pair" % (
            o["dists"] // 2, o["dists"], o["dist_model"], o["dist_ports"])
        out.append(_r(Wd / 2 - len(cap) * 3.0 - 10, y_core + 62, len(cap) * 6.0 + 20, 22, "#fff1f2", "#be123c", 1.2, 6))
        out.append(_t(Wd / 2, y_core + 77, cap, 10, "#be123c", "middle", "600"))
    x = 20.0
    agg_col = {"compute": "#0f766e", "network": SVC_C}
    for it in items:
        w = it["w"]
        if it["kind"] == "gap":
            out.append(_t(x + w / 2, y_agg + 20, "…", 24, MUTED, "middle"))
            out.append(_t(x + w / 2, y_agg + 40, "%d more" % it["more"], 9, MUTED, "middle"))
            out.append(_t(x + w / 2, y_rk + 24, "…", 24, MUTED, "middle"))
            x += w + gap
            continue
        g, col = it["g"], agg_col[it["kind"]]
        model = o["agg_model"] if it["kind"] == "compute" else o["network_agg_model"]
        head = "%s · %s" % (g["name"], "compute racks" if it["kind"] == "compute" else "network racks")
        ac = _pair_box(out, lines, x, y_agg, w, head, col, ("Agg A", "Agg B"))
        for a in ac:                                     # every agg: 1 x 100G to each core
            for k, c in enumerate(core_c):
                lines.append(_l(a, y_agg - 22, c, y_core + 30, (PORT_A, PORT_B)[k], 1.1, 0.45))
        rs = g["racks"]
        shown = rs[:4]
        rw = 44.0
        tot = len(shown) * (rw + 8) + (34 if len(rs) > len(shown) else 0)
        rx0 = x + (w - tot) / 2.0
        for k, rk in enumerate(shown):
            rx = rx0 + k * (rw + 8)
            if it["kind"] == "compute":
                out.append(_r(rx, y_rk, rw, 60, "#e5e7eb", "#6b7280", 1, 3))
                for t in range(5):
                    out.append(_l(rx + 5, y_rk + 22 + t * 7, rx + rw - 5, y_rk + 22 + t * 7, "#9ca3af", 1))
                out.append(_r(rx + 4, y_rk + 4, rw - 8, 12, "#ffffff", "#0f766e", 1.2, 2))
                out.append(_t(rx + rw / 2, y_rk + 13, ("OOB sw" if o.get("compute_access_supplied") else o["compute_access_model"].replace("SSE-", "")), 7, "#0f766e", "middle", "600"))
            else:
                out.append(_r(rx, y_rk, rw, 60, "#ede9fe", "#6d28d9", 1, 3))
                for t in range(4):
                    out.append(_r(rx + 5, y_rk + 22 + t * 9, rw - 10, 6, "#ffffff", "#a78bfa", 0.8, 1))
                out.append(_r(rx + 4, y_rk + 4, rw - 8, 12, "#ffffff", SVC_C, 1.2, 2))
                out.append(_t(rx + rw / 2, y_rk + 13, o["network_access_model"].replace("SSE-", ""), 7, SVC_C,
                              "middle", "600"))
            out.append(_t(rx + rw / 2, y_rk + 74, rk, 10, INK, "middle", "600"))
            lines.append(_l(rx + rw / 2 - 5, y_rk, ac[0], y_agg + 30, PORT_A, 1.4, 0.8))
            lines.append(_l(rx + rw / 2 + 5, y_rk, ac[1], y_agg + 30, PORT_B, 1.4, 0.8))
        if len(rs) > len(shown):
            out.append(_t(rx0 + tot - 16, y_rk + 34, "+%d" % (len(rs) - len(shown)), 10, MUTED, "middle"))
        upl = o["compute_uplinks"] if it["kind"] == "compute" else o["network_uplinks"]
        out.append(_t(x + w / 2, y_rk + 92, "%d %s racks" % (len(rs), it["kind"]), 9, MUTED, "middle"))
        out.append(_t(x + w / 2, y_rk + 105, "%s each: 1 to Agg A, 1 to Agg B" % upl, 9, MUTED, "middle"))
        x += w + gap
    y_lg = y_rk + 136
    lx = 20
    for c, s_ in ((PORT_A, "to switch A / core 1"), (PORT_B, "to switch B / core 2")):
        out.append(_l(lx, y_lg, lx + 26, y_lg, c, 3))
        out.append(_t(lx + 32, y_lg + 4, s_, 11))
        lx += 200
    facts = [
        "Compute racks: the OOB switch is %s; %d 1G ports per rack (BMCs, PDUs ...); uplinks %s dual-homed to an "
        "aggregation MC-LAG pair." % ("built into the rack" if o.get("compute_access_supplied") else
                                      o["compute_access_model"], o["per_rack_ports"], o["compute_uplinks"]),
        "Network racks: one %s per rack for switch / server management ports; uplinks %s dual-homed to an "
        "aggregation MC-LAG pair." % (o["network_access_model"], o["network_uplinks"]),
        ("Aggregation -> distribution -> core: every aggregation switch has 1 x 100G to each switch of a "
         "distribution MC-LAG pair, every distribution switch 1 x 100G to each core switch; %d MC-LAG peer link(s) "
         "x 100G per pair." % o.get("mclag_peer_links", 0)) if o.get("dists") else
        ("Aggregation -> core: every aggregation switch has 1 x 100G to each core switch (dual-homed, MC-LAG); "
         "%d MC-LAG peer link(s) x 100G per pair." % o.get("mclag_peer_links", 0)),
        "Switches: aggregation %d x %s (compute racks) + %d x %s (network racks); core %d x %s." % (
            o.get("compute_aggs", 0), o["agg_model"], o.get("network_aggs", 0), o["network_agg_model"],
            o["cores"], o["core_model"]) + (" Distribution %d x %s." % (o["dists"], o["dist_model"])
                                             if o.get("dists") else ""),
    ]
    for i, f in enumerate(facts):
        out.append(_t(20, y_lg + 26 + i * 18, f, 11, MUTED))
    h = y_lg + 26 + len(facts) * 18 + 16
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
            'font-family="Inter, Segoe UI, Helvetica, Arial, sans-serif"><rect width="100%%" height="100%%" '
            'fill="#ffffff"/>%s%s</svg>') % (Wd, h, Wd, h, "".join(lines), "".join(out))


def oob_svg(d: Dict[str, Any]) -> str:
    o = d["networks"]["oob"]
    if o.get("scheme") == "tiered" and o.get("agg_groups"):
        return oob_tiered_svg(d)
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
    """Top view of the hall(s): one column per data hall, side by side, rows top to bottom in each hall."""
    lo = d["layout"]
    cell, gap_y, label_w, hall_gap = 14, 10, 190, 40
    racks = [dict(r, kind="compute") for r in lo["compute_rack_positions"]] + lo["racks"]
    hall_of = {r["row"]: r.get("hall", 1) for r in racks}
    local = {r["row"]: r.get("hall_row", r["row"]) for r in racks}
    halls = sorted(set(hall_of.values()))
    multi = len(halls) > 1
    ppm = cell / float(lo["options"]["rack_width_m"])          # pixels per metre: a network rack = one cell
    by_row: Dict[int, List[Dict[str, Any]]] = {}
    for r in racks:
        by_row.setdefault(r["row"], []).append(r)
    info = {r["row"]: r for r in lo["rows"]}
    hinfo = {h["hall"]: h for h in lo.get("hall_list") or []}
    unit = lo.get("unit") or "SU"
    cols, x, total_rows, cut = [], 20, 0, False
    for h in halls:
        rows = sorted((rw for rw in hall_of if hall_of[rw] == h), key=lambda rw: local[rw])
        total_rows += len(rows)
        if len(rows) > max_rows:
            rows, cut = rows[:max_rows], True
        hx = max((r.get("x_m", 0) + r.get("w_m", 0.6)) for rw in rows for r in by_row[rw]) if rows else 0
        width = label_w + hx * ppm
        cols.append((h, rows, x, width))
        x += width + hall_gap
    top = 55 + (30 if multi else 0)
    n_max = max(len(c[1]) for c in cols) if cols else 0
    w = max(int(x - hall_gap + 20), 760)
    h_px = top + n_max * (cell + gap_y) + 100
    col = {"compute": ("#e5e7eb", "#9ca3af"), "patch": ("#ccfbf1", "#0f766e"), "leaf": ("#ede9fe", "#6d28d9"),
           "core": ("#ffedd5", "#c2410c"), "be-spine": ("#ffedd5", "#c2410c"), "fe-spine": ("#dbeafe", "#1d4ed8"),
           "svc-leaf": ("#dcfce7", "#15803d"), "storage": ("#fef3c7", "#b45309"), "control": ("#fce7f3", "#be185d"),
           "storage-net": ("#fef9c3", "#a16207"), "oob": ("#f1f5f9", "#334155")}
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
           'font-family="Inter, Segoe UI, Helvetica, Arial, sans-serif"><rect width="100%%" height="100%%" fill="#fff"/>'
           % (w, h_px, w, h_px),
           '<text x="20" y="30" font-size="18" font-weight="700" fill="%s">Data hall layout (top view)</text>' % INK]
    for hall, rows, cx, cwid in cols:
        if multi:                                              # hall heading and frame
            hi = hinfo.get(hall, {})
            sus = hi.get("sus") or []
            out.append('<rect x="%d" y="%d" width="%d" height="%d" rx="4" fill="none" stroke="#cbd5e1" '
                       'stroke-dasharray="4 3"/>' % (cx - 8, top - 34, cwid + 16, len(rows) * (cell + gap_y) + 38))
            out.append('<rect x="%d" y="%d" width="%d" height="24" rx="3" fill="#f1f5f9" stroke="#cbd5e1"/>' % (
                cx - 8, top - 34, cwid + 16))
            out.append('<text x="%d" y="%d" font-size="12" font-weight="700" fill="%s">%s</text>' % (
                cx, top - 17, INK, escape("Data hall %d%s%s" % (
                    hall, (" · %s %s–%s" % (unit, sus[0], sus[-1])) if sus else "",
                    (" · %g m x %g m" % tuple(hi["size_m"])) if hi.get("size_m") else ""))))
        for i, rw in enumerate(rows):
            y = top + i * (cell + gap_y)
            meta = info.get(rw, {})
            label = "Row %d%s" % (local[rw], (" · %s %s" % (unit, meta["su"])) if meta.get("su") else
                                  (" · %s" % meta["label"]) if meta.get("label") else
                                  (" · core" if meta.get("kind") == "core" else ""))
            out.append('<text x="%d" y="%d" font-size="11" fill="%s">%s</text>' % (cx, y + 11, MUTED, escape(label)))
            for r in by_row.get(rw, []):
                fill, stroke = col[r["kind"]]
                out.append('<rect x="%d" y="%d" width="%d" height="%d" rx="2" fill="%s" stroke="%s" '
                           'stroke-width="1"/>' % (cx + label_w + r["x_m"] * ppm, y, r["w_m"] * ppm - 2, cell,
                                                   fill, stroke))
    y = top + n_max * (cell + gap_y) + 12
    lx = 20
    present = {r["kind"] for r in racks}
    legend = [(k, lab) for k, lab in (
        ("compute", "Compute rack"), ("patch", "Shuffle / patch rack"), ("leaf", "%s leaf rack" % unit),
        ("be-spine", "Back-end spine rack"), ("fe-spine", "Front-end spine rack"), ("svc-leaf", "Service pod leaf rack"),
        ("storage", "Storage node rack"), ("control", "Control / head node rack"),
        ("storage-net", "Storage network rack"), ("oob", "OOB rack"), ("core", "Core rack")) if k in present]
    for i, (k, lab) in enumerate(legend):
        if i and i % 4 == 0:
            y += 20
            lx = 20
        fill, stroke = col[k]
        out.append('<rect x="%d" y="%d" width="12" height="12" rx="2" fill="%s" stroke="%s"/>' % (lx, y, fill, stroke))
        out.append('<text x="%d" y="%d" font-size="11" fill="%s">%s</text>' % (lx + 18, y + 10, INK, lab))
        lx += 190
    more = " — first %d rows of each hall shown" % max_rows if cut else ""
    size = ("%d data halls side by side, largest about %g m x %g m; cables between halls at the longest standard "
            "length" % (len(halls), lo["hall_m"][0], lo["hall_m"][1]) if multi
            else "Hall about %g m x %g m" % tuple(lo["hall_m"]))
    out.append('<text x="20" y="%d" font-size="11" fill="%s">%s%s</text>' % (y + 34, MUTED, size, more))
    out.append("</svg>")
    return "".join(out)


def _spines_done(d: Dict[str, Any]) -> bool:
    """A single later phase adds no spines (they are sized for the target and installed on Day-1)."""
    v = d.get("view")
    return bool(v and v.get("mode") == "only" and v["phase"] > 1)


def view_note(d: Dict[str, Any]) -> str:
    v = d.get("view")
    if not v:
        return ""
    if v.get("mode") == "only":
        return ("%s: adds %s rack(s) and %s %ss (%s-%s of %s %ss) — spines and core were installed on Day-1" % (
            v["label"], format(v["racks_added"], ","), format(v["nodes_added"], ","), node_term(d),
            format(v["nodes_from"] + 1, ","), format(v["nodes_cum"], ","), format(v["nodes_total"], ","),
            node_term(d)))
    return ("%s: %s of %s racks, %s of %s %ss, %d of %d SU(s) started — spines and core shown for the full build" % (
        v["label"], format(v["racks_cum"], ","), format(v["racks_total"], ","), format(v["nodes_cum"], ","),
        format(v["nodes_total"], ","), node_term(d), v["sus_cum"], v["num_su"]))


def _with_banner(svg: str, text: str) -> str:
    """Add a phase-view strip above a diagram (grows the canvas by 30 px)."""
    m = re.match(r'(<svg[^>]*viewBox="0 0 )(\d+(?:\.\d+)?) (\d+(?:\.\d+)?)("[^>]*>)', svg)
    if not m:
        return svg
    w, h = float(m.group(2)), float(m.group(3))
    head = m.group(1) + "%g %g" % (w, h + 30) + m.group(4)
    head = re.sub(r'height="%s"' % re.escape(m.group(3)), 'height="%g"' % (h + 30), head, count=1)
    band = (_r(0, 0, w, 26, "#ecfdf5", "#16a34a", 1, 0) +
            _t(12, 17, "Phase view — " + text, 11.5, "#166534", weight="700"))
    body = svg[m.end():]
    body = body[:body.rfind("</svg>")]
    return head + band + '<g transform="translate(0,30)">' + body + "</g></svg>"


def all_svgs(d: Dict[str, Any]) -> Dict[str, str]:
    out = _all_svgs(d)
    note = view_note(d)
    return {k: _with_banner(v, note) for k, v in out.items()} if note else out


def _all_svgs(d: Dict[str, Any]) -> Dict[str, str]:
    out = {}
    if d.get("layout") and "options" in d["layout"]:
        out["floorplan"] = floorplan_svg(d)
    nets = d["networks"]
    if nets["backend"].get("enabled"):
        out["backend"] = backend_svg(d)
    if nets["frontend"].get("enabled"):
        out["frontend"] = frontend_svg(d, "Front-end / converged storage fabric")
    if nets["storage"].get("enabled") and nets["storage"].get("mode") == "dedicated":
        out["storage"] = ethernet_svg(d, "storage", "Dedicated storage fabric")
    if nets["oob"].get("enabled"):
        out["oob"] = oob_svg(d)
    if (nets.get("inband") or {}).get("enabled"):
        out["inband"] = inband_svg(d)
    return out
