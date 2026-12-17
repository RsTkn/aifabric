"""Markdown design document, CSV BOM and JSON."""
from __future__ import annotations

import csv
import io
import json
from typing import Any, Dict, List


def _table(headers: List[str], rows: List[List[Any]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for r in rows:
        out.append("| " + " | ".join("" if v is None else str(v) for v in r) + " |")
    return "\n".join(out)


def to_markdown(d: Dict[str, Any]) -> str:
    s, cfg, nets = d["summary"], d["config"], d["networks"]
    L: List[str] = []
    L.append("# %s — AI network fabric design" % cfg["project"]["name"])
    if cfg["project"].get("customer"):
        L.append("**Customer:** %s  " % cfg["project"]["customer"])
    L.append("_Generated %s by ai-fabric-designer_\n" % d["generated"])
    if d.get("view"):
        from .svg import view_note
        L.append("> **Phase view — %s.** Summary, BOM and diagrams cover %s; the growth plan (6b) lists "
                 "every phase.\n" % (view_note(d), "only what this phase adds" if d["view"].get("mode") == "only"
                                     else "what is installed through this phase"))

    L.append("## 1. Design summary\n")
    L.append(_table(["Item", "Value"], [
        ["GPU platform", s["platform"]], ["GPUs", s["gpus"]], ["Nodes / trays", s["nodes"]],
        ["Compute racks", s["compute_racks"]],
        ["Back-end", "%d plane(s), %d-tier, %.1f Tb/s injection" % (
            s["backend_planes"], s["backend_tiers"], s["backend_bandwidth_tbps"])],
        ["Switches (all networks)", "%d (%s)" % (s["switch_count"], ", ".join(
            "%s x%d" % (k, v) for k, v in s["switches_by_model"].items()))],
        ["Network racks (est.)", s["network_racks"]],
        ["Optics incl. spares", s["optics_total"]], ["Cables incl. spares", s["cables_total"]],
        ["Validation", "all checks passed" if s["checks_passed"] else "**FAILED — see section 7**"],
    ]))
    br = s.get("by_role")
    if br and br["rows"]:
        def _cell(items, total):
            txt = "<br>".join("%s %s" % (x["role"], "{:,}".format(x["qty"])) for x in items)
            return (txt + "<br>**Total %s**" % "{:,}".format(total)) if len(items) > 1 else (txt or "—")
        rows = [["**%s**" % r["label"]] + [_cell(r[k], r[k + "_total"]) for k in ("switches", "optics", "cables")]
                for r in br["rows"]]
        rows.append(["Spares", "%s (not in the switch total)" % "{:,}".format(br["spares"]["switches"]),
                     "{:,}".format(br["spares"]["optics"]), "{:,}".format(br["spares"]["cables"])])
        L.append("\nSwitches, optics and cables by network and role (spares on the last row):\n")
        L.append(_table(["Network", "Switches by role (model)", "Optics by link", "Cables by link"], rows))

    be = nets["backend"]
    if be.get("enabled"):
        pl = be["plane"]
        L.append("\n## 2. Back-end (scale-out) fabric\n")
        L.append(_table(["Parameter", "Value"], [
            ["NIC", be["nic_desc"]],
            ["Plane design", be["plane_desc"]],
            ["Scalable unit (SU)", "%d nodes = %s racks = %d GPUs" % (be["su_nodes"], "{:g}".format(be["su_racks"]),
                                                                    be["su_gpus"])],
            ["Endpoint speed per plane", "%dG" % be["endpoint_speed"]],
            ["Rails per plane", be["rails_per_plane"]],
            ["Per rack, per rail, per plane", "%d x %dG" % (be["rack_rail_plane_links"], be["endpoint_speed"])],
            ["Uplinks", be["uplinks"]],
            ["Max GPUs at 2 tiers (this option)", "{:,}".format(be["max_gpus_2tier"])],
            ["Endpoints", "%d total, %d per plane" % (be["endpoints_total"], be["endpoints_per_plane"])],
            ["Tiers", pl["tiers"]],
            ["Leaf", "%s x%d per plane" % (pl["leaf_model"], pl["leaves"])],
            ["Spine", "%s x%d per plane" % (pl["spine_model"], pl["spines"]) if pl["spines"] else "—"],
            ["Super-spine", "%s x%d per plane" % (pl["superspine_model"], pl["superspines"])
             if pl["superspines"] else "—"],
            ["Scalable unit", "%d nodes, %d SU(s), %d rail(s) per leaf" % (
                pl["su_nodes"], pl["num_su"], pl["rails_per_leaf"])],
            ["Leaf uplinks", "%d x %dG" % (pl["up_per_leaf"], pl["up_speed"]) if pl["up_per_leaf"] else "—"],
            ["Links per leaf–spine pair", pl["links_per_leaf_spine"] or "—"],
            ["Achieved oversubscription", "%s:1" % pl["achieved_oversub"] if pl["tiers"] > 1 else "n/a"],
            ["Leaf downlink ports used (max)", "%d of %d" % (pl["leaf_down_ports_used_max"], pl["leaf_down_ports"])],
            ["Spine ports used", "%d of %d" % (pl["spine_ports_used"], pl["spine_ports"]) if pl["spines"] else "—"],
        ]))
        L += [""] + ["- " + n for n in be["notes"]]
        L.append("\n### Plane options considered\n")
        L.append(_table(["Option", "Uplinks", "SU racks", "Tiers", "Switches", "Optics", "Max GPUs @2-tier",
                         "Compatible", "Chosen"],
                        [[o["label"], o.get("uplinks", ""), o.get("su_racks", ""), o.get("tiers", ""), o.get("switches", ""), o.get("optics", ""),
                          o.get("max_gpus_2tier", ""), ("yes" if o.get("compatible") else "no") if "error" not in o
                          else "n/a: " + o["error"], "**yes**" if o.get("selected") else ""]
                         for o in be["options"]]))
        L.append("\n### Supermicro switch comparison (leaf = spine, best plane option each)\n")
        L.append(_table(["Switch", "Gen", "Optics / connector", "Best option", "Tiers", "Switches", "RU",
                         "Optics", "Compatible"],
                        [[o["model"], o["generation"], o["optics_desc"], o.get("label", o.get("error", "")),
                          o.get("tiers", ""), o.get("switches", ""), o.get("rack_units", ""), o.get("optics", ""),
                          ("yes" if o.get("compatible") else "no — " + o.get("issue", "")[:90]) if "error" not in o
                          else "n/a"] for o in be["switch_options"]]))

    for key, title in (("frontend", "3. Front-end / converged storage fabric"), ("storage", "4. Storage fabric")):
        n = nets.get(key, {})
        L.append("\n## %s\n" % title)
        if not n.get("enabled"):
            L.append("Not included.")
            continue
        if key == "storage" and n.get("plan"):
            L += _storage_plan(n["plan"])
        if n.get("mode") == "converged":
            L.append("Converged onto the front-end fabric (%d storage nodes)." % n["nodes"])
            continue
        L.append(_table(["Endpoint class", "Count", "Ports", "Speed", "NIC"],
                        [[c["name"], c["count"], c["ports"], "%dG" % c["speed"], c.get("model", "")]
                         for c in n["classes"]]))
        L.append("")
        L.append(_table(["Parameter", "Value"], [
            ["Leaves", "%s x%d (+%d border)" % (n["leaf_model"], n["leaves"], n.get("border_leaves", 0))],
            ["Spines", "%s x%d" % (n["spine_model"], n["spines"]) if n["spines"] else "collapsed (none)"],
            ["Super-spines", "%s x%d" % (n["spine_model"], n["superspines"]) if n.get("superspines") else "—"],
            ["Leaf uplinks", "%d x %dG" % (n["up_per_leaf"], n["up_speed"])],
            ["Achieved oversubscription", "%s:1" % n["achieved_oversub"]],
        ] + ([["Homing", "dual-homed — %s" % n["dual_homing"]]] if n.get("dual_homing") else []) + (
            [["Leaf scope", "back-end SU based — leaf pairs per back-end SU" if n["leaf_scope"] == "su"
              else "port optimized — leaf ports filled across the cluster"]] if n.get("leaf_scope") else []) + [
        ]))
        ch = n.get("design_choice") if key == "frontend" else None
        if ch:
            L += ["", "Front-end design options (%d racks on %d-rack back-end SUs):" % (ch["racks"], ch["su_racks"]), ""]
            L.append(_table(["Design", "Tiers", "Compute leaves", "All leaves", "Spines", "Switches",
                           "Ports used / leaf (avg)", "In use"],
                          [[o["label"], o["tiers"], o["compute_leaves"], o["leaves_total"], o["spines"], o["switches"],
                            "%s / %s" % (o["ports_used_avg"], o["ports_per_leaf"]), "yes" if o["selected"] else ""]
                           for o in ch["options"]]))
        L += [""] + ["- " + x for x in n["notes"]]

    o = nets["oob"]
    L.append("\n## 5. Out-of-band management\n")
    if o.get("enabled"):
        L.append(_table(["Parameter", "Value"], [
            ["Management ports", "%d (compute racks %d, network racks / infrastructure %d)" % (
                o["ports"], o["compute_ports"], o["infra_ports"])],
            ["Scheme", o.get("scheme", "flat")]] +
            ([["Compute-rack access", "%d x %s" % (o["compute_access"], o["compute_access_model"])]]
             if o.get("scheme") == "tiered" else []) +
            ([["Compute-rack uplinks", "%s per rack, dual-homed to an aggregation MC-LAG pair" % o["compute_uplinks"]],
              ["Network-rack uplinks", "%s per %s, dual-homed to an aggregation MC-LAG pair" % (
                  o["network_uplinks"], o["network_access_model"])],
              (["Aggregation -> distribution -> core", "1 x 100G to each switch of a distribution MC-LAG pair "
                "(%d x %s); each distribution switch 1 x 100G to each core switch" % (o["dists"], o["dist_model"])]
               if o.get("dists") else ["Aggregation -> core", "1 x 100G to each core switch (core MC-LAG pair)"]),
              ["MC-LAG peer links", "%d x 100G per pair" % o["mclag_peer_links"]]]
             if o.get("agg_groups") else []) +
            [["%s switches" % s["role"], "%s x%d" % (s["model"], s["qty"])] for s in o["switches"]] +
            [["Console servers", o["console_servers"]]]))
        L += [""] + ["- " + x for x in o["notes"]]
    else:
        L.append("Not included.")

    ib = nets.get("inband") or {}
    if ib.get("enabled"):
        L.append("\n## 5b. In-band management\n")
        L.append(_table(["Parameter", "Value"], [["In-band ports", ib["ports"]]] +
                        [["%s" % s["role"], "%s x%d" % (s["model"], s["qty"])] for s in ib["switches"]]))
        L += [""] + ["- " + x for x in ib["notes"]]

    L.append("\n## 6. Bill of materials (consolidated)\n")
    L.append(_table(["Section", "Part", "Description", "Qty", "Spares", "Total", "Unit $", "Ext $", "Networks"],
                    [[c["section"], c["part"], c["description"], c["qty"], c["spares"], c["total"],
                      c["unit_price"] if c["unit_price"] is not None else "",
                      c["ext_price"] if c["ext_price"] is not None else "", c["networks"]]
                     for c in d["bom"]["consolidated"]]))
    if d["bom"]["unpriced_lines"]:
        L.append("\n_%d line(s) have no price — supply a price list (`--prices`)._" % d["bom"]["unpriced_lines"])

    g = d.get("growth")
    if g:
        geo = g["su"]
        L.append("\n## 6b. Growth plan\n")
        L.append("Scalable unit: %d nodes = %g racks = %d GPUs; %d SU(s) in the target design. %s\n" % (
            geo["su_nodes"], geo["su_racks"], geo["su_gpus"], geo["num_su"], g["policy"]))
        L.append(_table(["Phase", "SUs added", "Racks added", "Nodes added", "Racks total", "Nodes total",
                         "GPUs total", "Switches added", "Optics added", "Cables added"],
                        [[p["name"] + (" (%s)" % p["note"] if p["note"] else ""), p["sus_added"], p["racks_added"],
                          p["nodes_added"], p["racks_cum"], p["nodes_cum"], p["gpus_cum"],
                          "%d (%s)" % (p["switch_count_added"], ", ".join("%s x%d" % kv for kv in p["switches_added"].items())),
                          p["optics_added"], p["cables_added"]] for p in g["phases"]]))
        L.append("\n### BOM for one scalable unit\n")
        L.append(_table(["Section", "Part", "Qty", "Spares", "Total"],
                        [[i["section"], i["part"], i["qty"], i["spares"], i["total"]] for i in g["su_bom"]]))
        L.append("\n### Core and common BOM (day 1)\n")
        L.append(_table(["Block", "Section", "Part", "Qty", "Spares", "Total"],
                        [["Core", i["section"], i["part"], i["qty"], i["spares"], i["total"]] for i in g["core_bom"]] +
                        [["Common", i["section"], i["part"], i["qty"], i["spares"], i["total"]] for i in g["common_bom"]]))

    L.append("\n## 7. Validation\n")
    L.append(_table(["Check", "Result", "Detail"],
                    [[c["check"], "PASS" if c["ok"] else "**FAIL**", c["detail"]] for c in d["checks"]]))

    L.append("\n## 8. Assumptions and items to confirm\n")
    L += ["- " + a for a in d["assumptions"]]
    for w in d["bom"]["warnings"]:
        L.append("- **Warning:** " + w)
    L.append("")
    return "\n".join(L)


def bom_csv(d: Dict[str, Any]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Section", "Part", "Description", "Qty", "Spares", "Total", "Unit price", "Ext price", "Networks"])
    for c in d["bom"]["consolidated"]:
        w.writerow([c["section"], c["part"], c["description"], c["qty"], c["spares"], c["total"],
                    c["unit_price"] if c["unit_price"] is not None else "",
                    c["ext_price"] if c["ext_price"] is not None else "", c["networks"]])
    return buf.getvalue()


def to_json(d: Dict[str, Any]) -> str:
    return json.dumps(d, indent=2, default=str)


def _g(v):
    return "{:,.0f}".format(v) if v >= 100 else ("%.2f" % v).rstrip("0").rstrip(".")


def _storage_plan(p):
    """Storage sizing from the per-GPU bandwidth target, plus the design guidelines."""
    L = ["### Storage sizing", "",
         ("Storage nodes sized from the %s tier (%s)." % (p["tier"], p["tier_use"])) if p["sizing"] == "per_gpu"
         else "Fixed storage node count; checked against the target.", ""]
    rows = [
        ["Target per GPU (read / write)", "%s / %s GB/s" % (_g(p["read_gbps_per_gpu"]), _g(p["write_gbps_per_gpu"]))],
        ["Cluster target (read / write)", "%s / %s GB/s for %s GPUs" % (_g(p["need_read_gbps"]), _g(p["need_write_gbps"]),
                                                                       "{:,}".format(p["gpus"]))],
        ["Per storage node (read / write, sustained)", "%s / %s GB/s; NIC line rate %s GB/s" % (
            _g(p["node_read_gbps"]), _g(p["node_write_gbps"]), _g(p["node_link_gbps"]))],
        ["Nodes needed (read / write / minimum)", "%d / %d / %d" % (p["nodes_by_read"], p["nodes_by_write"], p["min_nodes"])],
        ["Storage nodes", str(p["nodes"])],
        ["Delivered (read / write)", "%s / %s GB/s = %s / %s GB/s per GPU" % (
            _g(p["delivered_read_gbps"]), _g(p["delivered_write_gbps"]),
            _g(p["delivered_read_per_gpu"]), _g(p["delivered_write_per_gpu"]))],
        ["Network ceiling per GPU", "%s GB/s (%s, line rate)" % (_g(p["nic_ceiling_per_gpu"]), p["nic"])],
    ]
    ck = p.get("checkpoint")
    if ck:
        rows.append(["Checkpoint", "%sB params x %s B = %s TB; write %s s, restore %s s" % (
            _g(ck["params_b"]), _g(ck["bytes_per_param"]), _g(ck["size_tb"]), ck["write_s"], ck["restore_s"])])
    L.append(_table(["Parameter", "Value"], rows))
    for w in p["warnings"]:
        L.append("\n> **Warning:** " + w)
    L += ["", "### Storage design guidelines", ""]
    L += ["%d. **%s.** %s" % (i + 1, h, t) for i, (h, t) in enumerate(p["guidelines"])]
    L.append("")
    return L
