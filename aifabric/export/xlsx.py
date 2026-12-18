"""Excel workbook: Summary, BOM, BOM by network, per-network topology, cabling, checks."""
from __future__ import annotations

import io
from typing import Any, Dict, List

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from ..cabling import end_role

HDR_FILL = PatternFill("solid", fgColor="1F2937")
HDR_FONT = Font(bold=True, color="FFFFFF")
SEC_FONT = Font(bold=True, size=13)
FAIL_FILL = PatternFill("solid", fgColor="FDE2E1")
PASS_FILL = PatternFill("solid", fgColor="E3F6E8")


def _sheet(wb, title: str, headers: List[str], rows: List[List[Any]], widths: List[int] = None):
    ws = wb.create_sheet(title)
    ws.append(headers)
    for c in ws[1]:
        c.fill, c.font = HDR_FILL, HDR_FONT
        c.alignment = Alignment(vertical="center")
    for r in rows:
        ws.append(r)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, h in enumerate(headers, 1):
        w = (widths[i - 1] if widths and i - 1 < len(widths) else
             min(60, max(len(str(h)), *(len(str(r[i - 1])) for r in rows)) + 2) if rows else len(h) + 2)
        ws.column_dimensions[get_column_letter(i)].width = w
    return ws


def to_xlsx(d: Dict[str, Any]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    s, cfg = d["summary"], d["config"]
    ws.append([cfg["project"]["name"] + " — AI network fabric design"])
    ws["A1"].font = Font(bold=True, size=15)
    ws.append(["Generated", d["generated"]])
    if d.get("view"):
        from .svg import view_note
        ws.append(["Phase view", view_note(d) + (". Summary and BOM cover only what this phase adds."
                                                if d["view"].get("mode") == "only" else
                                                ". Summary and BOM cover what is installed through this phase.")])
    ws.append([])
    rows = [["GPU platform", s["platform"]], ["GPUs", s["gpus"]], ["Nodes / trays", s["nodes"]],
            ["Compute racks", s["compute_racks"]], ["Back-end planes", s["backend_planes"]],
            ["Back-end tiers", s["backend_tiers"]], ["Back-end injection bandwidth (Tb/s)", s["backend_bandwidth_tbps"]],
            ["Total switches", s["switch_count"]], ["Switch RU (excl. OOB leaves)", s["switch_ru"]],
            ["Network racks (est.)", s["network_racks"]],
            ["Optics incl. spares", s["optics_total"]], ["Cables incl. spares", s["cables_total"]],
            ["Validation", "PASS" if s["checks_passed"] else "FAIL"]]
    for k, v in s["switches_by_model"].items():
        rows.append(["  %s" % k, v])
    for r in rows:
        ws.append(r)
    ws.append([])
    ws.append(["Assumptions"])
    ws.cell(row=ws.max_row, column=1).font = SEC_FONT
    for a in d["assumptions"] + ["WARNING: " + w for w in d["bom"]["warnings"]]:
        ws.append([a])
    ws.column_dimensions["A"].width = 40
    ws.column_dimensions["B"].width = 50

    # Consolidated BOM with live formulas for totals and prices
    bom = d["bom"]["consolidated"]
    wsb = _sheet(wb, "BOM", ["Section", "Part", "Description", "Qty", "Spares", "Total", "Unit price (USD)",
                             "Ext price (USD)", "Networks", "Scope"], [], [14, 44, 60, 9, 9, 9, 16, 16, 28, 22])
    for i, c in enumerate(bom, start=2):
        wsb.append([c["section"], c["part"], c["description"], c["qty"], c["spares"], "=D%d+E%d" % (i, i),
                    c["unit_price"], '=IF(G%d="","",F%d*G%d)' % (i, i, i), c["networks"], c.get("scope", "")])
    last = len(bom) + 1
    wsb.append([])
    wsb.append(["", "TOTAL (priced lines)", "", "", "", "", "", "=SUM(H2:H%d)" % last])
    wsb.cell(row=wsb.max_row, column=2).font = Font(bold=True)
    wsb.cell(row=wsb.max_row, column=8).font = Font(bold=True)
    for r in range(2, last + 1):
        wsb.cell(row=r, column=7).number_format = '#,##0.00'
        wsb.cell(row=r, column=8).number_format = '#,##0.00'
    wsb.cell(row=wsb.max_row, column=8).number_format = '#,##0.00'

    g = d.get("growth")
    if g:
        geo = g["su"]
        hdr = ["Section", "Part", "Description", "Qty", "Spares", "Total"]
        w = [14, 44, 60, 9, 9, 9]
        rows = [[i["section"], i["part"], i["description"], i["qty"], i["spares"], i["total"]] for i in g["su_bom"]]
        ws = _sheet(wb, "SU BOM", hdr, rows, w)
        ws.insert_rows(1, 2)
        ws["A1"] = "One full scalable unit: %d nodes = %g racks = %d GPUs (%d SUs in the target design)" % (
            geo["su_nodes"], geo["su_racks"], geo["su_gpus"], geo["num_su"])
        ws["A1"].font = Font(bold=True)
        rows = ([["Core (day 1)"] + [""] * 5] +
                [[i["section"], i["part"], i["description"], i["qty"], i["spares"], i["total"]] for i in g["core_bom"]] +
                [["Common (day 1)"] + [""] * 5] +
                [[i["section"], i["part"], i["description"], i["qty"], i["spares"], i["total"]] for i in g["common_bom"]])
        _sheet(wb, "Core & common BOM", hdr, rows, w)
        ph = g["phases"]
        _sheet(wb, "Phase plan", ["Phase", "SUs added", "Racks added", "Nodes added", "SUs total", "Racks total",
                                  "Nodes total", "GPUs total", "Switches added",
                                  "Optics added", "Cables added", "Switches added by model", "Note"],
               [[p["name"], p["sus_added"], p["racks_added"], p["nodes_added"], p["sus_cum"], p["racks_cum"],
                 p["nodes_cum"], p["gpus_cum"], p["switch_count_added"],
                 p["optics_added"], p["cables_added"],
                 ", ".join("%s x%d" % kv for kv in p["switches_added"].items()), p["note"]] for p in ph],
               [22, 10, 11, 11, 10, 11, 11, 11, 14, 13, 13, 60, 40])
        parts = [c["part"] for c in d["bom"]["consolidated"]]
        desc = {c["part"]: (c["section"], c["description"]) for c in d["bom"]["consolidated"]}
        by = [{it["part"]: it["total"] for it in p["items"]} for p in ph]
        rows = [[desc[pt][0], pt] + [b.get(pt, 0) for b in by] + [sum(b.get(pt, 0) for b in by)] for pt in parts]
        _sheet(wb, "Phase BOM", ["Section", "Part"] + ["%s (incl. spares)" % p["name"] for p in ph] + ["All phases"],
               rows, [14, 44] + [18] * len(ph) + [12])

    if d["networks"]["backend"].get("enabled"):
        from ..portmap import BackendPortMap, NIC_COLS, FAB_COLS
        pm = BackendPortMap(d)
        cnt = pm.counts()
        lay = None
        rn, rf, cn, cf = pm.nic_rows(su=1), pm.fabric_rows(su=1), NIC_COLS, FAB_COLS
        if d.get("layout") and "options" in d["layout"]:
            from ..layout import Layout, nic_rows_with_lengths, fabric_rows_with_lengths, NIC_LEN_COLS, FAB_LEN_COLS
            lay = Layout(d)
            rn, rf = nic_rows_with_lengths(lay, su=1), fabric_rows_with_lengths(lay, su=1)
            cn, cf = NIC_COLS + NIC_LEN_COLS, FAB_COLS + FAB_LEN_COLS
        ws = _sheet(wb, "Port map NIC-leaf (SU1)", cn, list(rn),
                    [12, 6, 4, 7, 11, 6, 6, 7, 5, 8, 14, 9, 30, 34, 30, 34, 36])
        ws.insert_rows(1, 2)
        ws["A1"] = ("SU 1 only (every SU repeats this pattern with its own racks and leaves). Full map: %d NIC-leaf "
                    "links in the CSV export." % cnt["nic_leaf"])
        ws["A1"].font = Font(bold=True)
        if cnt["fabric"]:
            ws = _sheet(wb, "Port map fabric (SU1)", cf, list(rf),
                        [12, 6, 16, 16, 9, 18, 9, 8, 30, 30, 30, 30, 36])
            ws.insert_rows(1, 2)
            ws["A1"] = "Uplinks of SU 1 leaves (and their pod's spine uplinks in 3-tier). Full map: %d links in the CSV." % (
                cnt["fabric"])
            ws["A1"].font = Font(bold=True)

    lo = d.get("layout")
    if lo and "options" in lo:
        hl = lo.get("hall_list") or []
        _sheet(wb, "Layout", ["Hall", "Row", "Kind", lo.get("unit") or "SU", "Compute racks", "Network racks",
                              "Node racks"],
               [[r.get("hall", 1), r.get("hall_row", r["row"]), r.get("label") or r["kind"], r["su"] or "",
                 r["compute_racks"], r["network_racks"], r.get("node_racks", 0)]
                for r in sorted(lo["rows"], key=lambda r: (r.get("hall", 1), r.get("hall_row", r["row"])))] +
               [[]] + [["Hall %d (m)" % h["hall"], "%g x %g" % tuple(h["size_m"]),
                        "%s %s-%s" % (lo.get("unit") or "SU", h["sus"][0], h["sus"][-1]) if h["sus"] else "",
                        "", h["compute_racks"], h["network_racks"], h["node_racks"]] for h in hl] +
               [["Hall (m)" if len(hl) <= 1 else "Largest hall (m)", "%g x %g" % tuple(lo["hall_m"])],
                ["Data halls", lo.get("halls", 1)], ["Compute racks", lo["compute_racks"]],
                ["Patch (shuffle) racks", lo["patch_racks"]], ["%s leaf racks" % (lo.get("unit") or "SU"), lo["leaf_racks"]],
                ["Back-end spine racks", lo.get("be_spine_racks", 0)], ["Front-end spine racks", lo.get("fe_spine_racks", 0)],
                ["Service pod leaf racks", lo.get("svc_leaf_racks", 0)], ["Storage network racks", lo.get("storage_net_racks", 0)],
                ["OOB racks (aggregation + core)", lo.get("oob_racks", 0)],
                ["Storage node racks (%d nodes)" % lo.get("storage_nodes", 0), lo.get("storage_racks", 0)],
                ["Control / head node racks (%d nodes)" % lo.get("control_nodes", 0), lo.get("control_racks", 0)]] +
               [[k, ", ".join("%g" % x for x in v) if isinstance(v, list) else v] for k, v in lo["options"].items()],
               [16, 36, 24, 8, 14, 14, 12])
        rows = []
        for rk in lo["racks"]:
            for dv in rk["devices"]:
                rows.append([rk["rack"], rk["kind"], rk.get("hall", 1), rk.get("hall_row", rk["row"]), rk["slot"],
                             rk["su"] or "", dv["u"], dv["ru"], dv["name"], dv["model"]])
        _sheet(wb, "Rack elevations", ["Rack", "Kind", "Hall", "Row", "Slot", lo.get("unit") or "SU", "U (bottom)", "RU",
                                       "Device", "Model"],
               rows, [16, 8, 6, 6, 6, 6, 10, 5, 22, 16])
        bins = sorted({float(b) for v in lo["cable_lengths"].values() for b in v})
        kinds = list(lo["cable_lengths"])
        _sheet(wb, "Cable lengths", ["Length (m)"] + kinds,
               [["%g" % b] + [lo["cable_lengths"][k].get("%g" % b, 0) for k in kinds] for b in bins] +
               [["Total"] + [sum(lo["cable_lengths"][k].values()) for k in kinds]], [12] + [16] * len(kinds))

    _sheet(wb, "BOM by network", ["Network", "Section", "Part", "Description", "Qty", "Notes"],
           [[l["network"], l["section"], l["part"], l["description"], l["qty"], l["notes"]]
            for l in d["bom"]["lines"]], [12, 14, 44, 60, 9, 40])

    nets = d["networks"]
    be = nets["backend"]
    if be.get("enabled"):
        pl = be["plane"]
        rows = [["Planes", be["planes"]], ["Plane design", be["plane_desc"]],
                ["SU nodes / racks / GPUs", "%d / %s / %d" % (be["su_nodes"], "{:g}".format(be["su_racks"]), be["su_gpus"])],
                ["Endpoint speed per plane (G)", be["endpoint_speed"]], ["Uplinks", be["uplinks"]],
                ["Max GPUs at 2 tiers", be["max_gpus_2tier"]], ["Rails per plane", be["rails_per_plane"]], ["Per rack, per rail, per plane", "%d x %dG" % (be["rack_rail_plane_links"], be["endpoint_speed"])],
                ["NIC", be["nic_desc"]],
                ["Endpoints total", be["endpoints_total"]], ["Endpoints per plane", be["endpoints_per_plane"]],
                ["Tiers", pl["tiers"]], ["Leaf model", pl["leaf_model"]], ["Leaves per plane", pl["leaves"]],
                ["Spine model", pl["spine_model"] or "—"], ["Spines per plane", pl["spines"]],
                ["Super-spine model", pl["superspine_model"] or "—"], ["Super-spines per plane", pl["superspines"]],
                ["Pods", pl["pods"]], ["SU nodes", pl["su_nodes"]], ["SUs", pl["num_su"]],
                ["Rails per leaf", pl["rails_per_leaf"]], ["Uplinks per leaf", pl["up_per_leaf"]],
                ["Uplink speed (G)", pl["up_speed"]], ["Links per leaf-spine pair", pl["links_per_leaf_spine"]],
                ["Achieved oversubscription", pl["achieved_oversub"]],
                ["Leaf down ports used (max) / available", "%d / %d" % (pl["leaf_down_ports_used_max"], pl["leaf_down_ports"])],
                ["Spine ports used / available", "%d / %d" % (pl["spine_ports_used"], pl["spine_ports"])]]
        rows += [["Note", n] for n in pl["notes"]]
        _sheet(wb, "Back-end", ["Parameter", "Value"], rows, [40, 90])
        _sheet(wb, "Plane options", ["Option", "Mode", "Planes", "SU racks", "Uplinks", "Tiers", "Leaves", "Spines",
                                     "Super-spines", "Switches", "Optics", "Fibers", "Max GPUs 2-tier",
                                     "Compatible", "Chosen", "Issue / error"],
               [[o["label"], o["mode"], o["planes"], o.get("su_racks", ""), o.get("uplinks", ""), o.get("tiers", ""), o.get("leaves", ""),
                 o.get("spines", ""), o.get("superspines", ""), o.get("switches", ""), o.get("optics", ""),
                 o.get("fibers", ""), o.get("max_gpus_2tier", ""),
                 "" if "error" in o else ("yes" if o["compatible"] else "no"), "yes" if o.get("selected") else "",
                 o.get("error") or "; ".join(o.get("issues", []))] for o in be["options"]],
               [52, 7, 7, 9, 9, 6, 8, 8, 11, 9, 9, 9, 14, 11, 8, 80])
        _sheet(wb, "Switch options", ["Switch", "Generation", "Cooling", "Optics / connector", "Best option",
                                      "Tiers", "Switches", "Rack units", "Optics", "Fibers", "Max GPUs 2-tier",
                                      "Compatible", "In this design", "Issue / error"],
               [[o["model"], o["generation"], o["cooling"], o["optics_desc"], o.get("label", ""), o.get("tiers", ""),
                 o.get("switches", ""), o.get("rack_units", ""), o.get("optics", ""), o.get("fibers", ""),
                 o.get("max_gpus_2tier", ""), "" if "error" in o else ("yes" if o["compatible"] else "no"),
                 "yes" if o["selected"] else "", o.get("error") or o.get("issue", "")]
                for o in be["switch_options"]], [12, 10, 8, 60, 44, 6, 9, 10, 9, 9, 14, 11, 12, 80])
    for key, title in (("frontend", "Front-end"), ("storage", "Storage")):
        n = nets.get(key, {})
        if n.get("enabled") and n.get("mode") != "converged":
            rows = [[c["name"], c["count"], c["ports"], c["speed"], c.get("model", "")] for c in n["classes"]]
            rows += [["Leaves", n["leaves"], "", "", n["leaf_model"]],
                     ["Border leaves", n.get("border_leaves", 0), "", "", n["leaf_model"]],
                     ["Spines", n["spines"], "", "", n["spine_model"] or "collapsed"],
                     ["Super-spines", n.get("superspines", 0), "", "", n["spine_model"] or ""],
                     ["Achieved oversubscription", n["achieved_oversub"], "", "", ""]]
            rows += [["Note", x, "", "", ""] for x in n["notes"]]
            _sheet(wb, title, ["Item", "Count", "Ports", "Speed (G)", "Model / detail"], rows, [36, 12, 8, 10, 70])
    o = nets["oob"]
    if o.get("enabled"):
        _sheet(wb, "OOB", ["Parameter", "Value"],
               [["Management ports total", o["ports"]], ["Compute-rack ports", o["compute_ports"]],
                ["Network-rack / infrastructure ports", o["infra_ports"]], ["Scheme", o.get("scheme", "flat")]] +
               ([["Compute-rack access", "%d x %s" % (o["compute_access"], o["compute_access_model"])]]
                if o.get("scheme") == "tiered" else []) +
               [["%s switches" % s["role"], "%s x%d" % (s["model"], s["qty"])] for s in o["switches"]] +
               [["Console servers", o["console_servers"]]] +
               [["Note", x] for x in o["notes"]], [30, 90])
    ib = nets.get("inband") or {}
    if ib.get("enabled"):
        _sheet(wb, "In-band", ["Parameter", "Value"],
               [["In-band ports", ib["ports"]]] +
               [[s["role"], "%s x%d" % (s["model"], s["qty"])] for s in ib["switches"]] +
               [["Note", x] for x in ib["notes"]], [30, 90])

    cab = []
    for n in nets.values():
        for lg in n.get("links", []):
            cab.append([lg["network"], lg["tier"], lg["note"], end_role(lg["a"], lg["network"]), lg["a"]["model"],
                        lg["a"]["cage"], end_role(lg["b"], lg["network"]), lg["b"]["model"], lg["b"]["cage"],
                        lg["speed"], lg["media"].upper(), lg["links"],
                        lg["multiplier"], lg["links"] * lg["multiplier"], lg["a_ports"] * lg["multiplier"],
                        lg["b_ports"] * lg["multiplier"]])
    _sheet(wb, "Cabling", ["Network", "Tier", "Class", "A end role", "A end", "A cage", "B end role", "B end", "B cage",
                           "Speed (G)", "Media",
                           "Links/plane", "Planes", "Links total", "A ports", "B ports"], cab)

    wsc = _sheet(wb, "Validation", ["Check", "Result", "Detail"],
                 [[c["check"], "PASS" if c["ok"] else "FAIL", c["detail"]] for c in d["checks"]], [50, 10, 110])
    for r in range(2, wsc.max_row + 1):
        wsc.cell(row=r, column=2).fill = PASS_FILL if wsc.cell(row=r, column=2).value == "PASS" else FAIL_FILL

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def bom_summary_xlsx(d: Dict[str, Any]) -> bytes:
    """Workbook with just the web UI's "BOM summary" tab: switches by role, optics and cables by link, per network.
    Each network is a block of rows with three side-by-side (item, qty) column pairs, a Total row when a column
    has more than one item, then a Spares row and an All-networks row, as on the web tab."""
    br = d["summary"].get("by_role") or {"rows": [], "spares": {"switches": 0, "optics": 0, "cables": 0}}
    keys = ("switches", "optics", "cables")
    wb = Workbook()
    ws = wb.active
    ws.title = "BOM summary"
    ws.append([d["config"]["project"]["name"] + " \u2014 BOM summary"])
    ws["A1"].font = Font(bold=True, size=15)
    ws.append(["Generated", d["generated"]])
    note = "Role counts exclude spares; spares are listed in the Spares row."
    if d.get("view"):
        from .svg import view_note
        note = view_note(d) + ". " + note
    ws.append([note])
    ws.append([])
    hdr = ["Network", "Switch role (model)", "Qty", "Optics link", "Qty", "Cables link", "Qty"]
    ws.append(hdr)
    hr = ws.max_row
    for c in ws[hr]:
        c.fill, c.font = HDR_FILL, HDR_FONT
    bold = Font(bold=True)
    for r in br["rows"]:
        cols = [list(r[k]) for k in keys]
        n = max(len(c) for c in cols) or 1
        for i in range(n):
            line = [r["label"] if i == 0 else ""]
            for c in cols:
                line += [c[i]["role"], c[i]["qty"]] if i < len(c) else ["", ""]
            ws.append(line)
        ws.cell(row=ws.max_row - n + 1, column=1).font = bold
        if any(len(c) > 1 for c in cols):
            line = [""]
            for k, c in zip(keys, cols):
                line += ["Total", r[k + "_total"]] if len(c) > 1 else ["", ""]
            ws.append(line)
            for col in range(2, 8):
                ws.cell(row=ws.max_row, column=col).font = bold
    sp = br["spares"]
    ws.append(["Spares", "Spares (not in the switch total)", sp["switches"], "Spares", sp["optics"],
               "Spares", sp["cables"]])
    for col, w in zip("ABCDEFG", (22, 40, 10, 30, 10, 30, 10)):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=hr + 1, min_col=3, max_col=7):
        for c in row:
            if isinstance(c.value, int):
                c.number_format = "#,##0"
    ws.freeze_panes = ws.cell(row=hr + 1, column=1)
    rb = d["summary"].get("rack_blocks") or {}
    if rb.get("blocks"):
        ws.append([])
        ws.append(["Rack blocks (the cluster as sold)"])
        ws.cell(row=ws.max_row, column=1).font = Font(bold=True, size=13)
        ws.append(["Block", "Rack type", "Racks", "Holds", "Qty"])
        for c in ws[ws.max_row]:
            c.fill, c.font = HDR_FILL, HDR_FONT
        for b in rb["blocks"]:
            first = True
            for ln in b["lines"] or [{"type": "\u2014", "racks": 0, "holds": []}]:
                holds = ln["holds"] or [{"item": "", "qty": None}]
                for j, h in enumerate(holds):
                    ws.append(["%d. %s" % (b["n"], b["block"]) if first else "", ln["type"] if j == 0 else "",
                               ln["racks"] if j == 0 else None, h["item"], h["qty"]])
                    if first:
                        ws.cell(row=ws.max_row, column=1).font = bold
                    first = False
        ws.append(["All blocks", "Total racks", rb["total"]])
        for col in (1, 2, 3):
            ws.cell(row=ws.max_row, column=col).font = bold
        for row in ws.iter_rows(min_row=hr + 1, min_col=3, max_col=5):
            for c in row:
                if isinstance(c.value, int):
                    c.number_format = "#,##0"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
