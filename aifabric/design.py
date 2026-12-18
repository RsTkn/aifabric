"""Top-level design: resolve inputs, size every network, build the BOM, validate."""
from __future__ import annotations

import copy
import datetime
import math
import re
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

from .catalog import Catalog, CatalogError
from .clos import DesignError, ceil_div, leaf_plan, link_group, nic_end, plane_capacity, \
    size_backend_plane, size_ethernet_fabric, spine_group, su_nodes_for, switch_end
from .growth import build_growth, lines_through
from .optics import fmt_speed, items_for_link_group

DEFAULTS: Dict[str, Any] = {
    "project": {"name": "AI Fabric", "customer": "", "author": ""},
    "cluster": {"platform": "hgx-h100", "gpus": None, "nodes": None, "racks": None,
                "nodes_per_rack": None, "overrides": {}},
    # leaf/spine None -> platform default_backend (TH5 SSE-T8164 unless the platform says otherwise)
    # planes: "auto" or an integer
    # plane_mode: auto | port (split each NIC port) | nic (split NICs) | hybrid (both, e.g. Helios 2 NICs x 4)
    # uplink_speed: auto | native | match (break uplinks out to endpoint speed for more radix)
    # optics_style: 2xdr4 (twin MPO-12) | dr8 (MPO-16) for 8-lane point-to-point links
    # cabling: auto | shuffle | harness — multiplane NIC-to-leaf cabling (auto = shuffle cassettes when possible)
    # shuffle_form: trunk (shuffler trunk cable, no rack space; default) | cassette (patch-panel cassettes + jumpers)
    # fabric_cabling: auto | harness — CPO leaf uplinks split k ways use k x k MMC-16 leaf-spine shuffler cables (auto)
    # shuffle_box: auto | N — CPO (MMC-16) leaves with 2-NIC OSFP cages: an N x N MMC-16 shuffler box per 2N trays of
    #   one rail: MMC-16 to 2x MPO-8 Y cable joins one NIC port on 2 trays, a box takes N Y cables (2N trays), straight
    #   MMC-16 cable box -> leaf (0 = off). auto = 4x4 (8 trays) at 4 and 8 planes; at 2 planes the Y cable goes
    #   straight to the leaf (no box)
    # shuffles_per_box: N x N shuffle cassettes held by one MMC-16 shuffler box (1RU = 16 x 4x4); boxes are filled
    #   per SU, so each SU's last box may be part full
    # uplink_speed may also be a number (e.g. 800): break leaf uplinks out to exactly that speed
    "backend": {"enabled": True, "leaf": None, "spine": None, "superspine": None, "cabling": "auto",
                "shuffle_form": "trunk", "shuffle_box": "auto", "shuffles_per_box": 16,
                "planes": "auto", "plane_mode": "auto", "uplink_speed": "auto",
                "oversubscription": 1.0, "rail_optimized": True,
                "nic_media": "dr", "fabric_media": "dr", "speed": None, "optics_style": "2xdr4"},
    # scalable unit: align = rack (round SU down to whole racks) | node; racks_per_su forces a size
    "su": {"align": "rack", "racks_per_su": None},
    # leaf_scope: su (default: back-end SU based — front-end leaves per back-end SU, racked with the SU's back-end
    #   leaves) | cluster (port optimized — pack endpoints onto the fewest leaves). service_leaves: dedicated (default; storage / control nodes on their own leaf pairs) |
    #   shared (on the compute leaves). edge_routers: external routers on the border leaves (links in the BOM).
    "frontend": {"enabled": True, "leaf": "SSE-T8164", "spine": "SSE-T8164", "oversubscription": 1.0,
                 "dual_homed": True, "nic_media": "dr", "fabric_media": "dr", "border_leaves": 2,
                 "leaf_scope": "su", "service_leaves": "dedicated", "edge_routers": 0,
                 "edge_links_per_border": 1, "edge_speed": 400,
                 "extra_endpoints": [
                     {"name": "Head / login / service nodes", "count": 4, "ports": 2, "speed": 200,
                      "cage": "QSFP112", "lane_gbps": 100}]},
    # sizing: fixed (default) = use "nodes" as given | per_gpu = storage nodes from a per-GPU bandwidth target (tier, or custom GB/s per GPU)
    #   and the sustained GB/s one storage node delivers (node_read_gbps / node_write_gbps: an assumption, use the
    #   storage vendor's figure). checkpoint_params_b: model size in billions of
    #   parameters (0 = skip) for checkpoint write / restore times.
    "storage": {"enabled": True, "mode": "converged", "nodes": 8, "ports_per_node": 2, "speed": 400,
                "cage": "QSFP112", "lane_gbps": 100, "model": "Storage node NIC",
                "leaf": "SSE-T8164", "spine": "SSE-T8164", "oversubscription": 1.0,
                "nic_media": "dr", "fabric_media": "dr", "nodes_per_rack": 8,
                "sizing": "fixed", "tier": "good", "read_gbps_per_gpu": 1.0, "write_gbps_per_gpu": 0.5,
                "node_read_gbps": 40.0, "node_write_gbps": 20.0, "min_nodes": 4,
                "checkpoint_params_b": 0, "checkpoint_bytes_per_param": 16},
    # scheme: flat (OOB leaves in compute racks + one aggregation pair) | tiered (rack-integrated access in
    #   compute racks -> compute aggregation pairs; one access switch per network rack -> network aggregation
    #   pairs; both into an OOB core pair)
    "oob": {"enabled": True, "scheme": "tiered", "leaf": "SSE-G3748", "agg": "SSE-F3648", "reserve_ports_per_leaf": 4,
            "max_racks_per_leaf": 4, "uplinks_per_leaf": 2, "uplink_media": "sr",
            "console_servers": True,
            # compute_access: auto -> rack-integrated OOB switch on rack-scale systems (GB200/GB300 NVL72,
            # Vera Rubin NVL144, Helios), else one SSE-G3850 per compute rack (HGX / OAM servers); or name one
            "compute_access": "auto",
            # tiered: rack OOB switch dual-homed (1 x 100G to each switch of an aggregation MC-LAG pair);
            # aggregation dual-homed to the core MC-LAG pair (1 x 100G to each core); peer links per pair
            "compute_access_uplinks": 2, "compute_access_speed": 100, "compute_agg": "SSE-C4632SB",
            "network_access": "SSE-G3850", "network_access_per_rack": 1, "network_access_uplinks": 2,
            # more aggregation switches than the core pair has ports -> a distribution tier of MC-LAG pairs
            # (dist model, default the aggregation model) between aggregation and core, all dual-homed at 100G
            "network_agg": "SSE-C4632SB", "core": "SSE-C4632SB", "core_count": 2, "dist": None,
            "mclag_peer_links": 2, "peer_link_media": "dac"},
    # in-band management: per-node 1/10G ports -> access (packed) -> aggregation pairs -> core pair
    "inband": {"enabled": False, "access": "SSE-F3648", "reserve_ports_per_access": 0, "uplinks_per_access": 2,
               "agg": "SSE-C4632SB", "core": "SSE-C4632SB", "core_count": 2, "media": "sr"},
    # leaf_rack_switches / core_rack_switches: per-rack switch limits for SU leaf racks and core racks
    "network_racks": {"max_switches_per_rack": 8, "usable_ru": 42, "leaf_rack_switches": None,
                      "core_rack_switches": None},
    "spares": {"optics_pct": 5.0, "cables_pct": 2.0, "switch_per": 20},
    "include_nics": False,
    "sonic_license_term": "3-yr",
    # layout: hall model for rack positions and cable lengths (see aifabric/layout.py DEFAULTS)
    "layout": {},
    # growth: phases [{name, sus|racks|nodes}] or unit (sus|racks|nodes) + initial + step; default = one full build
    "growth": {"phases": None, "unit": "sus", "initial": None, "step": None, "initial_sus": None, "step_sus": None,
               "view": None},   # view: N = summary / BOM / topology through phase N; "N only" = what phase N adds; None = full build
}


