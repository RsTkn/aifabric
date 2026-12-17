"""A-end to B-end cabling chains for the web Cabling tab and the Cabling sheet.

Each link group becomes one chain:  A end (role, model, port, optic) -> cable segment(s) -> optional shuffler ->
cable segment(s) -> B end. Quantities come from the same optics/cable line items as the BOM
(optics.items_for_link_group), so they match the BOM before spares and before the split into cable lengths.

When a link has a shuffler (MMC-16 shuffler box, shuffle cassette, shuffler trunk or the leaf-spine MMC-16
shuffler cable), the chain also carries the wiring of one example shuffler: which input leg goes to which output.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .optics import fmt_speed, items_for_link_group

NET_LABEL = {"backend": "Back-end", "frontend": "Front-end", "storage": "Storage", "inband": "In-band",
             "oob": "OOB"}
TIER_LABEL = {"nic-leaf": "NIC – leaf", "leaf-spine": "Leaf – spine",
              "spine-superspine": "Spine – super-spine", "border-edge": "Border – edge router",
              "node-access": "Node – access", "access-agg": "Access – aggregation",
              "agg-core": "Aggregation – core", "leaf-agg": "Access – aggregation",
              "agg-dist": "Aggregation – distribution", "dist-core": "Distribution – core",
              "device-leaf": "Device – OOB switch", "mclag-peer": "MC-LAG peer links"}
SWITCH_ROLE = {"leaf": "Leaf", "spine": "Spine", "super-spine": "Super-spine", "border-leaf": "Border leaf",
               "control-leaf": "Control leaf", "storage-leaf": "Storage leaf", "service-leaf": "Service leaf",
               "inband-access": "In-band access", "inband-agg": "In-band aggregation",
               "inband-core": "In-band core", "oob-access": "OOB access", "oob-leaf": "OOB access",
               "oob-agg": "OOB aggregation", "oob-net-agg": "OOB network-rack agg", "oob-dist": "OOB distribution",
               "oob-core": "OOB core", "oob-agg/core": "OOB agg / core"}


def end_role(end: Dict[str, Any], network: str = "") -> str:
    """Short role for a link end: Host, Leaf, Spine, Super-spine, Border leaf, OOB access, Edge router ..."""
    kind, label = end.get("kind"), str(end.get("label") or "")
    if kind == "nic":
        return "Host"
    if kind == "switch":
        role = SWITCH_ROLE.get(label, label.replace("-", " ").capitalize())
        if network == "storage" and label in ("leaf", "spine"):
            role = "Storage " + role.lower()
        return role
    low = label.lower()
    if "edge router" in low:
        return "Edge router"
    if "oob access" in low:
        return "OOB access (rack)"
    return "Device"


def end_detail(end: Dict[str, Any]) -> str:
    """What sits at the end, under the role: 'GPU NIC', 'Storage nodes', 'BMC / mgmt port' ..."""
    if end.get("kind") == "nic" and end.get("label") != end.get("model"):
        return str(end.get("label") or "")
    return ""


def _port(end: Dict[str, Any]) -> str:
    p = "%s %s" % (end["cage"], fmt_speed(int(end["port_speed"])))
    if end.get("connector"):
        p += " (%s)" % end["connector"]
    return p


def _wiring_box(sh: Dict[str, Any], lane_gbps: int) -> Dict[str, Any]:
    """One MMC-16 shuffler box: each Y cable (2 trays, same rail) in, one MMC-16 per plane (or half plane) out.
    Same rule as the port map: tray t, leg l -> input t // 2, output l * outs_per_plane + t * lanes / lanes_per_out."""
    T, lpl, opp, lcl = sh["group_nodes"], sh["lanes_per_leg"], sh["outs_per_plane"], sh["leaf_conn_lanes"]
    legs = max(sh["sw_conns"] // max(opp, 1), 1)
    pairs: Dict[tuple, int] = {}
    for t in range(T):
        for leg in range(legs):
            key = (t // 2, leg * opp + t * lpl // lcl)
            pairs[key] = pairs.get(key, 0) + lpl
    ins = ["Y cable %d · trays %d–%d" % (i + 1, 2 * i + 1, 2 * i + 2) for i in range(sh["nic_conns"])]
    outs = []
    for o in range(sh["sw_conns"]):
        leg, half = divmod(o, opp)
        outs.append("Plane %d leaf%s" % (leg + 1, (" · trays %d–%d" % (half * T // opp + 1,
                                                                                  (half + 1) * T // opp))
                                               if opp > 1 else ""))
    return {"kind": "box", "title": "Inside one %s shuffle cassette (%d per MMC-16 shuffler box)" % (
                sh["size"], sh.get("per_box") or 1), "conn": sh.get("sw_conn") or "MMC-16",
            "in_title": "Tray side (one rail, %d trays)" % T, "out_title": "Leaf side (CPO MMC-16 ports)",
            "ins": ins, "outs": outs,
            "wires": [{"a": i, "b": o, "label": "%d x %dG" % (n, lane_gbps)} for (i, o), n in sorted(pairs.items())],
            "note": "Each Y cable joins the same NIC port (rail) on 2 trays. Each tray sends %d x %dG to every plane "
                    "it serves; every output fills one %d-lane MMC-16 leaf port. Plane numbers are within the "
                    "NIC's plane group." % (lpl, lane_gbps, lcl)}


def _wiring_fabric(fs: Dict[str, Any]) -> Dict[str, Any]:
    k = fs["k"]
    return {"kind": "cable", "title": "Inside one MMC-16 shuffler cable %s" % fs["size"],
            "in_title": "Leaf side (same uplink port on %d leaves)" % k,
            "out_title": "Spine side (same port on %d spines)" % k,
            "ins": ["Leaf %d · uplink port u" % (i + 1) for i in range(k)],
            "outs": ["Spine %d · port" % (j + 1) for j in range(k)],
            "wires": [{"a": i, "b": j, "label": fmt_speed(fs["leg_speed"])} for i in range(k) for j in range(k)],
            "note": "Each 1.6T leaf uplink runs as %d x %s: one leg to each of the %d spines, and each spine port "
                    "takes one leg from each of the %d leaves." % (k, fmt_speed(fs["leg_speed"]), k, k)}


def _wiring_generic(sh: Dict[str, Any], what: str, lane_gbps: int) -> Dict[str, Any]:
    k_in, k_out = sh["nic_conns"], sh["sw_conns"]
    leg = "%d x %dG" % (sh["lanes_per_leg"], lane_gbps) if sh["lanes_per_leg"] > 1 else "%dG" % lane_gbps
    return {"kind": "generic", "title": "Inside one %s %s" % (what, sh["size"]), "conn": sh.get("sw_conn") or "MPO-12",
            "in_title": "NIC side (MPO-12 per NIC port)",
            "out_title": "Leaf side (one %s per plane)" % (sh.get("sw_conn") or "MPO-12"),
            "ins": ["NIC port %d" % (i + 1) for i in range(k_in)],
            "outs": ["Plane %d leaf" % (j + 1) for j in range(k_out)],
            "conns_per_port": sh.get("conns_per_leaf_port", 1), "lanes_per_conn": sh["leaf_conn_lanes"],
            "wires": [{"a": i, "b": j, "label": leg} for i in range(k_in) for j in range(k_out)],
            "note": "Each NIC port (one MPO-12, %d x %dG) sends one %s leg to every plane; each leaf-side %s takes one "
                    "leg from each of the %d NIC ports." % (sh["lanes_per_leg"] * k_out, lane_gbps, leg,
                                                             sh.get("sw_conn") or "MPO-12", k_in)}


def link_chain(lg: Dict[str, Any], style: str = "2xdr4") -> Dict[str, Any]:
    """A -> B chain for one link group, with per-segment parts and totals (before spares)."""
    items, _ = items_for_link_group(lg, style)
    a, b, net = lg["a"], lg["b"], lg["network"]
    optics = [x for x in items if x["section"] == "Optics"]
    cables = [x for x in items if x["section"] == "Cables"]

    def side_of(x: Dict[str, Any]) -> str:
        n = str(x.get("notes") or "")
        if "(shuffle) \u2014 " in n:          # shuffle lines: "— NIC side", "— tray side", "— leaf side"
            return "b" if n.endswith("leaf side") else "a"
        if a["label"] != b["label"]:
            if n.endswith("— %s side" % a["label"]):
                return "a"
            if n.endswith("— %s side" % b["label"]):
                return "b"
        return ""

    a_opt = b_opt = None
    for x in optics:
        s = side_of(x) or ("a" if a_opt is None else "b")
        if s == "a" and a_opt is None:
            a_opt = x
        else:
            b_opt = x
    harness = {"a": None, "b": None}
    segs_a: List[Dict[str, Any]] = []   # from A towards the middle
    segs_b: List[Dict[str, Any]] = []   # from the middle towards B
    middle: Optional[Dict[str, Any]] = None
    single: List[Dict[str, Any]] = []
    for x in cables:
        part, lk = x["part"], x.get("len_kind")
        if "harness" in part:
            s = side_of(x) or ("a" if harness["a"] is None else "b")
            harness[s] = x
        elif "shuffler box" in part or "shuffle cassette" in part:
            middle = x
        elif lk == "nic":
            segs_a.append(x)
        elif lk == "sw":
            segs_b.append(x)
        else:
            single.append(x)

    def seg(x: Dict[str, Any]) -> Dict[str, Any]:
        return {"part": x["part"], "qty": x["qty"], "desc": x.get("description", "")}

    chain: List[Dict[str, Any]] = []
    if harness["a"]:
        chain.append(dict(seg(harness["a"]), kind="harness"))
    if middle:
        chain += [dict(seg(x), kind="cable") for x in segs_a]
        chain.append(dict(seg(middle), kind="shuffler"))
        chain += [dict(seg(x), kind="cable") for x in segs_b]
    else:
        fs = lg.get("fabric_shuffle")
        for x in segs_a + single + segs_b:
            chain.append(dict(seg(x), kind="shuffler-cable" if fs or "shuffler" in x["part"].lower() else "cable"))
    if harness["b"]:
        chain.append(dict(seg(harness["b"]), kind="harness"))

    wiring = None
    sh, fs = lg.get("shuffle"), lg.get("fabric_shuffle")
    if sh and sh.get("form") == "box":
        wiring = _wiring_box(sh, int(a.get("lane_gbps") or b.get("lane_gbps") or 100))
    elif sh and sh.get("form") == "trunk":
        wiring = _wiring_generic(sh, "shuffler trunk cable", int(a.get("lane_gbps") or 100))
    elif sh and sh.get("form") not in ("ydirect",):
        wiring = _wiring_generic(sh, "fiber shuffle cassette", int(a.get("lane_gbps") or 100))
    elif fs:
        wiring = _wiring_fabric(fs)

    m = lg["multiplier"]
    planes = " · %d planes" % m if m > 1 else ""
    shufflers = sum(c["qty"] for c in chain if c["kind"] in ("shuffler", "shuffler-cable"))
    return {
        "network": net, "net_label": NET_LABEL.get(net, net), "tier": lg["tier"],
        "tier_label": TIER_LABEL.get(lg["tier"], lg["tier"]), "note": lg.get("note") or "",
        "links": lg["links"] * m, "speed": lg["speed"], "media": lg["media"].upper(),
        "headline": "%s x %s%s" % (format(lg["links"] * m, ","), fmt_speed(int(lg["speed"])), planes),
        "a": {"role": end_role(a, net), "detail": end_detail(a), "model": a["model"], "port": _port(a),
              "optic": a_opt["part"] if a_opt else ("CPO faceplate" if a["cage"] == "CPO" else ""),
              "ports": lg.get("a_total", lg["a_ports"] * m)},
        "b": {"role": end_role(b, net), "detail": end_detail(b), "model": b["model"], "port": _port(b),
              "optic": b_opt["part"] if b_opt else ("CPO faceplate" if b["cage"] == "CPO" else ""),
              "ports": lg.get("b_total", lg["b_ports"] * m)},
        "chain": chain, "wiring": wiring, "shufflers": shufflers,
        "cassettes": sh["count"] if sh and sh.get("form") == "box" else 0,
        "per_box": sh.get("per_box") if sh and sh.get("form") == "box" else 0,
        "cables": sum(c["qty"] for c in chain if c["kind"] in ("cable", "harness")),
    }


def _port_no(p: Any) -> str:
    return str(p).split("/")[0]


def _name_example(d: Dict[str, Any], chains: List[Dict[str, Any]]) -> None:
    """Put real names on the back-end example shufflers: the first shuffler of SU 1 in the port map, with its trays
    and OSFP ports on the host side and its planes, leaves and leaf ports on the leaf / spine side."""
    be = [c for c in chains if c["network"] == "backend" and c["wiring"]]
    if not be:
        return
    from .portmap import BackendPortMap, FAB_COLS, NIC_COLS
    try:
        pm = BackendPortMap(d)
    except Exception:          # the drawing keeps its generic labels if the port map cannot be built
        return
    for c in be:
        w = c["wiring"]
        if c["tier"] == "nic-leaf":
            box, nodes, ins, outs = None, [], {}, {}
            for row in pm.nic_rows(su=1):
                x = dict(zip(NIC_COLS, row))
                if not x["shuffle"]:
                    return
                if x["node"] not in nodes:
                    nodes.append(x["node"])
                    if len(nodes) > 16:
                        break
                box = box or x["shuffle"]
                if x["shuffle"] != box:
                    continue
                i, o = int(x["shuffle_in"]) - 1, int(x["shuffle_out"] or x["nic_leg"] or 1) - 1
                t = "Tray %s \u00b7 %s (%s)" % (x["node"], x["nic_port"], x["nic"])
                ins.setdefault(i, [])
                if t not in ins[i]:
                    ins[i].append(t)
                conn = w["conn"]
                if w.get("conns_per_port", 1) > 1:       # e.g. 1.6T OSFP1600 port = 2 x MPO-12 (4 lanes each)
                    lane = int(str(x["leaf_port"]).split("/")[1]) if "/" in str(x["leaf_port"]) else 1
                    conn += " #%d" % ((lane - 1) // w["lanes_per_conn"] + 1)
                outs.setdefault(o, "Plane %s \u00b7 Leaf %s\nport %s (%s)" % (x["plane"], x["leaf"],
                                                                            _port_no(x["leaf_port"]), conn))
            if not box or len(ins) != len(w["ins"]) or len(outs) != len(w["outs"]):
                continue
            head = "Y cable" if w["kind"] == "box" else "NIC port"
            w["ins"] = ["%s %d\n" % (head, i + 1) + "\n".join(ins[i]) for i in range(len(w["ins"]))]
            w["outs"] = [outs[o] for o in range(len(w["outs"]))]
            w["title"] += " \u00b7 example: %s" % box
            if w["kind"] == "box":
                try:                                           # which shuffler box holds it (filled per SU)
                    sh = [l for l in d["networks"]["backend"]["links"] if l["tier"] == "nic-leaf"][0]["shuffle"]
                    _, su, r, g, i = box.split("-")
                    nper = -(-int(d["networks"]["backend"]["su_nodes"]) // sh["group_nodes"])
                    idx = ((int(r[1:]) - 1) * int(d["networks"]["backend"]["nic_groups"]) + int(g[1:]) - 1) * nper \
                        + int(i) - 1
                    w["title"] += " in shuffler box SHB-%s-%02d" % (su, idx // sh["per_box"] + 1)
                except Exception:
                    pass
            w["note"] = w["note"].replace(" Plane numbers are within the NIC's plane group.", "")
            w["in_title"] = "Host side (rail %s, %d trays)" % (box.split("-R")[1].split("-")[0],
                                                               len({t for v in ins.values() for t in v}))
        elif c["tier"] == "leaf-spine":
            cab, ins, outs, n = None, [], [], 0
            for row in pm.fabric_rows(su=1):
                x = dict(zip(FAB_COLS, row))
                n += 1
                if n > 4096 or not x["shuffle"]:
                    break
                cab = cab or x["shuffle"]
                if x["shuffle"] != cab:
                    continue
                a = "Plane %s \u00b7 Leaf %s\nuplink port %s" % (x["plane"], x["a_device"], _port_no(x["a_port"]))
                b = "Plane %s \u00b7 Spine %s\nport %s" % (x["plane"], x["b_device"], _port_no(x["b_port"]))
                if a not in ins:
                    ins.append(a)
                if b not in outs:
                    outs.append(b)
            if cab and len(ins) == len(w["ins"]) and len(outs) == len(w["outs"]):
                w["ins"], w["outs"] = ins, outs
                w["title"] += " \u00b7 example: %s" % cab


def cabling_plan(d: Dict[str, Any]) -> List[Dict[str, Any]]:
    style = (d.get("config", {}).get("backend") or {}).get("optics_style", "2xdr4")
    out = []
    for n in d["networks"].values():
        if not n.get("enabled", True):
            continue
        for lg in n.get("links", []):
            out.append(link_chain(lg, style))
    _name_example(d, out)
    return out