def deep_merge(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k != "overrides":
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


# ---------------------------------------------------------------------------

def resolve_cluster(cfg: Dict[str, Any], cat: Catalog) -> Dict[str, Any]:
    c = cfg["cluster"]
    p = cat.platform(c["platform"], c.get("overrides"))
    nic = p.get("backend_nic") or {}
    for v in nic.pop("variants", None) or []:      # e.g. Helios with 3 Vulcano per GPU: 3 plane groups
        if int(v.get("count", 0)) == int(nic.get("count", 0)):
            nic.update(v)
    if c.get("nodes_per_rack"):
        p["nodes_per_rack"] = int(c["nodes_per_rack"])
    gpn, npr = int(p["gpus_per_node"]), int(p["nodes_per_rack"])
    if c.get("nodes"):
        nodes = int(c["nodes"])
    elif c.get("racks"):
        nodes = int(c["racks"]) * npr
    elif c.get("gpus"):
        nodes = ceil_div(int(c["gpus"]), gpn)
    else:
        raise DesignError("cluster needs one of: gpus, nodes, racks")
    if p.get("rack_scale") and nodes % npr:
        nodes = ceil_div(nodes, npr) * npr       # rack-scale systems ship as whole racks
    racks = ceil_div(nodes, npr)
    return {"platform": p, "nodes": nodes, "gpus": nodes * gpn, "racks": racks,
            "gpus_per_node": gpn, "nodes_per_rack": npr}


def _switch_inventory(net: str, role: str, model: Optional[str], qty: int, inv: List[Dict[str, Any]]):
    if model and qty:
        inv.append({"network": net, "role": role, "model": model, "qty": qty})


# ---------------------------------------------------------------------------

def _pick_nic_lane(nic: Dict[str, Any], leaf_lane: int) -> Dict[str, Any]:
    nic = dict(nic)
    opts = [int(x) for x in nic.get("lane_options") or [nic.get("lane_gbps", 100)]]
    nic["lane_options"] = opts
    nic["lane_gbps"] = leaf_lane if leaf_lane in opts else opts[0]
    return nic


def _backend_switches(b, cat, p):
    dflt = p.get("default_backend") or {}
    leaf = cat.switch(b.get("leaf") or dflt.get("leaf") or "SSE-T8164")
    spine = cat.switch(b.get("spine") or dflt.get("spine") or leaf.model)
    ss = cat.switch(b.get("superspine") or spine.model)
    return leaf, spine, ss


def _plane_label(G: int, S: int, speed: int, rails: int) -> str:
    P = G * S
    if P == 1:
        return "1 plane"
    if G == 1:
        return "%d planes, NIC port split %dx%dG" % (P, S, speed)
    if S == 1:
        return "%d planes = %d port groups, each port to 1 plane at %dG" % (P, G, speed)
    return "%d planes = %d port groups x each port to %d planes at %dG" % (P, G, S, speed)


def _plane_mode(G: int, S: int) -> str:
    if G * S == 1:
        return "single"
    if G == 1:
        return "port"
    if S == 1:
        return "nic"
    return "hybrid"


def shuffle_spec(b: Dict[str, Any], cl: Dict[str, Any], nic: Dict[str, Any], plane: Dict[str, Any],
                 G: int, S: int) -> Optional[Dict[str, Any]]:
    """Fiber shuffle cassettes for NIC ports split across planes.

    A NIC port is one MPO-12 (4 lanes, DR4). Its S legs go to S planes. A leaf connector carries the same plane's
    legs from several nodes: 4 lanes on a pluggable dual-MPO port (MPO-12), 8 lanes on a CPO MMC-16 port.
    One cassette = S switch-side connectors x k NIC-side connectors, k = legs per switch connector.
      pluggable: 4 planes 2x2, 8 planes 4x4      CPO MMC-16: 4 planes 2x4, 8 planes 4x8
    """
    mode = (b.get("cabling") or "auto").lower()
    if mode == "harness":
        return None
    box = box_spec(b, cl, nic, plane, G, S)
    if box and box.get("fits"):
        return box
    if S < 2:
        return None
    if plane["tiers"] < 2 or plane["rails_per_leaf"] > 1 or not b.get("rail_optimized", True):
        return None
    nl = [l for l in plane["links"] if l["tier"] == "nic-leaf"][0]
    leaf = nl["b"]
    n_lane = int(nic.get("lane_gbps", 100))
    ln = int(nic["speed"]) // n_lane                       # lanes per NIC port (one MPO-12)
    if ln != 4 or ln % S or nl["media"] in ("aoc", "dac"):
        return None
    lpl = ln // S                                          # lanes per leg
    lp = leaf["port_speed"] // leaf["lane_gbps"]           # lanes per leaf port
    if leaf["cage"] == "CPO":
        ls, sw_conn = lp, leaf.get("connector") or "MMC-16"
    else:
        if lp % 4:
            return None
        ls, sw_conn = 4, "MPO-12"
    if ls % lpl or leaf["lane_gbps"] != n_lane:
        return None
    k = ls // lpl                                          # legs per switch connector = NIC ports per cassette
    if leaf["split"] % k:
        return None
    nodes, su_nodes, num_su = cl["nodes"], plane["su_nodes"], plane["num_su"]
    per_rail_group = 0
    for i in range(num_su):
        n_i = min(su_nodes, nodes - i * su_nodes)
        per_rail_group += ceil_div(n_i, k)
    rails = int(nic["count"]) // G
    count = per_rail_group * rails * G
    form = str(b.get("shuffle_form") or "trunk").lower()
    return {"box_unfit": box["need"] if box else None, "size": "%dx%d" % (S, k), "form": "trunk" if form == "trunk" else "cassette",
            "sw_conns": S, "nic_conns": k, "sw_conn": sw_conn, "lanes_per_leg": lpl,
            "count": count, "nic_jumpers": nodes * int(nic["count"]), "sw_jumpers": count * S,
            "leaf_conn_lanes": ls, "conns_per_leaf_port": lp // ls, "group_nodes": k}


def box_spec(b: Dict[str, Any], cl: Dict[str, Any], nic: Dict[str, Any], plane: Dict[str, Any],
             G: int, S: int) -> Optional[Dict[str, Any]]:
    """Per-rail MMC-16 cabling between dual-MPO OSFP cages and CPO MMC-16 leaf ports.

    A NIC port is one MPO-8 (4 lanes) of its tray's dual-MPO OSFP cage. An MMC-16 to 2x MPO-8 Y cable joins the
    same NIC port (same rail) on 2 neighbouring trays. With planes split per NIC port (S legs of 4/S lanes):
      S = 1 (2 planes): the Y cable's 8 lanes are one plane and one rail -> it goes straight to a leaf port, no box.
      S > 1 (4 / 8 planes): an N x N MMC-16 shuffler box takes N Y cables = 2N trays of one rail and gives N
        outputs, each 8 lanes of one plane (straight MMC-16 cable to that plane's rail leaf). N = 4 covers 8 trays:
        4 planes -> 2 outputs per plane, 8 planes -> 1 output per plane."""
    sb = b.get("shuffle_box", "auto")
    auto = str(sb).strip().lower() in ("auto", "", "none")
    n = 4 if auto else int(sb or 0)
    if n < 1 or int(nic.get("ports_per_cage", 1)) != 2:
        return None
    if plane["tiers"] < 2 or plane["rails_per_leaf"] > 1 or not b.get("rail_optimized", True):
        return None
    nl = [l for l in plane["links"] if l["tier"] == "nic-leaf"][0]
    leaf = nl["b"]
    if leaf["cage"] != "CPO" or (leaf.get("connector") or "MMC-16") != "MMC-16" or nl["media"] in ("aoc", "dac"):
        return None
    lane = int(nic.get("lane_gbps", 100))
    ln = int(nic["speed"]) // lane
    lp = leaf["port_speed"] // leaf["lane_gbps"]
    if ln != 4 or ln % S or lp != 8 or leaf["lane_gbps"] != lane:
        return None
    lpl = ln // S
    if leaf["split"] * lpl != lp:
        return None
    nics = int(nic["count"])
    nodes, su_nodes, num_su = cl["nodes"], plane["su_nodes"], plane["num_su"]
    sizes = [min(su_nodes, nodes - i * su_nodes) for i in range(num_su)]
    ys = sum(ceil_div(n_i, 2) for n_i in sizes) * nics
    if S == 1:
        return {"fits": True, "form": "ydirect", "size": "Y", "count": ys, "nic_jumpers": ys, "sw_jumpers": 0,
                "sw_conns": 1, "nic_conns": 2, "sw_conn": "MMC-16", "lanes_per_leg": lpl, "leaf_conn_lanes": lp,
                "conns_per_leaf_port": 1, "group_nodes": 2, "nics_per_node": nics}
    T = 2 * n                                                  # trays per box (2 per Y cable)
    if (T * lpl) % lp or S * (T * lpl // lp) != n:
        return {"fits": False, "need": 4}
    pb = max(int(b.get("shuffles_per_box") or 16), 1)         # 4x4 shuffle cassettes per shuffler box (1RU: 16)
    cas = outs = enclosures = 0
    for n_i in sizes:
        su_cas = 0
        for j in range(0, n_i, T):
            m = min(T, n_i - j)                                # trays in this cassette
            su_cas += 1
            outs += S * ceil_div(m * lpl, lp)
        cas += su_cas
        enclosures += ceil_div(su_cas * nics, pb)              # boxes filled per SU (kept beside its leaves)
    return {"fits": True, "form": "box", "size": "%dx%d" % (n, n), "sw_conns": n, "nic_conns": n,
            "sw_conn": "MMC-16", "nic_conn": "MMC-16", "lanes_per_leg": lpl, "count": cas * nics,
            "boxes": enclosures, "per_box": pb,
            "nic_jumpers": ys, "sw_jumpers": outs * nics, "leaf_conn_lanes": lp,
            "conns_per_leaf_port": 1, "group_nodes": T, "nics_per_node": nics, "outs_per_plane": T * lpl // lp}


def fabric_shuffle_spec(b: Dict[str, Any], plane: Dict[str, Any], P: int) -> Optional[Dict[str, Any]]:
    """Leaf-spine shuffler cable for CPO (MMC-16) leaf uplinks broken out to reach more spines.

    A leaf uplink port (MMC-16, 8 lanes) split k ways (2 x 800G) has one leg to each of k spines, and a spine port
    takes one leg from each of k leaves. A k x k shuffler cable joins the same uplink port of k neighbouring leaves
    (MMC-16 leaf side) to the same port of k neighbouring spines (MMC-16 spine side), so there are no breakout
    harnesses or per-leg jumpers. Needs one leg per spine (spines = uplink legs per leaf), 2 tiers."""
    if str(b.get("fabric_cabling") or "auto").lower() == "harness" or plane["tiers"] != 2:
        return None
    ls = [l for l in plane["links"] if l["tier"] == "leaf-spine"]
    if not ls:
        return None
    lg = ls[0]
    a, z = lg["a"], lg["b"]
    k = int(a["split"])
    if k < 2 or int(z["split"]) != k or a["cage"] != "CPO" or z["cage"] != "CPO" or lg["media"] in ("aoc", "dac"):
        return None
    if (a.get("connector") or "MMC-16") != "MMC-16" or (z.get("connector") or "MMC-16") != "MMC-16":
        return None
    u = plane["up_per_leaf"]
    if plane["spines"] != u or plane.get("links_per_leaf_spine", 1) != 1 or u % k:
        return None
    per_plane = ceil_div(plane["leaves"], k) * (u // k)
    return {"form": "trunk", "size": "%dx%d" % (k, k), "k": k, "count": per_plane * P, "per_plane": per_plane,
            "conn": "MMC-16", "leg_speed": lg["speed"]}


SU_AUTO_RACKS, SU_AUTO_BELOW = 3, 96


def _su_cfg(cfg, cl, planes: int = 2) -> Dict[str, Any]:
    """SU settings; with no racks_per_su set, 72-GPU racks below 96 racks default to a 3-rack SU at 2 planes (when
    it fits the leaf) — 96 racks is where 3-rack SUs fill a 2-plane 2-tier fabric. With more planes each NIC leg is
    slower, a leaf takes more trays, and the SU grows to fill the leaf with whole racks (4 planes: 7 racks of 18
    trays on 128 leaf ports, 8 planes: 14 racks)."""
    su = dict(cfg.get("su") or {})
    if (not su.get("racks_per_su") and cl["nodes_per_rack"] * cl["gpus_per_node"] == 72
            and cl["racks"] < SU_AUTO_BELOW and planes <= 2):
        su["auto_racks"] = SU_AUTO_RACKS
    return su


def _size_option(cfg, cat, cl, nic0, leaf, spine, ss, G: int, S: int, up: str) -> Dict[str, Any]:
    """Size one back-end option: NICs split into G plane groups, each NIC port split S ways.
    Planes = G x S. up = native|match (uplinks at native speed or broken out to endpoint speed)."""
    b = cfg["backend"]
    n_nics = int(nic0["count"])
    port_speed = int(nic0["speed"])
    P = G * S
    if n_nics % G:
        raise DesignError("%d NICs/node do not divide into %d groups" % (n_nics, G))
    if port_speed % S:
        raise DesignError("%dG port cannot split %d ways" % (port_speed, S))
    rails, speed = n_nics // G, port_speed // S
    lg = leaf.group("down") or leaf.uniform
    nic = _pick_nic_lane(nic0, lg.lane_gbps)
    lane = max(int(nic["lane_gbps"]), lg.lane_gbps)
    if speed < lane:
        raise DesignError("%dG per plane is below one %dG SerDes lane (%s / %s) — a %d-way port split is not "
                          "possible" % (speed, lane, nic.get("model"), leaf.model, S))
    nic_e = nic_end(nic, "GPU NIC", split=S)
    oversub = float(b["oversubscription"])
    lp_native = leaf_plan(leaf, speed, oversub)
    up_speed = None
    if up != "native":
        us = speed if up == "match" else int(up)
        if us >= lp_native["up_speed"]:
            raise DesignError("uplinks already at endpoint speed")
        if not lp_native["up_group"].split_factor(us):
            raise DesignError("%s uplinks (%dG) cannot break out to %dG" % (leaf.model, lp_native["up_speed"], us))
        up_lane = max(lp_native["up_group"].lane_gbps, spine_group(spine, lp_native["up_speed"]).lane_gbps)
        if us < up_lane:
            raise DesignError("%dG uplinks are below one %dG lane" % (us, up_lane))
        up_speed = us
    npr = cl["nodes_per_rack"]
    ppc = int(nic.get("ports_per_cage", 1))
    plane = size_backend_plane(cl["nodes"], rails, speed, nic_e, cl["nodes"] * n_nics // ppc, leaf, spine, ss,
                               oversub, bool(b["rail_optimized"]), b["nic_media"], b["fabric_media"], P,
                               up_speed, nodes_per_rack=npr, su_cfg=_su_cfg(cfg, cl, P))
    shuffle = shuffle_spec(b, cl, nic, plane, G, S)
    fsh = fabric_shuffle_spec(b, plane, P)
    if fsh:
        [l for l in plane["links"] if l["tier"] == "leaf-spine"][0]["fabric_shuffle"] = fsh
        plane["notes"].append(
            "Leaf-spine cabling: %d MMC-16 shuffler cables %s (%d per plane). Each joins uplink port u of %d "
            "neighbouring leaves to port u of %d neighbouring spines, so every 1.6T MMC-16 uplink runs as %d x %dG "
            "to %d different spines — no breakout harnesses or per-leg jumpers." % (
                fsh["count"], fsh["size"], fsh["per_plane"], fsh["k"], fsh["k"], fsh["k"], fsh["leg_speed"],
                fsh["k"]))
    if shuffle and shuffle.get("box_unfit"):
        plane["notes"].append(
            "A %dx%d MMC-16 shuffler box does not fit %d planes: its outputs would not each fill one MMC-16 leaf "
            "port with one plane of one rail (a %dx%d box does: set backend.shuffle_box: %d or auto). Using %s "
            "shuffles instead." % (int(b["shuffle_box"]), int(b["shuffle_box"]), P, shuffle["box_unfit"],
                                   shuffle["box_unfit"], shuffle["box_unfit"], shuffle["form"]))
    if shuffle and shuffle["form"] == "ydirect":
        [l for l in plane["links"] if l["tier"] == "nic-leaf"][0]["shuffle"] = shuffle
        plane["notes"].append(
            "Tray-to-CPO cabling: %d MMC-16 to 2x MPO-8 Y cables straight to the leaves. Each joins the same NIC "
            "port (one rail, one plane) on 2 trays and fills one MMC-16 leaf port (8 x %dG lanes); no shuffler box "
            "is needed at %d planes." % (shuffle["count"], int(nic.get("lane_gbps", 100)), P))
    elif shuffle and shuffle["form"] == "box":
        [l for l in plane["links"] if l["tier"] == "nic-leaf"][0]["shuffle"] = shuffle
        plane["notes"].append(
            "Tray-to-CPO cabling: %d MMC-16 shuffler boxes holding %d shuffle cassettes %s (%d per box, filled "
            "per SU), %d MMC-16 to 2x MPO-8 Y cables and %d straight MMC-16 cables (box to leaf). A Y cable joins "
            "the same NIC port (rail) on 2 trays; a cassette takes %d Y cables = one rail of %d trays and delivers "
            "%d MMC-16 leaf connectors, each one plane of that rail (8 x %dG lanes)." % (
                shuffle["boxes"], shuffle["count"], shuffle["size"], shuffle["per_box"], shuffle["nic_jumpers"],
                shuffle["sw_jumpers"],
                shuffle["nic_conns"], shuffle["group_nodes"], shuffle["sw_conns"], int(nic.get("lane_gbps", 100))))
    elif shuffle and shuffle["form"] == "trunk":
        [l for l in plane["links"] if l["tier"] == "nic-leaf"][0]["shuffle"] = shuffle
        plane["notes"].append(
            "Multiplane cabling: %d shuffler trunk cables %s (%d per node). Each trunk takes %d NIC-cage MPO-12s "
            "of one rail/port group (%d nodes) and lands %d %s connectors, one per plane, on the leaves — the "
            "shuffle is inside the cable, so no patch panels or jumpers." % (
                shuffle["count"], shuffle["size"], shuffle["count"] // max(cl["nodes"], 1),
                shuffle["nic_conns"], shuffle["group_nodes"], shuffle["sw_conns"], shuffle["sw_conn"]))
    elif shuffle:
        [l for l in plane["links"] if l["tier"] == "nic-leaf"][0]["shuffle"] = shuffle
        plane["notes"].append(
            "Multiplane cabling: %d fiber shuffle cassettes %s (switch x NIC connectors). Each takes %d NIC-port "
            "MPO-12s of one rail/port group and delivers %d %s leaf connectors, one per plane; no per-leg "
            "harnesses." % (shuffle["count"], shuffle["size"], shuffle["nic_conns"], shuffle["sw_conns"],
                            shuffle["sw_conn"]))
    elif S > 1:
        plane["notes"].append("Multiplane cabling uses breakout harnesses and one jumper per leg (cabling: harness, "
                              "or the layout does not suit shuffle cassettes).")
    # capacity at full build-out, counted in whole SUs
    lp = leaf_plan(leaf, speed, oversub, up_speed)
    su_n = su_nodes_for(lp["down_links_max"], npr, _su_cfg(cfg, cl, P))
    sg = spine_group(spine, lp["up_speed"])
    k_sp = sg.count * sg.split_factor(lp["up_speed"])
    ssg = spine_group(ss, lp["up_speed"])
    k_ss = ssg.count * ssg.split_factor(lp["up_speed"])
    gpn = cl["gpus_per_node"]
    max2 = (k_sp // rails) * su_n * gpn
    max3 = k_ss * ((k_sp // 2) // rails) * su_n * gpn
    items, warns = [], []
    for l in plane["links"]:
        it, w = items_for_link_group(l, b.get("optics_style", "2xdr4"))
        items += it
        warns += w
    errs = [w for w in warns if not w.startswith("NOTE:")]
    sw = (plane["leaves"] + plane["spines"] + plane["superspines"]) * P
    native = lp_native["up_speed"]
    if up_speed:
        up_desc = "%s (%s port as %d x %s)" % (fmt_speed(up_speed), fmt_speed(native), native // up_speed,
                                               fmt_speed(up_speed))
    else:
        up_desc = "%s native" % fmt_speed(native)
    label = _plane_label(G, S, speed, rails) + ", uplinks %s" % fmt_speed(up_speed or native)
    return {"mode": _plane_mode(G, S), "planes": P, "nic_groups": G, "port_split": S,
            "uplinks": up_desc,
            "uplink_speed": up_speed or lp_native["up_speed"],
            "uplink_choice": up, "rails_per_plane": rails, "endpoint_speed": speed, "nic": nic,
            "plane": plane, "tiers": plane["tiers"], "switches": sw,
            "optics": sum(i["qty"] for i in items if i["section"] == "Optics"),
            "fibers": sum(i["qty"] for i in items if i["section"] == "Cables"),
            "su_nodes": plane["su_nodes"], "su_racks": round(plane["su_nodes"] / float(npr), 2),
            "max_gpus_2tier": max2, "max_gpus_3tier": max3,
            "compatible": not errs, "issues": errs, "label": label}


def backend_options(cfg, cat, cl) -> List[Dict[str, Any]]:
    b = cfg["backend"]
    p = cl["platform"]
    nic0 = dict(p["backend_nic"])
    if b.get("speed"):
        nic0["speed"] = int(b["speed"])
    leaf, spine, ss = _backend_switches(b, cat, p)
    n_nics = int(nic0["count"])
    port_speed = int(nic0["speed"])
    allowed = [int(x) for x in nic0["plane_options"]] if nic0.get("plane_options") else None
    mode = b.get("plane_mode") or "auto"
    uc = str(b.get("uplink_speed") or "auto").lower()
    if uc in ("native", "match"):
        ups = [uc]
    elif uc.isdigit():
        ups = [int(uc)]
    else:
        ups = None                          # auto: native, every breakout speed, endpoint speed

    groups = [g for g in range(1, min(n_nics, 8) + 1) if n_nics % g == 0]
    gpn = cl["gpus_per_node"]
    npg = n_nics // gpn if n_nics % gpn == 0 else 1
    if mode not in ("nic", "hybrid"):
        # auto/port: keep any-to-any reachability — every GPU needs a NIC in every NIC group
        groups = [g for g in groups if npg % g == 0]
    fixed = int(nic0.get("nic_groups") or 0)
    if fixed and n_nics % fixed == 0 and npg % fixed == 0:
        groups = [fixed]
    else:
        fixed = 0                   # platform wiring: NICs always land in this many plane groups
    # a NIC port fans out to at most 4 planes (4 planes = 2 groups x 2, 8 planes = 2 groups x 4)
    splits = [s for s in (1, 2, 4) if port_speed % s == 0]
    if allowed is None:
        splits = [1]                       # platform declares no multiplane support
    out, seen = [], set()
    for G in groups:
        for S in splits:
            P = G * S
            if allowed is not None and P not in allowed:
                continue
            m = _plane_mode(G, S)
            if mode in ("nic", "port", "hybrid") and m not in (mode, "single") and not fixed:
                continue                   # platforms with fixed port groups ignore the mode filter
            up_list = ups
            if up_list is None:
                ug = leaf.group("up") or leaf.uniform
                mid = [ug.speed // f for f in sorted(ug.breakout or [])
                       if ug.speed % f == 0 and port_speed // S < ug.speed // f < ug.speed]
                up_list = ["native"] + mid + ["match"]
            for up in up_list:
                key = (G, S, up)
                if key in seen:
                    continue
                seen.add(key)
                try:
                    out.append(_size_option(cfg, cat, cl, nic0, leaf, spine, ss, G, S, up))
                except DesignError as e:
                    if "already at endpoint speed" in str(e):
                        continue
                    out.append({"mode": m, "planes": P, "nic_groups": G, "port_split": S, "uplink_choice": up,
                                "error": str(e),
                                "label": _plane_label(G, S, port_speed // S, n_nics // G) + ", uplinks " + (
                                    "%dG" % up if isinstance(up, int) else up)})
    return out


def _rank(o, max_spines=0):
    # ties on switches/optics: fewer planes, then fewer fibers/harnesses (e.g. 2x800G uplinks beat 4x400G).
    # max_spines (platform auto_max_spines, planes: auto): a 2-tier plane above it ranks last, e.g. Helios / Vera
    # Rubin above 224 racks go to 8 planes of 64 spines, not 4 planes of 128; an explicit plane count may need more
    wide = 1 if max_spines and o["tiers"] == 2 and o["plane"]["spines"] > max_spines else 0
    return (0 if o["compatible"] else 1, wide, o["tiers"], o["switches"], o["optics"], o["planes"], o["fibers"])


BACKEND_FAMILIES = ["SSE-T8164", "SSE-T8264S", "SSE-T8264C"]


def switch_comparison(cfg, cat, cl, chosen) -> List[Dict[str, Any]]:
    """Best design per Supermicro back-end switch family (leaf = spine), for side-by-side choice."""
    out = []
    want = cfg["backend"].get("planes", "auto")
    for model in BACKEND_FAMILIES:
        c2 = copy.deepcopy(cfg)
        c2["backend"].update({"leaf": model, "spine": model, "superspine": None})
        sw = cat.switch(model)
        row = {"model": model, "generation": sw.generation, "optics": sw.raw.get("optics", ""),
               "cooling": sw.cooling, "ru": sw.ru}
        try:
            ok = [o for o in backend_options(c2, cat, cl) if "error" not in o]
            if str(want).lower() != "auto":
                ok = [o for o in ok if o["planes"] == int(want)]
            if not ok:
                raise DesignError("no valid plane option")
            ms = int(cl["platform"].get("auto_max_spines") or 0) if str(want).lower() == "auto" else 0
            b = sorted(ok, key=lambda o: _rank(o, ms))[0]
            row.update({"planes": b["planes"], "mode": b["mode"], "uplinks": b["uplinks"], "tiers": b["tiers"],
                        "switches": b["switches"], "rack_units": b["switches"] * sw.ru, "optics": b["optics"],
                        "fibers": b["fibers"], "max_gpus_2tier": b["max_gpus_2tier"],
                        "compatible": b["compatible"], "issue": (b["issues"] or [""])[0],
                        "label": b["label"]})
        except (DesignError, CatalogError) as e:
            row.update({"error": str(e)})
        row["optics_desc"] = sw.raw.get("optics", "")
        row["selected"] = (chosen["plane"]["leaf_model"] == model and chosen["plane"].get("spine_model") in (model, None))
        out.append(row)
    return out


def design_backend(cfg, cat, cl) -> Dict[str, Any]:
    b = cfg["backend"]
    p = cl["platform"]
    opts = backend_options(cfg, cat, cl)
    ok = [o for o in opts if "error" not in o]
    want = b.get("planes", "auto")
    auto_rule = None
    if str(want).lower() != "auto":
        want = int(want)
        cand = [o for o in ok if o["planes"] == want]
        if not cand:
            errs = "; ".join(o["error"] for o in opts if o["planes"] == want and "error" in o)
            nic = p["backend_nic"]
            allowed = nic.get("plane_options")
            if allowed and want not in [int(x) for x in allowed]:
                why = "This platform allows %s planes only." % "/".join(str(x) for x in allowed)
            else:
                why = "%d NICs per node do not divide evenly into %d planes." % (int(nic["count"]), want)
            raise DesignError("Back-end: no valid %d-plane design for %s. %s" % (want, p["name"], errs or why))
    else:
        cand = ok
        if not cand:
            raise DesignError("Back-end: no valid design. " + "; ".join(o["error"] for o in opts))
        # platform rules, e.g. Helios / Vera Rubin: up to 96 racks -> 2 planes (3-rack SUs); more than 224 racks
        # -> 8 planes (when a design with that plane count exists)
        rules = p.get("auto_planes") or []
        hit = next((r_ for r_ in sorted((r_ for r_ in rules if "up_to_racks" in r_), key=lambda r_: int(r_["up_to_racks"]))
                    if cl["racks"] <= int(r_["up_to_racks"])), None)
        if hit is None:
            hit = next((r_ for r_ in sorted((r_ for r_ in rules if "above_racks" in r_),
                                            key=lambda r_: -int(r_["above_racks"]))
                        if cl["racks"] > int(r_["above_racks"])), None)
        if hit is not None:
            cp = [o for o in ok if o["planes"] == int(hit["planes"])]
            if cp:
                cand = cp
                auto_rule = hit
    # the spine cap steers the free auto choice only; a small-cluster rule (up_to_racks) keeps its plane count 2-tier
    max_sp = int(p.get("auto_max_spines") or 0) if str(want).lower() == "auto" else 0
    if auto_rule is not None and "up_to_racks" in auto_rule:
        max_sp = 0
    best = sorted(cand, key=lambda o: _rank(o, max_sp))[0]
    for o in ok:
        o["selected"] = o is best
    plane, P = best["plane"], best["planes"]
    inv: List[Dict[str, Any]] = []
    _switch_inventory("backend", "leaf", plane["leaf_model"], plane["leaves"] * P, inv)
    _switch_inventory("backend", "spine", plane["spine_model"], plane["spines"] * P, inv)
    _switch_inventory("backend", "super-spine", plane["superspine_model"], plane["superspines"] * P, inv)
    nic = best["nic"]
    E = cl["nodes"] * int(nic["count"])
    notes = list(plane["notes"])
    G, S = best["nic_groups"], best["port_split"]
    if best["mode"] == "port":
        notes.insert(0, "Multiplane: each %dG NIC port is split into %d x %dG legs, one per plane; every plane "
                        "carries every GPU, so a plane failure costs 1/%d of bandwidth, not connectivity." % (
                            int(nic["speed"]), P, best["endpoint_speed"], P))
    elif best["mode"] == "hybrid":
        notes.insert(0, "Multiplane: the node's %d NICs form %d groups (%d NICs each) and every %dG NIC port is split "
                        "%d x %dG, giving %d x %d = %d planes. Every GPU has a NIC in each group, so every plane "
                        "carries every GPU." % (int(nic["count"]), G, best["rails_per_plane"], int(nic["speed"]),
                                                S, best["endpoint_speed"], G, S, P))
    elif P > 1:
        npg = int(nic["count"]) / float(cl["gpus_per_node"])
        notes.insert(0, "Planes by NIC: %d of the node's %d NICs land in each plane." % (
            best["rails_per_plane"], int(nic["count"])))
        if npg < P:
            notes.insert(1, "WARNING: with %.2g NIC(s) per GPU and %d planes, a GPU is not in every plane — GPUs in "
                            "different planes reach each other only through the scale-up domain (rail-only/PXN)." % (npg, P))
    if str(b.get("planes", "auto")).lower() == "auto":
        notes.insert(0, "Plane count chosen automatically (%s%sfewest tiers, then fewest switches, then optics) "
                        "from %d valid options — see Plane options." % (
                            ("%d planes %s %d racks for %s; " % (
                                int(auto_rule["planes"]), "up to" if "up_to_racks" in auto_rule else "above",
                                int(auto_rule.get("up_to_racks", auto_rule.get("above_racks"))), p["name"]))
                            if auto_rule else "",
                            ("at most %d spines per plane; " % max_sp) if max_sp else "", len(ok)))
    # slim the option list for output (drop per-option plane internals)
    summary_opts = []
    for o in opts:
        s = {k: v for k, v in o.items() if k not in ("plane", "nic")}
        if "plane" in o:
            s.update({"leaves": o["plane"]["leaves"] * o["planes"], "spines": o["plane"]["spines"] * o["planes"],
                      "superspines": o["plane"]["superspines"] * o["planes"],
                      "oversub": o["plane"]["achieved_oversub"]})
        summary_opts.append(s)
    return {"enabled": True, "planes": P, "plane_mode": best["mode"], "uplinks": best["uplinks"],
            "nic_groups": G, "port_split": S, "su_nodes": best["su_nodes"], "su_racks": best["su_racks"],
            "plane_desc": _plane_label(G, S, best["endpoint_speed"], best["rails_per_plane"]),
            "su_gpus": best["su_nodes"] * cl["gpus_per_node"],
            "switch_options": switch_comparison(cfg, cat, cl, best),
            "rails_per_plane": best["rails_per_plane"], "nic": nic, "endpoint_speed": best["endpoint_speed"],
            "nic_desc": _nic_desc(nic, cl["gpus_per_node"]),
            # links one rack puts on one rail of one plane (Helios 4 planes: 18 x 400G)
            "rack_rail_plane_links": cl["nodes_per_rack"] * plane["endpoints"] // cl["nodes"] // best["rails_per_plane"],
            "oversub_requested": float(b["oversubscription"]),
            "endpoints_total": E, "endpoints_per_plane": plane["endpoints"],
            "bandwidth_tbps": E * int(nic["speed"]) / 1000.0, "plane": plane,
            "max_gpus_2tier": best["max_gpus_2tier"], "max_gpus_3tier": best["max_gpus_3tier"],
            "options": summary_opts, "switches": inv, "links": plane["links"], "notes": notes}


def _even(n: int) -> int:
    return n + (n % 2)


def design_frontend(cfg, cat, cl, be=None) -> Dict[str, Any]:
    f = cfg["frontend"]
    p = cl["platform"]
    fe = p["frontend_nic"]
    dedicated = str(f.get("service_leaves") or "dedicated").lower() == "dedicated"
    compute = {"name": "Compute nodes (%s)" % p["name"], "count": cl["nodes"], "ports": int(fe["count"]),
               "speed": int(fe["speed"]), "cage": fe["cage"], "lane_gbps": fe.get("lane_gbps", 100),
               "model": fe.get("model", "FE NIC")}
    classes = [compute]
    for x in f.get("extra_endpoints") or []:
        d = {"cage": "QSFP112", "lane_gbps": 100, "model": x.get("name", "extra")}
        d.update(x)
        d["_service"], d["_group"] = dedicated, "control"
        classes.append(d)
    s = cfg["storage"]
    if s.get("enabled") and s.get("mode", "converged") == "converged":
        classes.append({"name": "Storage nodes", "count": int(s["nodes"]), "ports": int(s["ports_per_node"]),
                        "speed": int(s["speed"]), "cage": s["cage"], "lane_gbps": s["lane_gbps"],
                        "model": s.get("model", "Storage NIC"), "_service": dedicated, "_group": "storage"})
    leaf, spine = cat.switch(f["leaf"]), cat.switch(f["spine"])
    oversub = float(f["oversubscription"])
    dual = bool(f["dual_homed"])

    # leaf scope: su (default, back-end SU based) = front-end leaves per back-end SU (racked with that SU's
    # back-end leaves); cluster (port optimized) = fill leaf ports across the whole cluster. The old "auto" value
    # (saved designs) now means su.
    scope = str(f.get("leaf_scope") or "su").lower()
    if scope not in ("su", "cluster"):
        scope = "su"
    be_on = bool(be and be.get("enabled"))
    dl = leaf_plan(leaf, int(compute["speed"]), oversub)["down_links_max"]
    per_su = None
    if scope == "su" and be_on and be["plane"]["num_su"] > 1:
        su_n = be["su_nodes"]
        per_su = []
        for i in range(be["plane"]["num_su"]):
            n_i = min(su_n, cl["nodes"] - i * su_n)
            k = max(ceil_div(n_i * compute["ports"], dl), 1)
            per_su.append(_even(k) if dual else k)
        # shared endpoints (head / storage nodes without dedicated service leaves) take the ports the SUs leave
        # free; if they do not fit, the last SU gets extra leaves (pairs) until no leaf is over-full
        dg0 = leaf_plan(leaf, int(compute["speed"]), oversub)["down_group"]
        for c in classes:
            c["_split"] = dg0.split_factor(int(c["speed"])) or 1
        extra_leaves = 0
        while extra_leaves < 64:
            lg_ = _frontend_leaf_groups(cl, classes, dual, dl, sum(per_su), per_su, be["su_nodes"])
            if max(g["ports_used"] for g in lg_["groups"]) <= lg_["ports_max"] + 1e-9:
                break
            per_su[-1] += 2 if dual else 1
            extra_leaves += 2 if dual else 1

    # dedicated service leaf pairs (storage, control / head nodes)
    service = OrderedDict()
    if dedicated:
        lp0 = leaf_plan(leaf, int(compute["speed"]), oversub)
        for c in classes[1:]:
            f_c = lp0["down_group"].split_factor(int(c["speed"])) if c.get("count") and c.get("ports") else 0
            if f_c:          # native leaf ports needed by this class
                service[c["_group"]] = service.get(c["_group"], 0) + int(c["count"]) * int(c["ports"]) / float(f_c)
        for g, n in list(service.items()):
            service[g] = max(2, _even(ceil_div(n, lp0["down_ports"])))
    n_service = sum(service.values())
    border = int(f.get("border_leaves", 0))
    # each non-compute leaf type is sized 1:1 with its own load: service leaves carry their endpoints (spread
    # over the pair), border leaves their edge-router links
    roles = []
    for g, k in service.items():
        bw = sum(int(c["count"]) * int(c["ports"]) * int(c["speed"]) for c in classes[1:] if c.get("_group") == g)
        roles.append({"role": g, "leaves": k, "down_gbps": bw / float(k)})
    edges = int(f.get("edge_routers") or 0)
    if edges and border:
        roles.append({"role": "border", "leaves": border, "down_gbps": edges * int(f.get("edge_links_per_border") or 1)
                      * int(f.get("edge_speed") or 400)})
    r = size_ethernet_fabric("frontend", classes, leaf, spine, oversub, dual, f["nic_media"],
                             f["fabric_media"], border, leaves_override=sum(per_su) if per_su else None,
                             service_leaves=n_service, leaf_roles=roles)
    # second pass: size each compute leaf's uplinks to its own load (leaf groups fill in rack order, so the last
    # group is often part-full)
    if r.get("enabled") and r.get("tiers") == 2:
        lg0 = _frontend_leaf_groups(cl, classes, dual, dl, r["leaves"], per_su, be["su_nodes"] if per_su else 0)
        nat = (leaf.group("down") or leaf.uniform).speed
        loads = []
        for g in lg0["groups"]:
            loads += [g["ports_used"] * nat] * g["leaves"]
        if len(loads) == r["leaves"]:
            r = size_ethernet_fabric("frontend", classes, leaf, spine, oversub, dual, f["nic_media"],
                                     f["fabric_media"], border, leaves_override=sum(per_su) if per_su else None,
                                     service_leaves=n_service, leaf_roles=roles, compute_loads=loads)
    if not r.get("enabled"):
        return r
    if per_su:
        r["per_su_leaves"] = per_su
        r["notes"].append("Front-end leaves per scalable unit: %d (racked with the SU's back-end leaves); "
                          "%d SU(s) -> %d compute leaves, %.1f of %d downlink ports used per leaf on average." % (
                              per_su[0], len(per_su), sum(per_su), r["leaf_down_ports_used_avg"],
                              r["leaf_down_ports"]))
        if extra_leaves:
            r["notes"].append("SU %d has %d more front-end leaves for the head / storage nodes that share the "
                              "compute leaves." % (len(per_su), extra_leaves))
    r["leaf_scope"] = "su" if per_su else "cluster"
    r["leaf_groups"] = _frontend_leaf_groups(cl, classes, dual, dl, r["leaves"], per_su,
                                             be["su_nodes"] if per_su else 0)
    # uplinks per leaf, for the topology: each compute leaf group by its load, service and border pairs by role
    nat = (leaf.group("down") or leaf.uniform).speed
    by_role = {}
    for x in r.get("leaf_uplinks") or []:
        by_role.setdefault(x["role"], []).append(x)
    for g in r["leaf_groups"]["groups"]:
        bw = g["ports_used"] * nat / oversub
        m = min(by_role.get("compute") or [{}], key=lambda x: abs(x.get("down_gbps", 0) - bw))
        if m:
            g["uplinks"], g["up_speed"] = m["uplinks"], m["up_speed"]
    r["role_uplinks"] = {k: {"uplinks": v[0]["uplinks"], "up_speed": v[0]["up_speed"]}
                         for k, v in by_role.items() if k != "compute"}
    if dual and compute["ports"] >= 2:
        r["dual_homing"] = "%d x %dG per %s: port 1 -> leaf A, port 2 -> leaf B of a leaf pair" % (
            compute["ports"], compute["speed"], p.get("node_term", "node"))
        r["notes"].append("Dual-homed: each %s's %s (%d x %dG) lands port 1 on leaf A and port 2 on leaf B of "
                          "the same leaf pair (EVPN multihoming / MLAG); %d %ss per leaf pair." % (
                              p.get("node_term", "node"), compute["model"], compute["ports"], compute["speed"],
                              dl // max(compute["ports"] // 2, 1), p.get("node_term", "node")))
    r["service_leaf_groups"] = dict(service)
    if service:
        r["notes"].append("Dedicated service leaf pairs: %s." % ", ".join(
            "%s %d" % (g, n) for g, n in service.items()))
    # border leaves to external edge routers
    if edges and border:
        es = int(f.get("edge_speed") or 400)
        dg = (leaf.group("down") or leaf.uniform)
        n = border * edges * int(f.get("edge_links_per_border") or 1)
        bl = switch_end(leaf, dg, es, "border-leaf")
        er = {"kind": "device", "model": "Edge router (customer)", "label": "edge router", "cage": "QSFP112",
              "lane_gbps": 100, "port_speed": es, "split": 1, "heatsink": "flat", "cooling": "n/a",
              "connector": None}
        r["links"].append(link_group("frontend", "border-edge", n, es, bl, er, f.get("fabric_media", "dr"),
                                     a_ports=ceil_div(n, bl["split"]), b_ports=n))
        r["notes"] = [x for x in r["notes"] if "external uplinks are not in this BOM" not in x]
        r["notes"].append("%d border leaves x %d edge routers x %d link(s) at %dG SMF; edge-side optics must match "
                          "the router's cages." % (border, edges, int(f.get("edge_links_per_border") or 1), es))
        r["edge_routers"] = edges
    inv: List[Dict[str, Any]] = []
    _switch_inventory("frontend", "leaf", r["leaf_model"], r["leaves"], inv)
    _switch_inventory("frontend", "border-leaf", r["leaf_model"], border, inv)
    for g, n in service.items():
        _switch_inventory("frontend", "%s-leaf" % g, r["leaf_model"], n, inv)
    _switch_inventory("frontend", "spine", r["spine_model"], r["spines"], inv)
    _switch_inventory("frontend", "super-spine", r["spine_model"], r.get("superspines", 0), inv)
    r["switches"] = inv
    return r


# Front-end design choice for small clusters on 3-rack back-end SUs: leaf pairs per back-end SU (racked with the
# SU, grows SU by SU) or port optimized (leaf ports filled across the cluster: fewest leaves). Both are sized
# and shown; frontend.leaf_scope picks the one that goes into the BOM.
FE_CHOICE_MAX_RACKS = 96
FE_CHOICE_SU_RACKS = 3
FE_SCOPE_LABEL = OrderedDict([("su", "Back-end SU based"), ("cluster", "Port optimized")])


def frontend_choice(cfg, cat, cl, be, fe) -> Optional[Dict[str, Any]]:
    """Both front-end designs side by side when the cluster is <= 96 racks on 3-rack back-end SUs."""
    if not (fe.get("enabled") and be and be.get("enabled") and cl["racks"] <= FE_CHOICE_MAX_RACKS
            and int(round(float(be.get("su_racks") or 0))) == FE_CHOICE_SU_RACKS
            and int(be["plane"].get("num_su") or 0) > 1):
        return None
    opts = []
    for scope, label in FE_SCOPE_LABEL.items():
        if fe.get("leaf_scope") == scope:
            r = fe
        else:
            c2 = copy.deepcopy(cfg)
            c2["frontend"]["leaf_scope"] = scope
            r = design_frontend(c2, cat, cl, be)
        if not r.get("enabled"):
            continue
        opts.append({"scope": scope, "label": label, "tiers": r.get("tiers"),
                     "compute_leaves": r["leaves"], "leaves_total": sum(
                         s["qty"] for s in r["switches"] if s["role"].endswith("leaf")),
                     "spines": r.get("spines", 0), "superspines": r.get("superspines", 0),
                     "switches": sum(s["qty"] for s in r["switches"]),
                     "ports_used_avg": r.get("leaf_down_ports_used_avg"), "ports_per_leaf": r.get("leaf_down_ports"),
                     "selected": fe.get("leaf_scope") == scope})
    if len(opts) < 2:
        return None
    return {"racks": cl["racks"], "su_racks": FE_CHOICE_SU_RACKS, "max_racks": FE_CHOICE_MAX_RACKS, "options": opts}


def _frontend_leaf_groups(cl, classes, dual: bool, dl: int, leaves: int, per_su, su_nodes: int):
    """Which racks / nodes land on each compute leaf group (a leaf pair when dual-homed, else one leaf).
    Nodes fill a group's downlinks before the next group starts (per SU when per_su is set). Endpoints that
    share the compute leaves (head / storage nodes without dedicated service leaves) take the ports left over."""
    compute = classes[0]
    gsize = 2 if dual else 1
    per_node = max(compute["ports"] // gsize, 1)          # links one node puts on each leaf of its group
    cap = max(dl // per_node, 1)                          # nodes per group
    npr = cl["nodes_per_rack"]
    blocks = []                                           # (su, first node, node count, groups)
    if per_su:
        for i, k in enumerate(per_su):
            n0 = i * su_nodes
            blocks.append((i + 1, n0, min(su_nodes, cl["nodes"] - n0), max(k // gsize, 1)))
    else:
        blocks.append((None, 0, cl["nodes"], max(leaves // gsize, 1)))
    groups = []
    for su, n0, cnt, ng in blocks:
        first = len(groups)
        for g in range(ng):
            groups.append({"name": "FE-%s%02d" % ("LP" if dual else "L", len(groups) + 1), "su": su,
                           "leaves": gsize, "nodes": 0, "racks": []})
        # per SU: spread the SU's nodes evenly over its groups (e.g. 126 trays -> 63 + 63);
        # cluster-wide: fill each group to capacity before the next
        step = ceil_div(cnt, ng) if su is not None else cap
        for j in range(cnt):
            g = groups[min(first + j // step, first + ng - 1)]
            rk = "R%03d" % ((n0 + j) // npr + 1)
            if g["racks"] and g["racks"][-1]["rack"] == rk:
                g["racks"][-1]["nodes"] += 1
            else:
                g["racks"].append({"rack": rk, "nodes": 1})
            g["nodes"] += 1
    fc = int(compute.get("_split") or 1)
    ports_max = dl / float(fc)                            # native downlink ports per leaf
    for g in groups:
        g["links_per_leaf"] = g["nodes"] * per_node
        g["ports_used"] = g["links_per_leaf"] / float(fc)
        g["others"] = {}
    for c in classes[1:]:
        if c.get("_service") or not c.get("count") or not c.get("ports"):
            continue
        need = max(int(c["ports"]) // gsize, 1) / float(c.get("_split") or 1)
        for _ in range(int(c["count"])):
            g = next((x for x in groups if x["ports_used"] + need <= ports_max + 1e-9), groups[-1])
            g["ports_used"] += need
            g["others"][c["name"]] = g["others"].get(c["name"], 0) + 1
    for g in groups:
        g["ports_used"] = round(g["ports_used"], 2)
    return {"group_size": gsize, "nodes_per_group_max": cap, "links_per_leaf_max": dl, "ports_max": ports_max,
            "groups": groups}


# per-GPU storage bandwidth tiers, sustained GB/s per GPU delivered by the storage system (read, write)
STORAGE_TIERS = OrderedDict([
    ("baseline", (0.5, 0.25, "LLM training on tokenized text: tiny data stream, checkpoints dominate")),
    ("good", (1.0, 0.5, "general training clusters: balanced data loading and checkpoint / restore")),
    ("high", (4.0, 2.0, "vision / video / multimodal data, fast checkpoint and restore, many fine-tuning jobs")),
])


def storage_plan(cfg, cl, user_storage=None) -> Optional[Dict[str, Any]]:
    """Size the storage nodes from a per-GPU bandwidth target; sets cfg["storage"]["nodes"] when sizing is per_gpu.
    Returns the sizing and the design guidelines shown in the Storage tab (None when storage is off)."""
    s = cfg["storage"]
    if not s.get("enabled"):
        return None
    us = user_storage or {}
    sizing = str(s.get("sizing") or "fixed").lower()
    if "nodes" in us and "sizing" not in us:     # a saved design / YAML that names its storage node count
        sizing = "fixed"
    tier = str(s.get("tier") or "good").lower()
    if tier in STORAGE_TIERS:
        rd, wr, use = STORAGE_TIERS[tier]
    else:
        tier, use = "custom", "custom target"
        rd, wr = float(s.get("read_gbps_per_gpu") or 0), float(s.get("write_gbps_per_gpu") or 0)
    gpus = int(cl["gpus"])
    p = cl["platform"]
    nic = p.get("storage_nic") or p.get("frontend_nic") or {}
    nic_name = "storage NIC" if p.get("storage_nic") else "front-end NIC"
    nic_gbit = int(nic.get("count", 0)) * int(nic.get("speed", 0))
    ceil_gpu = nic_gbit / 8.0 / max(int(cl["gpus_per_node"]), 1)          # GB/s per GPU at line rate
    link_node = int(s["ports_per_node"]) * int(s["speed"]) / 8.0           # GB/s per storage node at line rate
    eff = 0.8                                                              # usable share of line rate
    n_rd, n_wr = float(s.get("node_read_gbps") or 0), float(s.get("node_write_gbps") or 0)
    e_rd, e_wr = min(n_rd, link_node * eff), min(n_wr, link_node * eff)
    need_rd, need_wr = rd * gpus, wr * gpus
    min_n = int(s.get("min_nodes") or 1)
    by_rd = ceil_div(int(math.ceil(need_rd - 1e-9)), max(int(e_rd), 1)) if e_rd else 0
    by_wr = ceil_div(int(math.ceil(need_wr - 1e-9)), max(int(e_wr), 1)) if e_wr else 0
    sized = max(min_n, by_rd, by_wr)
    if sizing == "per_gpu":
        s["nodes"] = sized
    nodes = int(s["nodes"])
    got_rd, got_wr = nodes * e_rd, nodes * e_wr
    warn = []
    if n_rd > link_node * eff + 1e-9:
        warn.append("A storage node is set to %.0f GB/s read but its %d x %dG ports carry about %.0f GB/s (80%% of "
                    "line rate): add ports or faster ports, or the extra node throughput is wasted."
                    % (n_rd, int(s["ports_per_node"]), int(s["speed"]), link_node * eff))
    if ceil_gpu and rd > ceil_gpu * eff + 1e-9:
        warn.append("The read target (%.2f GB/s per GPU) is above what the %s carries (%.2f GB/s per GPU at 80%% of "
                    "line rate): the target cannot be reached over this NIC." % (rd, nic_name, ceil_gpu * eff))
    if sizing == "fixed" and nodes < sized:
        warn.append("%d storage nodes deliver %.0f GB/s read, below the %.0f GB/s target: %d nodes are needed."
                    % (nodes, got_rd, need_rd, sized))
    ck = None
    params_b = float(s.get("checkpoint_params_b") or 0)
    if params_b > 0:
        size_tb = params_b * 1e9 * float(s.get("checkpoint_bytes_per_param") or 16) / 1e12
        ck = {"params_b": params_b, "bytes_per_param": float(s.get("checkpoint_bytes_per_param") or 16),
              "size_tb": round(size_tb, 2),
              "write_s": round(size_tb * 1000 / got_wr, 1) if got_wr else None,
              "restore_s": round(size_tb * 1000 / got_rd, 1) if got_rd else None}
    return {"sizing": sizing, "tier": tier, "tier_use": use, "gpus": gpus,
            "read_gbps_per_gpu": rd, "write_gbps_per_gpu": wr,
            "need_read_gbps": round(need_rd, 1), "need_write_gbps": round(need_wr, 1),
            "node_read_gbps": n_rd, "node_write_gbps": n_wr, "node_link_gbps": link_node,
            "nodes_by_read": by_rd, "nodes_by_write": by_wr, "min_nodes": min_n, "nodes_sized": sized,
            "nodes": nodes, "delivered_read_gbps": round(got_rd, 1), "delivered_write_gbps": round(got_wr, 1),
            "delivered_read_per_gpu": round(got_rd / gpus, 3) if gpus else 0,
            "delivered_write_per_gpu": round(got_wr / gpus, 3) if gpus else 0,
            "nic": nic.get("model", nic_name), "nic_kind": nic_name, "nic_gbit_per_node": nic_gbit,
            "nic_ceiling_per_gpu": round(ceil_gpu, 2), "checkpoint": ck, "warnings": warn,
            "tiers": [{"tier": k, "read": v[0], "write": v[1], "use": v[2]} for k, v in STORAGE_TIERS.items()],
            "guidelines": STORAGE_GUIDELINES}


STORAGE_GUIDELINES = [
    ("Size from the storage system, not the NIC",
     "The per-GPU storage bandwidth is what the storage cluster sustains, divided by the GPUs. The compute NICs only "
     "set a ceiling (front-end or storage NIC line rate per GPU), which is far above typical targets."),
    ("Pick a tier by workload",
     "Baseline 0.5 / 0.25 GB/s read / write per GPU for LLM training on tokenized text; good 1 / 0.5 GB/s for "
     "general training clusters; high 4 / 2 GB/s for vision, video and multimodal data or fast checkpoint / restore."),
    ("Checkpoints set the write target",
     "Checkpoint size is about 14-16 bytes per parameter with mixed precision and Adam (weights, FP32 master copy, "
     "two optimizer moments). Keep a checkpoint write to a few percent of the checkpoint interval; asynchronous "
     "checkpointing to local NVMe, drained in the background, cuts the write rate needed."),
    ("Restore sets the read target",
     "After a failure every GPU reads the last checkpoint at once, so size read at least as high as write and check "
     "the restore time against the time a restart may take."),
    ("Bandwidth and capacity are sized separately",
     "This tool sizes storage nodes for bandwidth. Size capacity from the datasets plus the checkpoints kept, and "
     "use whichever node count is larger."),
    ("Use the vendor's sustained figure per node",
     "Node read / write GB/s is an editable assumption (40 / 20 GB/s by default). Replace it with the storage "
     "vendor's sustained, not peak, throughput for the node model and protection level (erasure coding, replicas)."),
    ("Keep enough nodes for protection",
     "Parallel file systems need a minimum node count for erasure coding and to survive a node failure at full "
     "speed; the default minimum is 4 nodes. The sizing has no spare: add one node if a node failure must still meet the target."),
    ("Network: non-blocking, dedicated leaf pairs",
     "Converged storage rides the front-end fabric: keep it 1:1 (non-blocking), put storage nodes on their own "
     "dual-homed leaf pairs (the default), and give storage its own traffic class (RoCE with PFC / ECN, or a "
     "separate VRF) so north-south traffic does not slow checkpoints. A dedicated storage fabric is worth it when "
     "the compute nodes have separate storage NICs."),
    ("Use RDMA end to end",
     "Use an RDMA file system client (GPUDirect Storage or NFS / parallel FS over RDMA) so data moves NIC to GPU "
     "memory without CPU copies; jumbo frames (MTU 9000) on all storage paths."),
    ("Local NVMe as a cache",
     "Stage hot datasets on the compute nodes' local NVMe; it lowers the steady read load on shared storage and "
     "absorbs checkpoint bursts."),
]


def design_storage(cfg, cat, cl) -> Dict[str, Any]:
    s = cfg["storage"]
    if not s.get("enabled"):
        return {"enabled": False}
    if s.get("mode", "converged") == "converged":
        return {"enabled": True, "mode": "converged", "nodes": int(s["nodes"]),
                "notes": ["Storage is converged onto the front-end fabric (see front-end)."],
                "switches": [], "links": []}
    classes = [{"name": "Storage nodes", "count": int(s["nodes"]), "ports": int(s["ports_per_node"]),
                "speed": int(s["speed"]), "cage": s["cage"], "lane_gbps": s["lane_gbps"],
                "model": s.get("model", "Storage NIC")}]
    p = cl["platform"]
    sn = p.get("storage_nic")
    if sn:   # compute nodes with dedicated storage NICs
        classes.append({"name": "Compute storage NICs", "count": cl["nodes"], "ports": int(sn["count"]),
                        "speed": int(sn["speed"]), "cage": sn["cage"], "lane_gbps": sn.get("lane_gbps", 100),
                        "model": sn.get("model", "Storage NIC")})
    r = size_ethernet_fabric("storage", classes, cat.switch(s["leaf"]), cat.switch(s["spine"]),
                             float(s["oversubscription"]), True, s["nic_media"], s["fabric_media"], 0)
    r["mode"] = "dedicated"
    r["nodes"] = int(s["nodes"])
    inv: List[Dict[str, Any]] = []
    _switch_inventory("storage", "leaf", r["leaf_model"], r["leaves"], inv)
    _switch_inventory("storage", "spine", r["spine_model"], r["spines"], inv)
    _switch_inventory("storage", "super-spine", r["spine_model"], r.get("superspines", 0), inv)
    r["switches"] = inv
    if not sn:
        r["notes"].append("Compute nodes reach storage through the front-end; this dedicated fabric links "
                          "storage nodes and must be routed to the front-end spines (add "
                          "cluster.overrides.storage_nic to give compute nodes dedicated storage NICs).")
    return r


def _dev_end(model: str, label: str, cage: str, speed: int, lane: int) -> Dict[str, Any]:
    return {"kind": "device", "model": model, "label": label, "cage": cage, "lane_gbps": lane,
            "port_speed": speed, "split": 1, "heatsink": "none", "cooling": "n/a", "connector": None}


def _agg_pairs(n_links: int, per_agg_down: int) -> int:
    """Aggregation switches (in pairs) for n_links access uplinks spread evenly over each pair."""
    return 2 * max(1, ceil_div(n_links, 2 * per_agg_down))


def _mgmt_core_links(net: str, tier: str, aggs: int, agg: Switch, core: Switch, cores: int, media: str):
    ug = agg.group("up") or agg.uniform
    cg = core.group("down") or core.uniform
    n = aggs * cores
    return link_group(net, tier, n, 100, switch_end(agg, ug, 100, "%s-agg" % net),
                      switch_end(core, cg, 100, "%s-core" % net), media, n, n)


def design_inband(cfg, cat, cl) -> Dict[str, Any]:
    i = cfg.get("inband") or {}
    if not i.get("enabled"):
        return {"enabled": False, "switches": [], "links": []}
    p = cl["platform"]
    nic = p.get("inband_nic") or {"count": 1, "speed": 10, "model": "In-band management port"}
    ports = cl["nodes"] * int(nic["count"])
    speed = int(nic["speed"])
    acc, agg, core = cat.switch(i["access"]), cat.switch(i["agg"]), cat.switch(i["core"])
    dg, ug = acc.group("down") or acc.uniform, acc.group("up") or acc.uniform
    usable = dg.count - int(i.get("reserve_ports_per_access") or 0)
    n_acc = ceil_div(ports, usable)
    upl = int(i.get("uplinks_per_access") or 2)
    cores = int(i.get("core_count") or 2)
    agg_down = (agg.group("down") or agg.uniform).count - (0 if agg.group("up") else cores)
    aggs = _agg_pairs(n_acc * upl, agg_down)
    media = i.get("media", "sr")
    cage = "SFP+" if speed <= 10 else dg.cage
    nic_e = {"kind": "nic", "model": nic.get("model", "in-band port"), "label": "Compute nodes", "cage": cage,
             "lane_gbps": speed, "port_speed": speed, "split": 1, "heatsink": "flat", "cooling": "n/a",
             "connector": None}
    acc_e = {"kind": "switch", "model": acc.model, "label": "inband-access", "cage": cage, "lane_gbps": speed,
             "port_speed": speed, "split": 1, "heatsink": "none", "cooling": acc.cooling, "connector": None}
    links = [
        link_group("inband", "node-access", ports, speed, nic_e, acc_e, media, ports, ports, note="Compute nodes"),
        link_group("inband", "access-agg", n_acc * upl, ug.speed, switch_end(acc, ug, ug.speed, "inband-access"),
                   switch_end(agg, agg.group("down") or agg.uniform, ug.speed, "inband-agg"), media,
                   n_acc * upl, n_acc * upl),
        _mgmt_core_links("inband", "agg-core", aggs, agg, core, cores, media),
    ]
    inv: List[Dict[str, Any]] = []
    _switch_inventory("inband", "inband-access", acc.model, n_acc, inv)
    _switch_inventory("inband", "inband-agg", agg.model, aggs, inv)
    _switch_inventory("inband", "inband-core", core.model, cores, inv)
    notes = ["%d in-band ports (%d x %dG per node) on %d %s access switches (%d usable ports each, packed "
             "across racks)." % (ports, int(nic["count"]), speed, n_acc, acc.model, usable),
             "Each access switch uplinks %d x %dG, one to each switch of an aggregation pair (%d %s, %d pair(s)); "
             "every aggregation switch has 1 x 100G to each of %d %s core switches." % (
                 upl, ug.speed, aggs, agg.model, aggs // 2, cores, core.model)]
    return {"enabled": True, "ports": ports, "access": n_acc, "aggs": aggs, "cores": cores,
            "access_model": acc.model, "agg_model": agg.model, "core_model": core.model,
            "switches": inv, "links": links, "notes": notes}


def _nic_desc(nic: Dict[str, Any], gpn: int) -> str:
    """'4 x ConnectX-8 SuperNIC (1 per GPU, 2 x 400G ports each) = 8 x 400G per node' for multi-port NICs."""
    n, pn, sp = int(nic["count"]), int(nic.get("ports_per_nic", 1)), int(nic["speed"])
    model = str(nic.get("model", "NIC")).split(" (")[0]
    if pn > 1 and n % pn == 0:
        k = n // pn
        per = "1 per GPU, " if k == gpn else ""
        return "%d x %s (%s%d x %dG ports each) = %d x %dG per node" % (k, model, per, pn, sp, n, sp)
    ppc = int(nic.get("ports_per_cage", 1))
    if pn == 1 and ppc > 1 and n % gpn == 0 and n // gpn == ppc and nic.get("cage_map") != "paired":      # e.g. 2 x CX-9 800G per GPU on one 1.6T cage
        return "%d x %s (%d per GPU, both on the GPU's %gT OSFP cage) = %d x %dG per node" % (
            n, model, ppc, ppc * sp / 1000.0, n, sp)
    return "%s — %d x %dG per node" % (nic.get("model", "NIC"), n, sp)


def _mgmt_down_ports(sw: Switch, uplinks: int, peer: int) -> int:
    """Downlink ports of a management aggregation / core switch after its uplinks and MC-LAG peer links."""
    if sw.group("down") and sw.group("up"):
        return sw.group("down").count
    return sw.uniform.count - uplinks - peer


def _oob_groups(items: List[str], per_pair: int, prefix: str, start: int) -> List[Dict[str, Any]]:
    out = []
    for i in range(0, len(items), max(per_pair, 1)):
        out.append({"name": "%s%02d" % (prefix, start + len(out)), "racks": items[i:i + per_pair]})
    return out


INTEGRATED_OOB = "Rack-integrated OOB switch (supplied with the compute rack)"


def _design_oob_tiered(cfg, cat, cl, data_switches: int, storage_nodes: int, extra_nodes: int,
                       net_racks: int) -> Dict[str, Any]:
    o = cfg["oob"]
    p = cl["platform"]
    media = o.get("uplink_media", "sr")
    cores = int(o.get("core_count") or 2)
    peer = int(o.get("mclag_peer_links") or 0)
    peer_media = o.get("peer_link_media", "dac")
    core = cat.switch(o["core"])
    # compute racks: rack-integrated access switch (or a catalog switch) per rack, dual-homed to an agg pair
    ca_name = str(o.get("compute_access") or "auto")
    if ca_name.lower() == "auto":
        ca_name = INTEGRATED_OOB if p.get("rack_scale") else "SSE-G3850"
    ca_sw = cat.switches.get(cat.aliases.get(ca_name, ca_name))
    per_rack = cl["nodes_per_rack"] * int(p["oob_ports_per_node"]) + int(p["oob_ports_per_rack"])
    ca_per_rack = 1
    if ca_sw:
        ca_dg = ca_sw.group("down") or ca_sw.uniform
        ca_per_rack = max(ceil_div(per_rack, ca_dg.count), 1)
    cupl, cspd = int(o.get("compute_access_uplinks") or 2), int(o.get("compute_access_speed") or 100)
    cagg = cat.switch(o["compute_agg"])
    cagg_dg = cagg.group("down") or cagg.uniform
    if not cagg_dg.split_factor(cspd):
        raise DesignError("OOB: %s downlinks (%dG) cannot take %dG compute-rack OOB uplinks; pick a 100G "
                          "aggregation switch (e.g. SSE-C4632SB)." % (cagg.model, cagg_dg.speed, cspd))
    cagg_down = _mgmt_down_ports(cagg, cores, peer)
    n_ca = cl["racks"] * ca_per_rack
    c_links = n_ca * cupl
    caggs = _agg_pairs(c_links, cagg_down)
    # network racks: one access switch per rack (more if the rack's switches need more ports), dual-homed
    na = cat.switch(o["network_access"])
    na_dg, na_ug = na.group("down") or na.uniform, na.group("up") or na.uniform
    nagg = cat.switch(o["network_agg"])
    nagg_down = _mgmt_down_ports(nagg, cores, peer)
    nupl = int(o.get("network_access_uplinks") or 2)
    console = net_racks if o.get("console_servers") else 0
    infra = data_switches + storage_nodes + extra_nodes + console
    n_na = max(net_racks * int(o.get("network_access_per_rack") or 1), 1)
    core_down = _mgmt_down_ports(core, 0, peer)
    dist = cat.switch(o.get("dist") or cagg.model)
    dist_down = _mgmt_down_ports(dist, cores, peer)

    def _dists(naggs_):
        # aggregation switches beyond the core pair's ports -> distribution MC-LAG pairs (1 x 100G to each of a pair)
        tot = caggs + naggs_
        return 0 if tot <= core_down else _agg_pairs(tot * 2, dist_down)

    for _ in range(3):
        naggs = _agg_pairs(n_na * nupl, nagg_down)
        mgmt_ports = infra + caggs + naggs + _dists(naggs) + cores + n_na
        n_na = max(n_na, ceil_div(mgmt_ports, na_dg.count - int(o.get("reserve_ports_per_leaf") or 0)))
    naggs = _agg_pairs(n_na * nupl, nagg_down)
    dists = _dists(naggs)
    mgmt_ports = infra + caggs + naggs + dists + cores + n_na
    pairs = (caggs + naggs + dists) // 2 + (1 if cores >= 2 else 0)
    up_sw = dist if dists else core                  # what the aggregation switches dual-home to
    ca_end = (switch_end(ca_sw, ca_sw.group("up") or ca_sw.uniform, cspd, "oob-access") if ca_sw else
              _dev_end(ca_name, "compute-rack OOB access", "QSFP28" if cspd >= 100 else "SFP28", cspd,
                       25 if cspd in (25, 100) else cspd))
    links = [
        link_group("oob", "access-agg", c_links, cspd, ca_end, switch_end(cagg, cagg_dg, cspd, "oob-agg"),
                   media, c_links, c_links, note="compute racks (dual-homed, MC-LAG)"),
        link_group("oob", "device-leaf", mgmt_ports, 1, _dev_end("BMC/mgmt port", "device", "RJ45", 1, 1),
                   switch_end(na, na_dg, 1, "oob-leaf"), "copper", mgmt_ports, mgmt_ports, note="network racks"),
        link_group("oob", "leaf-agg", n_na * nupl, na_ug.speed, switch_end(na, na_ug, na_ug.speed, "oob-leaf"),
                   switch_end(nagg, nagg.group("down") or nagg.uniform, na_ug.speed, "oob-agg"), media,
                   n_na * nupl, n_na * nupl, note="network racks (dual-homed, MC-LAG)"),
        _mgmt_core_links("oob", "agg-dist" if dists else "agg-core", caggs, cagg, up_sw, 2 if dists else cores,
                         media),
        _mgmt_core_links("oob", "agg-dist" if dists else "agg-core", naggs, nagg, up_sw, 2 if dists else cores,
                         media),
    ]
    if dists:
        links.append(_mgmt_core_links("oob", "dist-core", dists, dist, core, cores, media))
    if ca_sw:
        links.insert(1, link_group("oob", "device-leaf", cl["racks"] * per_rack, 1,
                                   _dev_end("BMC/mgmt port", "device", "RJ45", 1, 1),
                                   switch_end(ca_sw, ca_dg, 1, "oob-access"), "copper", cl["racks"] * per_rack,
                                   cl["racks"] * per_rack, note="compute racks"))
    if peer and pairs:
        pg = core.group("down") or core.uniform
        pe = switch_end(core, pg, 100, "oob-agg/core")
        links.append(link_group("oob", "mclag-peer", pairs * peer, 100, pe, pe, peer_media,
                                pairs * peer, pairs * peer, note="MC-LAG peer links"))
    inv: List[Dict[str, Any]] = []
    if ca_sw:
        _switch_inventory("oob", "oob-access", ca_sw.model, n_ca, inv)
    _switch_inventory("oob", "oob-agg", cagg.model, caggs, inv)
    _switch_inventory("oob", "oob-leaf", na.model, n_na, inv)
    _switch_inventory("oob", "oob-net-agg", nagg.model, naggs, inv)
    if dists:
        _switch_inventory("oob", "oob-dist", dist.model, dists, inv)
    _switch_inventory("oob", "oob-core", core.model, cores, inv)

    # which racks hang off which aggregation pair (each rack: 1 uplink to agg A, 1 to agg B)
    c_per_pair = max(cagg_down // max(cupl // 2, 1), 1)
    n_per_pair = max(nagg_down // max(nupl // 2, 1), 1)
    racks_c = ["R%03d" % (i + 1) for i in range(cl["racks"])]
    c_per_pair = max(c_per_pair // ca_per_rack, 1)                 # racks per pair (all of a rack's switches)
    racks_n = ["NR%02d" % (i + 1) for i in range(n_na)]
    agg_groups = [dict(g, kind="compute") for g in _oob_groups(racks_c, c_per_pair, "OOB-AGG-P", 1)]
    agg_groups += [dict(g, kind="network") for g in _oob_groups(racks_n, n_per_pair, "OOB-AGG-P",
                                                                 len(agg_groups) + 1)]
    integrated = not ca_sw
    notes = ["Compute racks: %d x %s (%d per rack, %d OOB ports per rack). Each rack OOB switch is dual-homed "
             "with %d x %dG, one to each switch of an aggregation MC-LAG pair (%d x %s, %d pair(s), up to %d racks "
             "per pair)." % (n_ca, ca_name, ca_per_rack, per_rack, cupl, cspd, caggs, cagg.model, caggs // 2,
                             c_per_pair),
             "Network racks: %d x %s (%d per network rack, %d network racks) serving %d switch/server management "
             "ports, each dual-homed with %d x %dG to an aggregation MC-LAG pair (%d x %s)." % (
                 n_na, na.model, int(o.get("network_access_per_rack") or 1), net_racks, mgmt_ports, nupl,
                 na_ug.speed, naggs, nagg.model),
             "Aggregation -> core: every aggregation switch is dual-homed to the core MC-LAG pair (%d x %s) with "
             "1 x 100G to each core switch. Core uplinks to the DC management network / firewall are not in this "
             "BOM." % (cores, core.model)]
    if dists:
        notes[-1] = ("Aggregation -> distribution -> core: %d aggregation switches exceed the core pair's %d ports, so "
                     "they dual-home (1 x 100G to each switch of a pair) to %d distribution MC-LAG pairs (%d x %s, up "
                     "to %d aggregation switches per pair), and each distribution switch dual-homes 1 x 100G to each "
                     "core switch (%d x %s). Core uplinks to the DC management network / firewall are not in this "
                     "BOM." % (caggs + naggs, core_down, dists // 2, dists, dist.model, dist_down, cores, core.model))
    if peer:
        notes.append("MC-LAG peer links: %d x 100G (%s) per pair on %d pair(s) (aggregation%s + core)." % (
            peer, peer_media.upper(), pairs, " + distribution" if dists else ""))
    if integrated and p.get("rack_scale"):
        notes.insert(0, "Rack-scale system: the OOB access switch is built into each %s (supplied with the rack, "
                        "not in this BOM); its %d x %dG uplinks and their optics are." % (
                            p["name"].split(" (")[0], cupl, cspd))
    return {"enabled": True, "scheme": "tiered", "ports": cl["racks"] * per_rack + mgmt_ports,
            "compute_ports": cl["racks"] * per_rack, "infra_ports": mgmt_ports, "leaves": n_na,
            "aggs": caggs + naggs, "compute_aggs": caggs, "network_aggs": naggs, "cores": cores,
            "compute_access": n_ca, "compute_access_model": ca_name, "compute_access_supplied": integrated,
            "compute_uplinks": "%d x %dG" % (cupl, cspd), "network_uplinks": "%d x %dG" % (nupl, na_ug.speed),
            "agg_model": cagg.model, "network_agg_model": nagg.model, "core_model": core.model,
            "network_access_model": na.model, "per_rack_ports": per_rack,
            "mclag_peer_links": peer, "agg_groups": agg_groups,
            "core_ports_used": dists or (caggs + naggs), "core_ports": core_down,
            "dists": dists, "dist_model": dist.model if dists else None,
            "dist_ports_used": ceil_div(caggs + naggs, max(dists // 2, 1)) if dists else 0,
            "dist_ports": dist_down,
            "network_racks": net_racks, "console_servers": console, "switches": inv, "links": links,
            "notes": notes}


def design_oob(cfg, cat, cl, data_switches: int, storage_nodes: int, extra_nodes: int,
               net_racks: int = 0) -> Dict[str, Any]:
    o = cfg["oob"]
    if not o.get("enabled"):
        return {"enabled": False, "switches": [], "links": []}
    if str(o.get("scheme") or "flat").lower() == "tiered":
        if not net_racks:
            net_racks = ceil_div(data_switches, int(cfg["network_racks"]["max_switches_per_rack"])) \
                if data_switches else 1
        return _design_oob_tiered(cfg, cat, cl, data_switches, storage_nodes, extra_nodes, net_racks)
    leaf, agg = cat.switch(o["leaf"]), cat.switch(o["agg"])
    dg, ug = leaf.group("down"), leaf.group("up")
    usable = dg.count - int(o["reserve_ports_per_leaf"])
    p = cl["platform"]
    per_rack = cl["nodes_per_rack"] * int(p["oob_ports_per_node"]) + int(p["oob_ports_per_rack"])
    if per_rack > usable:
        leaves_per_rack = ceil_div(per_rack, usable)
        compute_leaves = leaves_per_rack * cl["racks"]
        racks_per_leaf = 1
    else:
        racks_per_leaf = max(1, min(int(o["max_racks_per_leaf"]), usable // per_rack))
        compute_leaves = ceil_div(cl["racks"], racks_per_leaf)
    compute_ports = cl["racks"] * per_rack

    net_racks_est = ceil_div(data_switches, int(cfg["network_racks"]["max_switches_per_rack"])) if data_switches else 0
    console = net_racks_est if o.get("console_servers") else 0
    infra_ports = data_switches + storage_nodes + extra_nodes + console
    # the OOB leaves and aggs themselves get their own mgmt ports too
    infra_leaves = ceil_div(infra_ports, usable) if infra_ports else 0
    for _ in range(3):
        leaves_total = compute_leaves + infra_leaves
        upl = int(o["uplinks_per_leaf"])
        agg_dg = agg.group("down") or agg.uniform
        aggs = max(2, ceil_div(leaves_total * upl, agg_dg.count))
        if aggs % 2:
            aggs += 1
        infra_leaves = ceil_div(infra_ports + leaves_total + aggs, usable)
    leaves_total = compute_leaves + infra_leaves
    total_ports = compute_ports + infra_ports + leaves_total + aggs

    up_speed = ug.speed
    links = [
        link_group("oob", "device-leaf", total_ports, 1,
                   {"kind": "device", "model": "BMC/mgmt port", "label": "device", "cage": "RJ45",
                    "lane_gbps": 1, "port_speed": 1, "split": 1, "heatsink": "none", "cooling": "n/a"},
                   switch_end(leaf, dg, 1, "oob-leaf"), "copper", total_ports, total_ports),
        link_group("oob", "leaf-agg", leaves_total * upl, up_speed,
                   switch_end(leaf, ug, up_speed, "oob-leaf"),
                   switch_end(agg, agg.group("down") or agg.uniform, up_speed, "oob-agg"),
                   o.get("uplink_media", "sr"), leaves_total * upl, leaves_total * upl),
    ]
    inv: List[Dict[str, Any]] = []
    _switch_inventory("oob", "oob-leaf", leaf.model, leaves_total, inv)
    _switch_inventory("oob", "oob-agg", agg.model, aggs, inv)
    notes = [f"{per_rack} OOB ports per compute rack; {racks_per_leaf} rack(s) per OOB leaf "
             f"({usable} usable of {dg.count} ports).",
             "OOB aggregation pair uplinks to the DC management core/firewall are not in this BOM."]
    return {"enabled": True, "ports": total_ports, "compute_ports": compute_ports,
            "infra_ports": infra_ports, "leaves": leaves_total, "aggs": aggs,
            "console_servers": console, "switches": inv, "links": links, "notes": notes}


# ---------------------------------------------------------------------------

# What makes each BOM line grow (used by the growth / phase plan):
#   sus    one block per back-end scalable unit (leaves, leaf uplinks, spine-side optics for that SU)
#   nodes  scales with compute nodes (NIC optics, front-end compute leaves)
#   racks  scales with compute racks (OOB leaves and patching)
#   core   back-end spines / super-spines — deployed for the target size on day 1
#   common shared infrastructure — day 1 (front-end spines, border, storage, OOB aggregation, consoles)
def line_driver(net: str, kind: str, key: str, note: str = "") -> str:
    if net == "backend":
        if kind == "switch":
            return "sus" if key == "leaf" else "core"
        return {"nic-leaf": "nodes", "leaf-spine": "sus"}.get(key, "core")
    if net == "frontend":
        if kind == "switch":
            return "nodes" if key == "leaf" else "common"
        if key == "border-edge":
            return "common"
        if key == "nic-leaf":
            return "nodes" if note.startswith("Compute") else "common"
        return "nodes" if key == "leaf-spine" else "common"
    if net == "oob":
        if kind == "switch":
            return "racks" if key in ("oob-leaf", "oob-access") else "common"
        if key in ("access-agg", "device-leaf", "leaf-agg"):
            return "racks"
        return "common"
    if net == "inband":
        if kind == "switch":
            return "nodes" if key == "inband-access" else "common"
        return "nodes" if key in ("node-access", "access-agg") else "common"
    return "common"


SCOPE = {"sus": "Per SU", "nodes": "Per SU", "racks": "Per SU", "core": "Core", "common": "Common"}


def spares_for(section: str, qty: int, sp: Dict[str, Any]) -> int:
    if section == "Switches":
        return ceil_div(qty, int(sp["switch_per"])) if sp["switch_per"] and qty else 0
    if section == "Optics":
        return int(math.ceil(qty * float(sp["optics_pct"]) / 100.0))
    if section == "Cables":
        return int(math.ceil(qty * float(sp["cables_pct"]) / 100.0))
    return 0


def split_by_length(it: Dict[str, Any], hist) -> List[Dict[str, Any]]:
    """Split one jumper line into standard-length lines using a back-end length histogram."""
    n = sum(hist.values()) if hist else 0
    if not n:
        return [it]
    out, done = [], 0
    bins = sorted(hist)
    for i, b in enumerate(bins):
        q = it["qty"] - done if i == len(bins) - 1 else int(round(it["qty"] * hist[b] / float(n)))
        done += q
        if q:
            out.append(dict(it, part="%s, %g m" % (it["part"], b), qty=q,
                            description=it["description"].replace("length per floor plan", "%g m standard length" % b)))
    return out


def build_bom(cfg, cat, nets: Dict[str, Dict[str, Any]], cl, lengths=None) -> Dict[str, Any]:
    lines: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for name, n in nets.items():
        if not n.get("enabled"):
            continue
        for s in n.get("switches", []):
            sw = cat.switch(s["model"])
            drv = line_driver(name, "switch", s["role"])
            unit = 2 if (name == "frontend" and s["role"] == "leaf") else 1
            lines.append({"section": "Switches", "network": name, "part": sw.model,
                          "description": "%s — %s" % (sw.description, sw.asic), "qty": s["qty"],
                          "notes": s["role"], "driver": drv, "unit": unit})
            if "SONiC" in (sw.nos or ""):
                lines.append({"section": "Software", "network": name,
                              "part": "SONiC license (%s, %s)" % (
                                  "Enterprise Advanced" if "Enterprise" in sw.nos else "standard",
                                  cfg.get("sonic_license_term", "3-yr")),
                              "description": "%s support/license per switch" % sw.nos,
                              "qty": s["qty"], "notes": sw.model, "driver": drv, "unit": unit})
        for lg in n.get("links", []):
            items, w = items_for_link_group(lg, cfg["backend"].get("optics_style", "2xdr4"))
            if lengths and name == "backend":
                split = []
                for it in items:
                    kind = it.get("len_kind")
                    if kind == "link":
                        kind = "nic" if lg["tier"] == "nic-leaf" else lg["tier"]
                    split += split_by_length(it, lengths.get(kind)) if kind else [it]
                items = split
            drv = line_driver(name, "link", lg["tier"], lg.get("note", ""))
            for it in items:
                it["driver"], it["unit"] = drv, 1
            lines += items
            warnings += w
    oob = nets.get("oob", {})
    if oob.get("compute_access_supplied"):
        lines.append({"section": "Infrastructure", "network": "oob", "part": oob["compute_access_model"],
                      "description": "One per compute rack, 1G to every tray BMC; supplied with the rack (not a "
                                     "Supermicro switch) — listed so its uplink optics are accounted for",
                      "qty": oob["compute_access"], "notes": "1 per compute rack", "driver": "racks", "unit": 1})
    if nets.get("oob", {}).get("console_servers"):
        lines.append({"section": "Infrastructure", "network": "oob", "part": "48-port serial console server",
                      "description": "Out-of-band serial console (vendor of choice)",
                      "qty": nets["oob"]["console_servers"], "notes": "1 per network rack",
                      "driver": "common", "unit": 1})
        n_sw = sum(s["qty"] for n in nets.values() for s in n.get("switches", []))
        lines.append({"section": "Cables", "network": "oob", "part": "RJ45 serial console cable",
                      "description": "Switch console to console server", "qty": n_sw, "notes": "all switches",
                      "driver": "common", "unit": 1})
    if cfg.get("include_nics"):
        p = cl["platform"]
        for key, label in (("backend_nic", "Back-end NIC"), ("frontend_nic", "Front-end NIC")):
            nic = p[key]
            lines.append({"section": "NICs", "network": "backend" if key == "backend_nic" else "frontend",
                          "part": nic.get("model", label), "description": "%s %dx%dG" % (
                              label, nic["count"], nic["speed"]),
                          "qty": cl["nodes"], "notes": "per node (usually ships with the server)",
                          "driver": "nodes", "unit": 1})

    return dict(consolidate(lines, cfg, cat), warnings=warnings)


def consolidate(lines: List[Dict[str, Any]], cfg, cat) -> Dict[str, Any]:
    """One row per part with spares and prices (used for the full BOM and for phase views)."""
    sp = cfg["spares"]
    cons: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
    order = ["Switches", "Software", "Optics", "Cables", "NICs", "Infrastructure"]
    for ln in sorted(lines, key=lambda x: (order.index(x["section"]) if x["section"] in order else 99)):
        k = ln["part"]
        if k not in cons:
            cons[k] = {"section": ln["section"], "part": k, "description": ln["description"], "qty": 0,
                       "networks": [], "scope": []}
        cons[k]["qty"] += ln["qty"]
        sc = SCOPE.get(ln.get("driver", "common"), "Common")
        if sc not in cons[k]["scope"]:
            cons[k]["scope"].append(sc)
        if ln["network"] not in cons[k]["networks"]:
            cons[k]["networks"].append(ln["network"])
    total_known = 0.0
    missing_price = 0
    for c in cons.values():
        c["spares"] = spares_for(c["section"], c["qty"], sp)
        c["scope"] = " + ".join(c["scope"])
        c["total"] = c["qty"] + c["spares"]
        c["unit_price"] = cat.price(c["part"])
        c["ext_price"] = round(c["unit_price"] * c["total"], 2) if c["unit_price"] is not None else None
        if c["ext_price"] is None:
            missing_price += 1
        else:
            total_known += c["ext_price"]
        c["networks"] = ", ".join(c["networks"])
    return {"lines": lines, "consolidated": list(cons.values()),
            "priced_total": round(total_known, 2), "unpriced_lines": missing_price}


NET_LABEL = OrderedDict([("backend", "Back-end"), ("frontend", "Front-end"), ("storage", "Storage"),
                         ("inband", "In-band"), ("oob", "OOB")])
ROLE_LABEL = {"leaf": "Leaf", "spine": "Spine", "super-spine": "Super-spine", "border-leaf": "Border leaf",
              "control-leaf": "Control leaf", "storage-leaf": "Storage leaf", "service-leaf": "Service leaf",
              "inband-access": "Access", "inband-agg": "Aggregation", "inband-core": "Core",
              "oob-access": "Access (compute racks)", "oob-leaf": "Access (network racks)", "oob-agg": "Aggregation", "oob-net-agg": "Network-rack agg",
              "oob-dist": "Distribution", "oob-core": "Core"}
TIER_LABEL = {"nic-leaf": "NIC \u2013 leaf", "leaf-spine": "Leaf \u2013 spine",
              "spine-superspine": "Spine \u2013 super-spine", "border-edge": "Border \u2013 edge router",
              "node-access": "Node \u2013 access", "access-agg": "Access \u2013 aggregation",
              "agg-core": "Aggregation \u2013 core", "leaf-agg": "Access \u2013 aggregation",
              "agg-dist": "Aggregation \u2013 distribution", "dist-core": "Distribution \u2013 core",
              "device-leaf": "Device \u2013 OOB switch (1G)", "mclag-peer": "MC-LAG peer links",
              "all switches": "Switch management ports"}


def role_breakdown(bom: Dict[str, Any]) -> Dict[str, Any]:
    """Summary counts per network and role: switches by role (leaf, spine ...), optics and cables by link tier
    (NIC-leaf, leaf-spine ...). Role quantities exclude spares; the spares row makes optics and cables add up to the
    summary totals."""
    nets: "OrderedDict[str, Dict[str, OrderedDict]]" = OrderedDict()
    for ln in bom["lines"]:
        sec = {"Switches": "switches", "Optics": "optics", "Cables": "cables"}.get(ln["section"])
        if not sec or not ln.get("qty"):
            continue
        net = ln["network"]
        note = str(ln.get("notes") or "")
        if sec == "switches":
            role = "%s \u2014 %s" % (ROLE_LABEL.get(note, note.replace("-", " ").capitalize()), ln["part"])
        else:
            m = re.match(r"^%s ([\w-]+)" % re.escape(net), note)
            key = m.group(1) if m else note
            role = TIER_LABEL.get(key, key.replace("-", " \u2013 ").capitalize())
            if sec == "cables" and "(shuffle)" in note:
                # shuffled NIC cabling: name each part (shuffler box, Y cable, straight cable, trunk ...)
                short = re.sub(r",\s*\d+(\.\d+)?\s*m$", "", ln["part"]).split(" (")[0]
                role = "%s: %s" % (role, short)
        d = nets.setdefault(net, {"switches": OrderedDict(), "optics": OrderedDict(), "cables": OrderedDict()})
        d[sec][role] = d[sec].get(role, 0) + int(ln["qty"])
    rows = []
    order = list(NET_LABEL) + [n for n in nets if n not in NET_LABEL]
    for net in order:
        if net not in nets:
            continue
        d = nets[net]
        rows.append({"network": net, "label": NET_LABEL.get(net, net),
                     **{k: [{"role": r, "qty": q} for r, q in d[k].items()] for k in ("switches", "optics", "cables")},
                     **{k + "_total": sum(d[k].values()) for k in ("switches", "optics", "cables")}})
    spares = {k: sum(c["spares"] for c in bom["consolidated"] if c["section"] == sec)
              for k, sec in (("switches", "Switches"), ("optics", "Optics"), ("cables", "Cables"))}
    return {"rows": rows, "spares": spares}


def parse_view(v) -> Tuple[int, bool]:
    """growth.view: N = everything through phase N; "N only" = just what phase N adds."""
    if v is None or isinstance(v, bool):
        return 0, False
    if isinstance(v, int):
        return v, False
    m = re.match(r"\s*(?:only\s*)?(\d+)\s*(only)?\s*$", str(v), re.I)
    if not m:
        return 0, False
    return int(m.group(1)), bool(m.group(2)) or str(v).strip().lower().startswith("only")


def phase_view(cfg, cat, cl, growth, bom, summary) -> Optional[Dict[str, Any]]:
    """growth.view: swap in the BOM and summary for what is installed through phase N, or for what
    phase N alone adds ("N only"), in place."""
    k, only = parse_view((cfg.get("growth") or {}).get("view"))
    phases = growth["phases"]
    if k == 1:
        only = False                        # Day-1 only and Day-1 through Day-1 are the same thing
    if k < 1 or k > len(phases) or (k == len(phases) and not only):   # through the last phase = full build
        return None
    ph = phases[k - 1]
    start = k - 1 if only else 0
    pv = phases[start - 1] if start else {"nodes_cum": 0, "racks_cum": 0, "gpus_cum": 0, "sus_cum": 0}
    vb = dict(consolidate(lines_through(bom["lines"], growth, cl, k, start), cfg, cat), warnings=bom["warnings"])
    sw: "OrderedDict[str, int]" = OrderedDict()
    for c in vb["consolidated"]:
        if c["section"] == "Switches":
            sw[c["part"]] = c["qty"]
    nodes_v = ph["nodes_cum"] - pv["nodes_cum"]
    summary.update({
        "gpus": ph["gpus_cum"] - pv["gpus_cum"], "nodes": nodes_v,
        "compute_racks": ph["racks_cum"] - pv["racks_cum"],
        "backend_bandwidth_tbps": round(summary["backend_bandwidth_tbps"] * nodes_v / float(cl["nodes"]), 1),
        "switch_count": sum(sw.values()), "switches_by_model": sw,
        "switch_ru": sum(q * cat.switch(m).ru for m, q in sw.items()),
        "optics_total": sum(c["total"] for c in vb["consolidated"] if c["section"] == "Optics"),
        "cables_total": sum(c["total"] for c in vb["consolidated"] if c["section"] == "Cables")})
    if only:
        label = "%s only" % ph["name"]
    else:
        label = phases[0]["name"] if k == 1 else "%s through %s" % (phases[0]["name"], ph["name"])
    return {"phase": k, "mode": "only" if only else "through", "name": ph["name"], "label": label, "bom": vb,
            "sus_cum": ph["sus_cum"], "nodes_cum": ph["nodes_cum"], "racks_cum": ph["racks_cum"],
            "gpus_cum": ph["gpus_cum"], "nodes_from": pv["nodes_cum"], "racks_from": pv["racks_cum"],
            "gpus_from": pv["gpus_cum"], "sus_from": pv["sus_cum"], "nodes_added": nodes_v,
            "racks_added": ph["racks_cum"] - pv["racks_cum"], "gpus_added": ph["gpus_cum"] - pv["gpus_cum"],
            "num_su": growth["su"]["num_su"], "nodes_total": cl["nodes"],
            "racks_total": cl["racks"], "gpus_total": cl["gpus"]}


# ---------------------------------------------------------------------------

def validate(cl, nets, bom) -> List[Dict[str, Any]]:
    checks: List[Dict[str, Any]] = []

    def chk(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    be = nets.get("backend", {})
    if be.get("enabled"):
        pl = be["plane"]
        n_nics = int(be["nic"]["count"])
        ports = cl["nodes"] * n_nics
        G, S = be["nic_groups"], be["port_split"]
        chk("Back-end endpoints balanced across planes",
            ports % G == 0 and pl["endpoints"] == ports // G and pl["endpoints"] * be["planes"] == ports * S,
            "%d endpoints per plane x %d planes (%d NIC groups x %d-way port split) = %d NIC ports x %d legs" % (
                pl["endpoints"], be["planes"], G, S, ports, S))
        chk("Leaf downlink ports within radix", pl["leaf_down_ports_used_max"] <= pl["leaf_down_ports"] or
            pl["tiers"] == 1, "max used %d of %d" % (pl["leaf_down_ports_used_max"], pl["leaf_down_ports"]))
        nic_leaf = [l for l in be["links"] if l["tier"] == "nic-leaf"][0]
        ppc = int(be["nic"].get("ports_per_cage", 1))
        chk("NIC-side optics = NIC cages", nic_leaf["a_total"] * ppc == ports,
            "%d NIC optics for %d NIC ports (%d port(s) per cage)" % (nic_leaf["a_total"], ports, ppc))
        if pl["tiers"] >= 2:
            chk("Spine ports within radix", pl["spine_ports_used"] <= pl["spine_ports"],
                "%d of %d per spine" % (pl["spine_ports_used"], pl["spine_ports"]))
            bw = sum(pl["leaf_down_links"]) * be["endpoint_speed"] * be["planes"]
            chk("Injection bandwidth = leaf downlink bandwidth (all planes)",
                bw == ports * int(be["nic"]["speed"]), "%.1f Tb/s" % (bw / 1000.0))
        chk("Achieved oversubscription reported", True,
            "%.2f:1 at the leaf (requested %.2f:1)" % (pl["achieved_oversub"], be.get("oversub_requested", 1.0)) if pl["tiers"] > 1
            else "single-switch plane — no oversubscription")
    oob = nets.get("oob", {})
    if oob.get("scheme") == "tiered":
        chk("OOB: one access switch per network rack", oob["leaves"] >= oob["network_racks"],
            "%d access switches for %d network racks" % (oob["leaves"], oob["network_racks"]))
        if "core_ports" in oob:
            below = "distribution" if oob.get("dists") else "aggregation"
            chk("OOB: core MC-LAG pair has a port for every %s switch" % below,
                oob["core_ports_used"] <= oob["core_ports"],
                "%d of %d core downlinks per core switch (1 x 100G from each %s switch)" % (
                    oob["core_ports_used"], oob["core_ports"], below))
            if oob.get("dists"):
                chk("OOB: distribution pairs have a port for every aggregation switch",
                    oob["dist_ports_used"] <= oob["dist_ports"],
                    "%d of %d downlinks per distribution switch (%d pairs)" % (
                        oob["dist_ports_used"], oob["dist_ports"], oob["dists"] // 2))
    for name in ("frontend", "storage"):
        n = nets.get(name, {})
        if n.get("enabled") and n.get("leaves"):
            chk("%s leaves within downlink radix" % name,
                n["leaf_down_ports_used_avg"] <= n["leaf_down_ports"],
                "%.1f of %d ports avg per leaf" % (n["leaf_down_ports_used_avg"], n["leaf_down_ports"]))
    fe = nets.get("frontend", {})
    if fe.get("enabled") and fe.get("leaf_groups"):
        lg_ = fe["leaf_groups"]
        mapped = sum(g["nodes"] for g in lg_["groups"])
        worst = max(g["links_per_leaf"] for g in lg_["groups"])
        worst_ports = max(g.get("ports_used", 0) for g in lg_["groups"])
        chk("front-end: every %s on one leaf %s, within leaf radix" % (
                cl["platform"].get("node_term", "node"), "pair" if lg_["group_size"] == 2 else "group"),
            mapped == cl["nodes"] and worst <= lg_["links_per_leaf_max"]
            and worst_ports <= lg_.get("ports_max", worst_ports) + 1e-9,
            "%d of %d mapped to %d leaf %s; max %d of %d links per leaf" % (
                mapped, cl["nodes"], len(lg_["groups"]), "pairs" if lg_["group_size"] == 2 else "groups",
                worst, lg_["links_per_leaf_max"]))
    for lg in [l for n in nets.values() for l in n.get("links", [])]:
        if lg["a"]["kind"] == "switch" and lg["b"]["kind"] == "switch":
            ok = lg["a_ports"] * lg["a"]["split"] >= lg["links"] and lg["b_ports"] * lg["b"]["split"] >= lg["links"]
            if not ok:
                chk("Port count covers links (%s %s)" % (lg["network"], lg["tier"]), False,
                    "a=%d b=%d links=%d" % (lg["a_ports"], lg["b_ports"], lg["links"]))
    errs = [w for w in bom["warnings"] if not w.startswith("NOTE:")]
    chk("No optics/lane compatibility warnings", not errs,
        "; ".join(errs) if errs else "all link ends use matching lane rates")
    return checks


# ---------------------------------------------------------------------------

def run_design(user_cfg: Dict[str, Any], cat: Optional[Catalog] = None) -> Dict[str, Any]:
    cat = cat or Catalog()
    plat = ((user_cfg or {}).get("cluster") or {}).get("platform") or DEFAULTS["cluster"]["platform"]
    pdef = (cat.platforms.get(plat) or {}).get("config_defaults") or {}
    cfg = deep_merge(deep_merge(DEFAULTS, pdef), user_cfg or {})
    try:
        cl = resolve_cluster(cfg, cat)
        st_plan = storage_plan(cfg, cl, (user_cfg or {}).get("storage") or {})
        nets: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        # one rack of a rack-scale system: every GPU is in the same scale-up domain, so there is no east-west
        # scale-out traffic and no back-end fabric to build
        single_rack = bool(cl["platform"].get("rack_scale")) and cl["racks"] == 1
        if cfg["backend"].get("enabled") and single_rack:
            nets["backend"] = {"enabled": False, "skipped": "single_rack"}
        else:
            nets["backend"] = design_backend(cfg, cat, cl) if cfg["backend"].get("enabled") else {"enabled": False}
        nets["frontend"] = design_frontend(cfg, cat, cl, nets["backend"]) if cfg["frontend"].get("enabled") \
            else {"enabled": False}
        ch = frontend_choice(cfg, cat, cl, nets["backend"], nets["frontend"])
        if ch:
            nets["frontend"]["design_choice"] = ch
            cur = next(o for o in ch["options"] if o["selected"])
            alt = next(o for o in ch["options"] if not o["selected"])
            nets["frontend"]["notes"].append(
                "Front-end design: %s (%d leaves, %d spines). %d racks on %d-rack back-end SUs, so the %s design "
                "is also available: %d leaves, %d spines (Leaf placement)." % (
                    cur["label"], cur["leaves_total"], cur["spines"], cl["racks"], ch["su_racks"],
                    alt["label"], alt["leaves_total"], alt["spines"]))
        nets["storage"] = design_storage(cfg, cat, cl)
        if st_plan and nets["storage"].get("enabled"):
            nets["storage"]["plan"] = st_plan
        nets["inband"] = design_inband(cfg, cat, cl)
        data_sw = sum(s["qty"] for n in nets.values() for s in n.get("switches", []))
        extra = sum(int(x.get("count", 0)) for x in (cfg["frontend"].get("extra_endpoints") or [])) \
            if cfg["frontend"].get("enabled") else 0
        st_nodes = int(cfg["storage"]["nodes"]) if cfg["storage"].get("enabled") else 0
        nets["oob"] = design_oob(cfg, cat, cl, data_sw, st_nodes, extra)
    except (CatalogError, DesignError) as e:
        msg = str(e)
        sp = locals().get("st_plan")
        if sp and msg.startswith("frontend") and cfg["storage"].get("mode", "converged") == "converged" \
                and sp["nodes"] > 8:
            msg += (" (the %d storage nodes sized for the %s tier sit on this converged front end: use a dedicated "
                    "storage fabric, a lower tier or faster storage nodes)" % (sp["nodes"], sp["tier"]))
        return {"ok": False, "error": msg, "config": cfg}

    # network racks
    nr = cfg["network_racks"]
    all_sw = [s for n in nets.values() for s in n.get("switches", [])]
    big = [s for s in all_sw if s["role"] not in ("oob-leaf",)]
    n_big = sum(s["qty"] for s in big)
    ru = sum(s["qty"] * cat.switch(s["model"]).ru for s in big)
    net_racks = max(ceil_div(n_big, int(nr["max_switches_per_rack"])), ceil_div(ru, int(nr["usable_ru"]))) if n_big else 0

    layout, lengths = None, None
    if nets["backend"].get("enabled"):
        from .portmap import BackendPortMap
        from .layout import Layout
        dd = {"config": cfg, "cluster": cl, "networks": nets, "platform": cl["platform"]}
        cnt = BackendPortMap(dd).counts()
        if cnt["nic_leaf"] + cnt["fabric"] <= 400000:
            try:
                lay = Layout(dd, cat)
                layout = lay.summary()
                lengths = lay.histograms()
                layout["cable_lengths"] = {k: {("%g" % b): c for b, c in sorted(v.items())}
                                           for k, v in lengths.items() if v}
                net_racks = layout["network_racks"]
                # tiered OOB puts an access switch in every network rack: re-size it for the real rack count
                for _ in range(3):
                    if not (nets["oob"].get("scheme") == "tiered" and nets["oob"]["network_racks"] != net_racks):
                        break
                    nets["oob"] = design_oob(cfg, cat, cl, data_sw, st_nodes, extra, net_racks)
                    lay = Layout(dd, cat)
                    layout = lay.summary()
                    lengths = lay.histograms()
                    layout["cable_lengths"] = {k: {("%g" % b): c for b, c in sorted(v.items())}
                                               for k, v in lengths.items() if v}
                    net_racks = layout["network_racks"]
            except ValueError as e:
                layout = {"error": str(e)}
    all_sw = [s for n in nets.values() for s in n.get("switches", [])]          # OOB may have been re-sized
    ru = sum(s["qty"] * cat.switch(s["model"]).ru for s in all_sw if s["role"] not in ("oob-leaf",))
    bom = build_bom(cfg, cat, nets, cl, lengths)
    try:
        growth = build_growth(cfg, cl, nets, bom, spares_for)
    except DesignError as e:
        return {"ok": False, "error": "Growth: %s" % e, "config": cfg}
    checks = validate(cl, nets, bom)
    # phases must add up to the full BOM
    tot = {}
    for ph in growth["phases"]:
        for it in ph["items"]:
            tot[it["part"]] = tot.get(it["part"], 0) + it["qty"]
    mism = [c["part"] for c in bom["consolidated"] if tot.get(c["part"], 0) != c["qty"]]
    if nets["backend"].get("enabled"):
        from .portmap import BackendPortMap
        pm = BackendPortMap({"networks": nets, "cluster": cl, "config": cfg, "platform": cl["platform"]})
        cnt = pm.counts()
        if cnt["nic_leaf"] + cnt["fabric"] <= 400000:
            v = pm.verify()
            checks.append({"check": "Port map: every NIC leg mapped once, no port reused, within radix",
                           "ok": v["ok"], "detail": "%d NIC-leaf + %d fabric links; %d duplicate ports%s" % (
                               v["nic_rows"], v["fabric_rows"], v["duplicate_ports"],
                               "; %d shuffles, %d mis-wired" % (v["shuffles"], v["shuffle_errors"])
                               if v["shuffles"] else "")})
        else:
            checks.append({"check": "Port map self-check", "ok": True,
                           "detail": "skipped in the design run (%d links); the CLI export still writes full maps"
                                     % (cnt["nic_leaf"] + cnt["fabric"])})
    checks.append({"check": "Growth phases add up to the full BOM", "ok": not mism,
                   "detail": "%d phase(s); %s" % (len(growth["phases"]),
                                                  "mismatch: " + ", ".join(mism) if mism else "every part balances")})
    sw_totals: "OrderedDict[str, int]" = OrderedDict()
    for s in all_sw:
        sw_totals[s["model"]] = sw_totals.get(s["model"], 0) + s["qty"]
    p = cl["platform"]
    summary = {
        "platform": "%s %s" % (p["vendor"], p["name"]),
        "gpus": cl["gpus"], "nodes": cl["nodes"], "compute_racks": cl["racks"],
        "network_racks": net_racks, "switch_count": sum(sw_totals.values()), "switches_by_model": sw_totals,
        "switch_ru": ru,
        "backend_tiers": nets["backend"]["plane"]["tiers"] if nets["backend"].get("enabled") else 0,
        "backend_planes": nets["backend"].get("planes", 0),
        "backend_bandwidth_tbps": nets["backend"].get("bandwidth_tbps", 0),
        "optics_total": sum(c["total"] for c in bom["consolidated"] if c["section"] == "Optics"),
        "cables_total": sum(c["total"] for c in bom["consolidated"] if c["section"] == "Cables"),
        "checks_passed": all(c["ok"] for c in checks),
    }
    assumptions = [
        "Platform values (NIC count/speed/cage, nodes per rack, OOB ports) are typical reference figures "
        "from the catalog; confirm against the exact server SKU.",
        "Supermicro port layouts are from the Supermicro switch index; ASIC generation is inferred from "
        "switching capacity where not stated by Supermicro.",
        "Switch power is not in the catalog; network racks are sized by max %d switches / %d RU per rack — "
        "re-check against real power and cooling budgets." % (nr["max_switches_per_rack"], nr["usable_ru"]),
        ("Back-end fiber lengths come from the modelled hall layout (rack %.1f m wide, %.1f m deep, %.1f m aisles, "
         "+%.0f m rise/drop, +%.0f m slack, rounded up to standard lengths); front-end, storage and OOB cables still "
         "need lengths from the floor plan." % tuple(layout["options"][k] for k in (
             "rack_width_m", "rack_depth_m", "aisle_m", "vertical_m", "slack_m")))
        if layout and "options" in layout else
        "Fiber lengths are not computed: every cable line needs a length from the floor plan.",
        "Spares: %s%% optics, %s%% cables, 1 switch per %s deployed (per model)." % (
            cfg["spares"]["optics_pct"], cfg["spares"]["cables_pct"], cfg["spares"]["switch_per"]),
        "Prices are never estimated by the tool; blank prices mean no price list was supplied.",
        "Scale-up domain (%s) is excluded from the network BOM." % p.get("scale_up", "in-node/in-rack"),
        "Growth: " + growth["policy"] + " Per-phase spares are computed on each phase's own quantities.",
    ]
    if nets["backend"].get("skipped") == "single_rack":
        assumptions.insert(0, "Back-end (scale-out) fabric not built: a single %s rack keeps all %d GPUs in one "
                              "scale-up domain (%s), so there is no east-west traffic between racks. No back-end "
                              "leaves, spines or NIC optics; the back-end NICs stay unconnected until a second rack "
                              "is added." % (re.sub(r"\s+rack$", "", re.sub(r"\s*\(.*?\)", "", p["name"])), cl["gpus"],
                                             (p.get("scale_up") or "in-rack").split(" (")[0]))
    summary["phases"] = len(growth["phases"])
    summary["su_count"] = growth["su"]["num_su"]
    view = phase_view(cfg, cat, cl, growth, bom, summary)
    if view:
        bom = view.pop("bom")
        if view["mode"] == "only":
            assumptions.insert(0, "Phase view: %s. Summary, BOM and topology show only what this phase adds "
                                  "(spines, core and common items are bought on Day-1, spares on the added "
                                  "quantity); the Growth tab still lists every phase." % view["label"])
        else:
            assumptions.insert(0, "Phase view: %s. Summary, BOM and topology show what is installed through that "
                                  "phase (spines and core for the full build, spares on the installed quantity); "
                                  "the Growth tab still lists every phase." % view["label"])
    summary["by_role"] = role_breakdown(bom)
    from .racks import rack_blocks
    summary["rack_blocks"] = rack_blocks(layout, p.get("node_term", "node"), int(cl.get("nodes_per_rack") or 0))
    return {"ok": True, "generated": datetime.datetime.now().isoformat(timespec="seconds"),
            "config": cfg, "cluster": {k: v for k, v in cl.items() if k != "platform"},
            "platform": p, "summary": summary, "networks": nets, "bom": bom, "growth": growth, "layout": layout,
            "view": view,
            "checks": checks, "assumptions": assumptions}
