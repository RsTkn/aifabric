"""Generic Clos sizing: leaf plans, rail-optimized leaf/spine, 3-tier pods, multiplane.

Everything here is pure arithmetic over the catalog objects — no I/O. Each
sizing function returns a plain dict so the result can go straight to JSON.

Plane modes (back-end)
  nic   NICs of a node are distributed across planes (NICs/node must divide by planes).
  port  every NIC port is broken out across planes (e.g. 800G -> 4 x 200G, one leg per
        plane). Each plane sees every NIC at port_speed / planes — the multiplane design
        used by ConnectX-8 / ConnectX-9 / Vulcano class NICs to keep large clusters at 2 tiers.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from .catalog import Switch, PortGroup


class DesignError(ValueError):
    pass


def ceil_div(a: float, b: float) -> int:
    return int(math.ceil(a / float(b) - 1e-9))


# ---------------------------------------------------------------------------
# Link-group / endpoint descriptors
# ---------------------------------------------------------------------------

def nic_end(nic: Dict[str, Any], label: str, split: int = 1) -> Dict[str, Any]:
    """NIC side of a link. With ports_per_cage > 1 (dual-port NICs on one cage) the transceiver is sized
    for the whole cage: port_speed = cage speed, split = ports x legs per port."""
    ppc = int(nic.get("ports_per_cage", 1))
    return {"kind": "nic", "model": nic.get("model", label), "label": label,
            "cage": nic["cage"], "lane_gbps": int(nic.get("lane_gbps", 100)),
            "port_speed": int(nic["speed"]) * ppc, "split": split * ppc, "heatsink": "flat",
            "cooling": "n/a", "connector": None}


def switch_end(sw: Switch, group: PortGroup, link_speed: int, role: str) -> Dict[str, Any]:
    split = group.split_factor(link_speed)
    if not split:
        raise DesignError(f"{sw.model} {group.cage} {group.speed}G ports cannot run {link_speed}G links "
                          f"(supported breakouts: {group.breakout or 'none'})")
    heat = "flat" if sw.cooling == "liquid" else sw.heatsink
    return {"kind": "switch", "model": sw.model, "label": role, "cage": group.cage,
            "lane_gbps": group.lane_gbps, "port_speed": group.speed, "split": split,
            "heatsink": heat, "cooling": sw.cooling, "connector": group.connector}


def link_group(network: str, tier: str, count: int, speed: int, a: Dict[str, Any],
               b: Dict[str, Any], media: str, a_ports: int, b_ports: int,
               multiplier: int = 1, note: str = "", a_total: Optional[int] = None,
               b_total: Optional[int] = None) -> Dict[str, Any]:
    """`count` links per plane; a_ports/b_ports = faceplate cages consumed per plane.
    a_total/b_total override ports x multiplier (used when one NIC port spans several planes)."""
    return {"network": network, "tier": tier, "links": count, "speed": speed, "a": a, "b": b,
            "media": media, "a_ports": a_ports, "b_ports": b_ports, "multiplier": multiplier,
            "note": note,
            "a_total": a_total if a_total is not None else a_ports * multiplier,
            "b_total": b_total if b_total is not None else b_ports * multiplier}


# ---------------------------------------------------------------------------
# Leaf plan
# ---------------------------------------------------------------------------

def leaf_plan(sw: Switch, endpoint_speed: int, oversub: float, up_speed: Optional[int] = None) -> Dict[str, Any]:
    """Split a switch into downlinks (to endpoints) and uplinks (to spines).
    up_speed=None keeps uplinks at the native port speed; a lower value breaks them out
    (more, slower uplinks -> larger spine radix)."""
    if oversub <= 0:
        raise DesignError("oversubscription must be > 0")
    dg, ug = sw.group("down"), sw.group("up")
    if dg and ug:
        f = dg.split_factor(endpoint_speed)
        if not f:
            raise DesignError(f"{sw.model} downlink ports ({dg.count}x{dg.speed}G {dg.cage}) "
                              f"cannot serve {endpoint_speed}G endpoints")
        d = dg.count
        u = min(ug.count, ceil_div(d * dg.speed / oversub, ug.speed))
    else:
        dg = ug = sw.uniform
        f = dg.split_factor(endpoint_speed)
        if not f:
            raise DesignError(f"{sw.model} ({dg.count}x{dg.speed}G) cannot serve {endpoint_speed}G endpoints "
                              f"(breakouts: {dg.breakout})")
        d = int(math.floor(dg.count * oversub / (oversub + 1.0)))
        u = dg.count - d
    us = int(up_speed or ug.speed)
    fu = ug.split_factor(us)
    if not fu:
        raise DesignError(f"{sw.model} uplinks ({ug.speed}G) cannot run at {us}G")
    return {"down_group": dg, "up_group": ug, "down_ports": d, "split": f,
            "down_links_max": d * f, "up_ports": u, "up_links": u * fu, "up_split": fu,
            "up_speed": us}


def eff_ports(sw: Switch, speed: int) -> int:
    """Links of `speed` the whole switch can terminate (all non-uplink-pinned groups)."""
    total = 0
    for g in sw.ports:
        f = g.split_factor(speed)
        if f and g.role != "up":
            total += g.count * f
    return total


def spine_group(sw: Switch, speed: int) -> PortGroup:
    for g in sw.ports:
        if g.role != "down" and g.split_factor(speed):
            return g
    raise DesignError(f"{sw.model} cannot terminate {speed}G uplinks")


def stripe_spines(n_uplinks_total: int, up_per_leaf: int, spine_eff: int, minimum: int = 2) -> Optional[int]:
    """Smallest spine count S with S | up_per_leaf and capacity for all uplinks."""
    s = max(ceil_div(n_uplinks_total, spine_eff), 1)
    if up_per_leaf >= minimum:
        s = max(s, minimum)
    while s <= up_per_leaf:
        if up_per_leaf % s == 0:
            return s
        s += 1
    return None


def plane_capacity(leaf: Switch, spine: Switch, superspine: Switch, speed: int, oversub: float,
                   up_speed: Optional[int]) -> Dict[str, int]:
    """Max endpoints one plane can hold at 1, 2 and 3 tiers for this switch/speed choice."""
    lp = leaf_plan(leaf, speed, oversub, up_speed)
    sg = spine_group(spine, lp["up_speed"])
    k_sp = sg.count * sg.split_factor(lp["up_speed"])
    ssg = spine_group(superspine, lp["up_speed"])
    k_ss = ssg.count * ssg.split_factor(lp["up_speed"])
    t2 = lp["down_links_max"] * k_sp if lp["up_links"] >= 1 else 0
    t3 = lp["down_links_max"] * (k_sp // 2) * k_ss
    return {"t1": eff_ports(leaf, speed), "t2": t2, "t3": t3}


FE_MIN_LINK = 400         # front-end / storage leaf-spine links are never broken out below this
FE_MAX_SPINES = 64        # a front-end / storage fabric needing more spines than this goes 3-tier


def fe_link_speeds(ug: PortGroup) -> List[int]:
    """Leaf-spine link speeds allowed on a front-end / storage fabric: the native uplink speed, then breakouts
    down to FE_MIN_LINK (fastest first)."""
    out = [ug.speed]
    for f in sorted(ug.breakout):
        if ug.speed % f == 0 and ug.speed // f >= FE_MIN_LINK and ug.split_factor(ug.speed // f):
            out.append(ug.speed // f)
    return sorted(set(out), reverse=True)


LEAF_FULL = 0.95          # SU share of leaf downlinks at which the leaf keeps its whole uplink group


def su_nodes_for(dmax: int, npr: int, su_cfg: Dict[str, Any]) -> int:
    """Scalable-unit size in nodes: leaf downlinks, rounded down to whole racks when aligned."""
    rps = su_cfg.get("racks_per_su")
    if rps:
        n = int(rps) * npr
        if n > dmax:
            raise DesignError("SU of %d racks = %d nodes exceeds %d leaf downlinks" % (int(rps), n, dmax))
        return n
    auto = int(su_cfg.get("auto_racks") or 0)       # platform default (e.g. 3-rack SU for 72-GPU racks), if it fits
    if auto and 0 < auto * npr <= dmax:
        return auto * npr
    if su_cfg.get("align", "rack") == "rack" and 0 < npr <= dmax:
        return (dmax // npr) * npr
    return dmax


# ---------------------------------------------------------------------------
# Back-end (scale-out) fabric — rail optimized, one plane
# ---------------------------------------------------------------------------

def size_backend_plane(nodes: int, rails: int, speed: int, nic_e: Dict[str, Any], nic_ports_total: int,
                       leaf: Switch, spine: Switch, superspine: Switch, oversub: float,
                       rail_optimized: bool, nic_media: str, fabric_media: str,
                       planes: int, up_speed: Optional[int] = None, nodes_per_rack: int = 0,
                       su_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Size one plane: `nodes` x `rails` endpoints at `speed`.
    nic_e is the NIC end (its split = legs per NIC port); nic_ports_total = NIC optics overall."""
    E = nodes * rails
    notes: List[str] = []
    links: List[Dict[str, Any]] = []

    # ---- single switch -----------------------------------------------------
    # Rails are never converged in a rail-optimized back end: with more than one rail per plane every rail gets
    # its own leaf (even when one switch would have the ports), so a single-switch plane only exists for 1 rail
    # or when rail optimization is turned off.
    if E <= eff_ports(leaf, speed) and (rails == 1 or not rail_optimized):
        g = leaf.group("down") or leaf.uniform
        f = g.split_factor(speed)
        sw_e = switch_end(leaf, g, speed, "leaf")
        links.append(link_group("backend", "nic-leaf", E, speed, nic_e, sw_e, nic_media,
                                a_ports=E, b_ports=ceil_div(E, f), multiplier=planes,
                                a_total=nic_ports_total))
        notes.append(f"All {E} endpoints of the plane fit on one {leaf.model}: single-switch plane, no spine.")
        return {"tiers": 1, "endpoints": E, "leaves": 1, "spines": 0, "superspines": 0, "pods": 0,
                "leaf_model": leaf.model, "spine_model": None, "superspine_model": None,
                "rails_per_leaf": rails, "su_nodes": nodes, "num_su": 1,
                "leaf_down_links": [E], "up_per_leaf": 0, "up_speed": 0,
                "links_per_leaf_spine": 0, "achieved_oversub": 0.0,
                "leaf_down_ports_used_max": ceil_div(E, f), "leaf_down_ports": g.count,
                "spine_ports_used": 0, "spine_ports": 0,
                "links": links, "notes": notes}

    lp = leaf_plan(leaf, speed, oversub, up_speed)
    dmax, f, u, up_speed = lp["down_links_max"], lp["split"], lp["up_links"], lp["up_speed"]

    # ---- leaf layout -----------------------------------------------------------
    leaf_full = False         # SU sized to fill the leaf: keep the whole uplink group (room to scale, spine radix)
    if rail_optimized:
        if nodes < dmax:
            # small plane: still one leaf per rail (rails are not converged), leaves only partly filled
            rpl = 1
            su_nodes, num_su = nodes, 1
            leaves = rails
            per_leaf = [nodes] * leaves
            notes.append(f"Small plane: one leaf per rail ({rails} leaves, {nodes} of {dmax} downlinks used each); "
                         f"rails are never converged onto a shared leaf, spines join the rails.")
        else:
            rpl = 1
            su_nodes = su_nodes_for(dmax, nodes_per_rack, su_cfg or {})
            auto_n = int((su_cfg or {}).get("auto_racks") or 0) * nodes_per_rack
            # SU fills the leaf (>= 95% of downlinks, e.g. 126/128): keep the whole uplink group for scale.
            # A leaf with a rack-sized gap left (e.g. 3-rack SU on 54 of 64 ports) stays 1:1.
            leaf_full = su_nodes != auto_n and su_nodes >= LEAF_FULL * dmax
            num_su = ceil_div(nodes, su_nodes)
            leaves = num_su * rails
            per_leaf = []
            for i in range(num_su):
                n_i = min(su_nodes, nodes - i * su_nodes)
                per_leaf += [n_i] * rails
            racks_txt = ""
            if nodes_per_rack and su_nodes % nodes_per_rack == 0:
                racks_txt = f" = {su_nodes // nodes_per_rack} racks"
            elif nodes_per_rack:
                racks_txt = f" = {su_nodes / float(nodes_per_rack):.2f} racks (SU splits racks)"
            notes.append(f"Rail-optimized: scalable unit (SU) = {su_nodes} nodes{racks_txt} x {rails} rails -> "
                         f"{rails} leaves per SU, {num_su} SU(s) per plane; leaf downlinks used "
                         f"{su_nodes}/{dmax} ({100.0 * su_nodes / dmax:.0f}%).")
    else:
        rpl, su_nodes, num_su = rails, nodes, 1
        leaves = ceil_div(E, dmax)
        base, extra = divmod(E, leaves)
        per_leaf = [base + (1 if i < extra else 0) for i in range(leaves)]

    leaf_down_used = [ceil_div(x, f) for x in per_leaf]
    sg = spine_group(spine, up_speed)
    spine_eff = sg.count * sg.split_factor(up_speed)
    total_up = leaves * u
    leaf_e_down = switch_end(leaf, lp["down_group"], speed, "leaf")
    leaf_e_up = switch_end(leaf, lp["up_group"], up_speed, "leaf")
    spine_e = switch_end(spine, sg, up_speed, "spine")

    links.append(link_group("backend", "nic-leaf", E, speed, nic_e, leaf_e_down, nic_media,
                            a_ports=E, b_ports=sum(leaf_down_used), multiplier=planes,
                            a_total=nic_ports_total))

    # 2 tiers: a part-filled leaf (small plane, or the 3-rack SU default for 72-GPU racks below 96 racks) gets exactly
    # the uplink bandwidth of its attached downlinks (busiest leaf, at the requested oversubscription), 1:1. A leaf
    # whose SU fills it (large builds) keeps the whole uplink group, e.g. 126 x 400G down -> 64 x 800G up to 64 spines
    # (Supermicro Helios reference), leaving room to scale. The spine count must divide the uplinks so every leaf
    # stripes evenly over every spine: take the fewest spines that divide the uplink count exactly; only if none
    # fits, round the uplinks up to a multiple of the fewest spines that do.
    S = None
    if leaves <= spine_eff:
        u_full = u
        u_need = u if leaf_full else min(u, max(1, int(math.ceil(max(per_leaf) * speed / (oversub * up_speed) - 1e-9))))
        best = None
        for cand in range(max(ceil_div(leaves * u_need, spine_eff), 2 if u_need >= 2 else 1), u + 1):
            u_c = ceil_div(u_need, cand) * cand
            if u_c > u or leaves * u_c > cand * spine_eff:
                continue
            if best is None or (u_c - u_need, cand) < (best[1] - u_need, best[0]):
                best = (cand, u_c)
            if u_c == u_need:
                break
        if best:
            S, u = best
            total_up = leaves * u
            if u < u_full:
                notes.append(f"Leaf uplinks sized to the attached load: {u} of {u_full} x {up_speed}G per leaf "
                             f"({max(per_leaf)} x {speed}G down), {u // S} to each of {S} spines.")
    achieved = max(per_leaf) * speed / float(u * up_speed) if u else 0.0
    if up_speed != lp["up_group"].speed:
        notes.append(f"Uplinks broken out to {up_speed}G ({lp['up_ports']} x {lp['up_group'].speed}G ports -> "
                     f"{u} uplinks) to raise spine radix to {spine_eff}.")

    if S is not None:
        lps = u // S
        spine_used = leaves * lps
        links.append(link_group("backend", "leaf-spine", total_up, up_speed, leaf_e_up, spine_e,
                                fabric_media, a_ports=ceil_div(total_up, leaf_e_up["split"]),
                                b_ports=S * ceil_div(spine_used, spine_e["split"]), multiplier=planes))
        if spine_used < spine_eff:
            notes.append(f"Spine ports used {spine_used}/{spine_eff} -> room for "
                         f"{(spine_eff - spine_used) // lps} more leaves per plane without a new spine.")
        else:
            notes.append("Spine tier is exactly full: growth needs more planes, a 3rd tier or larger spines.")
        return {"tiers": 2, "endpoints": E, "leaves": leaves, "spines": S, "superspines": 0, "pods": 0,
                "leaf_model": leaf.model, "spine_model": spine.model, "superspine_model": None,
                "rails_per_leaf": rpl, "su_nodes": su_nodes, "num_su": num_su,
                "leaf_down_links": per_leaf, "up_per_leaf": u, "up_speed": up_speed,
                "links_per_leaf_spine": lps, "achieved_oversub": round(achieved, 3),
                "leaf_down_ports_used_max": max(leaf_down_used), "leaf_down_ports": lp["down_ports"],
                "spine_ports_used": spine_used, "spine_ports": spine_eff,
                "links": links, "notes": notes}

    # ---- 3-tier ------------------------------------------------------------------
    # one link from each leaf to each spine of its pod: uplinks (= pod spines) sized 1:1 to the attached load,
    # unless the SU fills the leaf (then the whole uplink group, as in 2 tiers)
    if not leaf_full:
        u = min(u, max(1, int(math.ceil(max(per_leaf) * speed / (oversub * up_speed) - 1e-9))))
    total_up = leaves * u
    achieved = max(per_leaf) * speed / float(u * up_speed)
    half = spine_eff // 2
    leaves_per_su = rails // rpl
    lp_pod = (half // leaves_per_su) * leaves_per_su if rail_optimized else half
    if lp_pod == 0:
        raise DesignError("Spine radix too small to hold one scalable unit per pod")
    pods = ceil_div(leaves, lp_pod)
    aggs_per_pod = u
    ssg = spine_group(superspine, up_speed)
    ss_eff = ssg.count * ssg.split_factor(up_speed)
    per_group = ceil_div(pods * half, ss_eff)
    while per_group <= half and half % per_group:
        per_group += 1
    if per_group > half:
        raise DesignError(f"Plane of {E} endpoints exceeds 3-tier capacity with {spine.model}/"
                          f"{superspine.model}; add planes or use a larger-radix switch.")
    SS = u * per_group
    aggs = pods * aggs_per_pod
    agg_up_total = aggs * half
    ss_e = switch_end(superspine, ssg, up_speed, "super-spine")
    links.append(link_group("backend", "leaf-spine", total_up, up_speed, leaf_e_up, spine_e,
                            fabric_media, a_ports=ceil_div(total_up, leaf_e_up["split"]),
                            b_ports=ceil_div(total_up, spine_e["split"]), multiplier=planes))
    links.append(link_group("backend", "spine-superspine", agg_up_total, up_speed, spine_e, ss_e,
                            fabric_media, a_ports=ceil_div(agg_up_total, spine_e["split"]),
                            b_ports=ceil_div(agg_up_total, ss_e["split"]), multiplier=planes))
    notes.append(f"3-tier: {pods} pod(s) of up to {lp_pod} leaves; {aggs_per_pod} spines per pod; "
                 f"{u} super-spine group(s) x {per_group}.")
    notes.append("3-tier adds a switch hop and optics on every path — compare the plane options: more planes "
                 "or a higher-radix (TH6) switch may keep each plane at 2 tiers.")
    return {"tiers": 3, "endpoints": E, "leaves": leaves, "spines": aggs, "superspines": SS, "pods": pods,
            "leaf_model": leaf.model, "spine_model": spine.model, "superspine_model": superspine.model,
            "rails_per_leaf": rpl, "su_nodes": su_nodes, "num_su": num_su,
            "leaf_down_links": per_leaf, "up_per_leaf": u, "up_speed": up_speed,
            "links_per_leaf_spine": 1, "achieved_oversub": round(achieved, 3),
            "leaf_down_ports_used_max": max(leaf_down_used), "leaf_down_ports": lp["down_ports"],
            "spine_ports_used": lp_pod + half, "spine_ports": spine_eff,
            "leaves_per_pod": lp_pod, "superspine_per_group": per_group,
            "links": links, "notes": notes}


# ---------------------------------------------------------------------------
# Front-end / storage (dual-homed leaf/spine, not rail-optimized)

def size_ethernet_fabric(network: str, classes: List[Dict[str, Any]], leaf: Switch, spine: Switch,
                         oversub: float, dual_homed: bool, nic_media: str, fabric_media: str,
                         border_leaves: int, leaves_override: Optional[int] = None,
                         service_leaves: int = 0,
                         leaf_roles: Optional[List[Dict[str, Any]]] = None,
                         compute_loads: Optional[List[float]] = None) -> Dict[str, Any]:
    """classes: [{name, count, ports, speed, cage, lane_gbps, model}] endpoint classes.
    A class with "_service": True sits on dedicated service leaves (counted in service_leaves), not on the
    compute leaves. leaves_override fixes the compute leaf count (e.g. leaves per scalable unit).
    leaf_roles: the non-compute leaves with their own load, [{role, leaves, down_gbps (per leaf)}] — each gets
    uplinks 1:1 with its own load; non-compute leaves not listed are sized like a compute leaf.
    compute_loads: per compute leaf downlink Gb/s (from the leaf groups), so each leaf is sized to its own load."""
    notes: List[str] = []
    links: List[Dict[str, Any]] = []
    classes = [c for c in classes if c["count"] and c["ports"]]
    if not classes:
        return {"enabled": False}
    speeds = sorted({int(c["speed"]) for c in classes})
    # SerDes lanes must match end to end: the front-end / storage NICs (BlueField, Salina, ...) run 100G lanes, so a
    # 200G-lane TH6 switch (SSE-T8264S / SSE-T8264C) can be neither leaf nor spine here (a switch whose
    # lanes are faster than the NIC's, or a spine faster than the leaf uplinks, cannot link up)
    dg0 = leaf.group("down") or leaf.uniform
    for c in classes:
        if dg0.lane_gbps > int(c.get("lane_gbps") or 100):
            raise DesignError(f"{network}: {leaf.model} leaf has {dg0.lane_gbps}G SerDes lanes but {c['name']} use "
                              f"{int(c.get('lane_gbps') or 100)}G lanes; pick a {int(c.get('lane_gbps') or 100)}G-lane "
                              f"leaf (e.g. SSE-T8164, SSE-T8196, SSE-T8032)")
    ug0 = leaf.group("up") or leaf.uniform
    sl = {g.lane_gbps for g in spine.ports if g.role != "down"}
    if max(sl) > ug0.lane_gbps:
        raise DesignError(f"{network}: {spine.model} spine has {'/'.join(str(x) for x in sorted(sl))}G SerDes lanes, "
                          f"{leaf.model} leaf uplinks {ug0.lane_gbps}G lanes; pick a {ug0.lane_gbps}G-lane spine "
                          f"(e.g. SSE-T8164)")
    lp = leaf_plan(leaf, speeds[0], oversub)
    dg = lp["down_group"]
    # native downlink ports consumed (fractional where a cage breaks out)
    native_need = 0.0
    for c in classes:
        f = dg.split_factor(int(c["speed"]))
        if not f:
            raise DesignError(f"{network}: {leaf.model} downlinks cannot serve {c['speed']}G ({c['name']})")
        c["_split"] = f
        if not c.get("_service"):
            native_need += c["count"] * c["ports"] / float(f)
    leaves = max(ceil_div(native_need, lp["down_ports"]), 1)
    if dual_homed and leaves % 2:
        leaves += 1
    if leaves_override:
        leaves = int(leaves_override)
    if dual_homed:
        notes.append("Endpoints dual-homed to a leaf pair (EVPN multihoming / MLAG); leaves deployed in pairs.")

    E = sum(c["count"] * c["ports"] for c in classes)
    used_native_total = 0
    for c in classes:
        n = c["count"] * c["ports"]
        f = c["_split"]
        b_ports = ceil_div(n, f)
        used_native_total += b_ports
        links.append(link_group(network, "nic-leaf", n, int(c["speed"]),
                                nic_end(c, c["name"]), switch_end(leaf, dg, int(c["speed"]), "leaf"),
                                nic_media, a_ports=n, b_ports=b_ports, note=c["name"]))

    up_speed = lp["up_speed"]
    border_leaves = border_leaves + service_leaves     # every non-compute leaf uplinks like a border leaf
    # size uplinks to the bandwidth actually attached (not the full uplink group)
    need_bw = native_need / leaves * dg.speed / oversub
    u_max = lp["up_ports"]
    u = min(u_max, max(2, ceil_div(need_bw, up_speed)))
    total_leaves = leaves + border_leaves
    collapsed = leaves <= 2 and border_leaves == 0
    S = 0
    leaf_uplinks: List[Dict[str, Any]] = []
    c_bw = 0.0
    if not collapsed:
        # try native uplinks first, then broken-out uplinks (more spine radix) until 2 tiers fit
        ug = lp["up_group"]
        native_up = up_speed
        base_u = u
        S = None
        allowed = fe_link_speeds(ug)
        for us in allowed:
            fu = native_up // us
            try:
                sg = spine_group(spine, us)
            except DesignError:
                continue
            spine_eff = sg.count * sg.split_factor(us)
            if total_leaves > spine_eff:
                continue
            u_links, u_max_links = base_u * fu, u_max * fu
            # pick the spine count first, then round uplinks up to a multiple of it (even striping)
            for cand in range(max(2, ceil_div(total_leaves * u_links, spine_eff)),
                              min(u_max_links, FE_MAX_SPINES) + 1):
                u_c = ceil_div(u_links, cand) * cand
                if u_c <= u_max_links and total_leaves * u_c <= cand * spine_eff:
                    S, u, up_speed = cand, u_c, us
                    break
            if S:
                break
        if S is None:
            return _ethernet_three_tier(network, classes, links, notes, leaf, spine, lp, leaves, border_leaves,
                                        service_leaves, native_need, E, fabric_media, oversub, dual_homed,
                                        leaves_override, leaf_roles)
        if up_speed != native_up:
            notes.append(f"Uplinks broken out to {up_speed}G so the spine tier can reach {total_leaves} leaves.")
        # 1:1 per leaf: every leaf gets the uplink bandwidth of its own downlinks (compute leaves by their actual
        # load when compute_loads is given, else the busiest), in links that stripe evenly over the spines. A port
        # may run as 2 legs, one to each of 2 spines, so e.g. 7.2T down = 9 x 800G ports = 18 x 400G links, 9 to each
        # of 2 spines. Spines: start from the count above, add more only if the 1:1 uplinks do not fit.
        busiest = native_need / float(leaves) if leaves_override else \
            min(float(lp["down_ports"]), native_need / (2.0 if dual_homed else 1.0))
        c_bw = busiest * dg.speed / oversub
        roles = []
        if compute_loads and len(compute_loads) == leaves:
            for bw in sorted(set(round(x, 3) for x in compute_loads), reverse=True):
                roles.append({"role": "compute", "leaves": sum(1 for x in compute_loads if round(x, 3) == bw),
                              "down_gbps": bw / oversub})
            c_bw = roles[0]["down_gbps"]
        else:
            roles.append({"role": "compute", "leaves": leaves, "down_gbps": c_bw})
        listed = 0
        for r_ in leaf_roles or []:
            if r_.get("leaves"):
                roles.append({"role": r_["role"], "leaves": int(r_["leaves"]), "down_gbps": float(r_["down_gbps"]) / oversub})
                listed += int(r_["leaves"])
        if total_leaves - leaves - listed > 0:
            roles.append({"role": "other", "leaves": total_leaves - leaves - listed, "down_gbps": c_bw})
        speeds = [x for x in allowed if x in (up_speed, up_speed // 2)]
        pick = None
        for s_c in range(max(S, 2 if total_leaves > 1 else 1),
                         min(u_max * max(ug.speed // speeds[-1], 1), FE_MAX_SPINES) + 1):
            for us in speeds:
                try:
                    sg_u = spine_group(spine, us)
                except DesignError:
                    continue
                eff_u = sg_u.count * sg_u.split_factor(us)
                per_port = max(ug.speed // us, 1)
                ls = [max(s_c, ceil_div(ceil_div(int(math.ceil(r_["down_gbps"] - 1e-6)), us), s_c) * s_c)
                      for r_ in roles]
                tot = sum(l_ * r_["leaves"] for l_, r_ in zip(ls, roles))
                if tot > s_c * eff_u or total_leaves > eff_u or max(ls) > u_max * per_port:
                    continue
                # least spare compute-leaf uplink bandwidth (exact 1:1), then the faster link (fewer fibers)
                spare = sum((l_ * us - r_["down_gbps"]) * r_["leaves"] for l_, r_ in zip(ls, roles)
                            if r_["role"] == "compute")
                if pick is None or (spare, -us) < pick[0]:
                    pick = ((spare, -us), us, s_c, ls, sg_u, tot)
            if pick:
                break
        if not pick:
            # the 1:1 uplinks do not fit on FE_MAX_SPINES spines at >= FE_MIN_LINK: go 3-tier
            notes[:] = [x for x in notes if not x.startswith("Uplinks broken out")]
            return _ethernet_three_tier(network, classes, links, notes, leaf, spine, lp, leaves, border_leaves,
                                        service_leaves, native_need, E, fabric_media, oversub, dual_homed,
                                        leaves_override, leaf_roles, compute_loads)
        _, up_speed, S, ls, sg, tot = pick
        for r_, l_ in zip(roles, ls):
            r_["uplinks"], r_["up_speed"] = l_, up_speed
        u = ls[0]
        le = switch_end(leaf, ug, up_speed, "leaf")
        se = switch_end(spine, sg, up_speed, "spine")
        links.append(link_group(network, "leaf-spine", tot, up_speed, le, se, fabric_media,
                                a_ports=sum(ceil_div(r_["uplinks"], le["split"]) * r_["leaves"] for r_ in roles),
                                b_ports=ceil_div(tot, se["split"])))
        leaf_uplinks = roles
        if border_leaves - service_leaves:
            notes.append(f"{border_leaves - service_leaves} border leaves ({leaf.model}) connect the fabric to the DC core / "
                         f"internet edge; their external uplinks are not in this BOM.")
    else:
        notes.append("Two leaves only: collapsed leaf pair, no spine tier. Uplinks go straight to the DC core.")
    per_leaf_bw = native_need / leaves * dg.speed
    achieved = per_leaf_bw / float(u * up_speed) if u else 0.0
    if leaf_uplinks:
        achieved = c_bw * oversub / float(u * up_speed)
    return {"enabled": True, "endpoints": E, "leaves": leaves, "border_leaves": border_leaves - service_leaves,
            "service_leaves": service_leaves,
            "spines": S, "superspines": 0, "tiers": 2 if S else 1, "leaf_model": leaf.model, "spine_model": spine.model if S else None,
            "up_per_leaf": u, "up_speed": up_speed, "achieved_oversub": round(achieved, 3),
            "leaf_down_ports": lp["down_ports"], "leaf_down_ports_used_avg": round(native_need / leaves, 1),
            "classes": [{k: v for k, v in c.items() if not k.startswith("_")} for c in classes],
            "links": links, "notes": notes, "collapsed": collapsed,
            "leaf_uplinks": leaf_uplinks}


def _ethernet_three_tier(network, classes, links, notes, leaf, spine, lp, leaves, border_leaves, service_leaves,
                         native_need, E, fabric_media, oversub, dual_homed, leaves_override, leaf_roles,
                         compute_loads=None):
    """Leaf / pod-spine / super-spine for front-end or storage fabrics that do not fit 2 tiers on FE_MAX_SPINES
    spines with leaf-spine links of FE_MIN_LINK or faster. Every leaf gets uplinks 1:1 with its own load; each
    spine sends as many links up to its super-spine plane as it receives from its leaves (1:1)."""
    dg, ug = lp["down_group"], lp["up_group"]
    total_leaves = leaves + border_leaves
    busiest = native_need / float(leaves) if leaves_override else \
        min(float(lp["down_ports"]), native_need / (2.0 if dual_homed else 1.0))
    c_bw = max(compute_loads) / oversub if compute_loads else busiest * dg.speed / oversub
    roles = [{"role": "compute", "leaves": leaves, "down_gbps": c_bw}]
    listed = 0
    for r_ in leaf_roles or []:
        if r_.get("leaves"):
            roles.append({"role": r_["role"], "leaves": int(r_["leaves"]), "down_gbps": float(r_["down_gbps"]) / oversub})
            listed += int(r_["leaves"])
    if total_leaves - leaves - listed > 0:
        roles.append({"role": "other", "leaves": total_leaves - leaves - listed, "down_gbps": c_bw})
    best = None
    for us in fe_link_speeds(ug):
        try:
            sg = spine_group(spine, us)
        except DesignError:
            continue
        k = sg.count * sg.split_factor(us)
        half = k // 2
        cap = lp["up_ports"] * (ug.speed // us)
        u_need = max(int(math.ceil(max(r_["down_gbps"] for r_ in roles) / float(us) - 1e-9)), 1)
        if u_need > cap:
            continue
        # spines per pod: a divisor of the leaf's full uplink count (room to grow, e.g. 64 not 63), as many as
        # fit (<= FE_MAX_SPINES), each leaf striped evenly over them
        for s_pod in range(min(cap, FE_MAX_SPINES), 0, -1):
            u_c = ceil_div(u_need, s_pod) * s_pod
            if cap % s_pod == 0 and u_c <= cap and half * s_pod >= u_c and s_pod <= u_c:
                break
        else:
            continue
        ls = [max(s_pod, ceil_div(int(math.ceil(r_["down_gbps"] / float(us) - 1e-9)), s_pod) * s_pod) for r_ in roles]
        # compute leaves fill compute pods (s_pod spines each); storage / service / border leaves go in a services
        # pod whose s_svc spines (s_svc | s_pod) each serve s_pod / s_svc super-spine planes
        cap_links = half * s_pod
        unit = 2 if dual_homed else 1
        pod_list: List[Dict[str, Any]] = []

        def fill(rs, kind):
            cur = None
            for r_, l_ in rs:
                left = r_["leaves"]
                while left > 0:
                    n_ = min(unit, left)
                    if cur is None or cur["links"] + n_ * l_ > cap_links:
                        cur = {"kind": kind, "roles": {}, "leaves": 0, "links": 0, "spines": s_pod}
                        pod_list.append(cur)
                    cur["roles"][r_["role"]] = cur["roles"].get(r_["role"], 0) + n_
                    cur["leaves"] += n_
                    cur["links"] += n_ * l_
                    left -= n_
        fill([(r_, l_) for r_, l_ in zip(roles, ls) if r_["role"] == "compute"], "compute")
        svc_roles = [r_ for r_ in roles if r_["role"] != "compute"]
        fill([(r_, l_) for r_, l_ in zip(roles, ls) if r_["role"] != "compute"], "services")
        pods = len(pod_list)
        full_down = max(pd["links"] for pd in pod_list if pd["kind"] == "compute") // s_pod \
            if any(pd["kind"] == "compute" for pd in pod_list) else 1
        ok = None
        for per_group in range(1, half + 1):
            if full_down % per_group:
                continue
            used = 0               # super-spine ports used per plane
            for pd in pod_list:
                if pd["kind"] == "compute":
                    pd["spine_down"] = pd["links"] // s_pod
                    pd["spine_up"] = ceil_div(pd["spine_down"], per_group) * per_group
                    pd["ss_links_per_plane"] = pd["spine_up"]
                    continue
                # services pod: fewest spines (a divisor of s_pod) that carry its leaves non-blocking
                for s_svc in [x for x in range(2 if s_pod > 1 else 1, s_pod + 1) if s_pod % x == 0]:
                    m = (s_pod // s_svc) * per_group               # super-spines each services spine reaches
                    lk = {r_["role"]: max(s_svc, ceil_div(int(math.ceil(r_["down_gbps"] / float(us) - 1e-9)), s_svc) * s_svc)
                          for r_ in svc_roles}
                    links_ = sum(lk[r] * c for r, c in pd["roles"].items())
                    down = links_ // s_svc
                    up = ceil_div(down, m) * m
                    if down + up <= k:
                        pd.update({"spines": s_svc, "links": links_, "spine_down": down, "spine_up": up,
                                   "leaf_uplinks": lk, "ss_links_per_plane": up * s_svc // s_pod})
                        break
                else:
                    pd["spine_up"] = None
            if any(pd.get("spine_up") is None for pd in pod_list):
                continue
            used = sum(pd["ss_links_per_plane"] for pd in pod_list)
            if used <= per_group * k:
                ok = per_group
                break
        if ok is None:
            continue
        per_group = ok
        SS = s_pod * per_group
        spines = sum(pd["spines"] for pd in pod_list)
        L = sum(pd["links"] for pd in pod_list)
        L_up = sum(pd["spine_up"] * pd["spines"] for pd in pod_list)
        ups = [pd["spine_up"] for pd in pod_list]
        svc_lk = next((pd["leaf_uplinks"] for pd in pod_list if pd["kind"] == "services"), {})
        ls = [svc_lk.get(r_["role"], l_) for r_, l_ in zip(roles, ls)]
        key = (spines + SS, -us)
        if best is None or key < best[0]:
            lp_pod = max(pd["leaves"] for pd in pod_list)
            pod_list = [dict(pd) for pd in pod_list]
            best = (key, us, sg, s_pod, lp_pod, pods, ls, L, spines, SS, per_group, pod_list, ups, L_up)
    if best is None:
        raise DesignError(f"{network}: {total_leaves} leaves exceed the 3-tier capacity of {spine.model} "
                          f"at >= {FE_MIN_LINK}G leaf-spine links")
    _, up_speed, sg, s_pod, lp_pod, pods, ls, L, spines, SS, per_group, pod_list, ups, L_up = best
    for i, pd in enumerate(pod_list):
        pd["pod"] = i + 1
    for r_, l_ in zip(roles, ls):
        r_["uplinks"], r_["up_speed"] = l_, up_speed
    le = switch_end(leaf, ug, up_speed, "leaf")
    se = switch_end(spine, sg, up_speed, "spine")
    sse = switch_end(spine, sg, up_speed, "super-spine")
    links.append(link_group(network, "leaf-spine", L, up_speed, le, se, fabric_media,
                            a_ports=sum(ceil_div(r_["uplinks"], le["split"]) * r_["leaves"] for r_ in roles),
                            b_ports=ceil_div(L, se["split"])))
    links.append(link_group(network, "spine-superspine", L_up, up_speed, se, sse, fabric_media,
                            a_ports=ceil_div(L_up, se["split"]), b_ports=ceil_div(L_up, sse["split"])))
    if up_speed != ug.speed:
        notes.append(f"Leaf-spine links at {up_speed}G ({ug.speed}G ports broken out; never below {FE_MIN_LINK}G).")
    notes.append(f"3-tier: a 2-tier fabric would need more than {FE_MAX_SPINES} spines at >= {FE_MIN_LINK}G links. "
                 f"{pods} pod(s) of up to {lp_pod} leaves, {s_pod} spines per pod ({spines} spines), {SS} super-spines "
                 f"in {s_pod} planes of {per_group} ({spine.model}). Spine j of every compute pod connects to the {per_group} "
                 f"super-spines of plane j; each spine sends up at least as many links as it receives from its leaves "
                 f"(non-blocking), striped evenly. Pods: " +
                 "; ".join("%s pod %d: %s, %d spines" % (pd["kind"], pd["pod"], ", ".join(
                     "%d %s" % (v, k_) for k_, v in pd["roles"].items()), pd["spines"]) for pd in pod_list) + ".")
    if border_leaves - service_leaves:
        notes.append(f"{border_leaves - service_leaves} border leaves ({leaf.model}) connect the fabric to the DC core / "
                     f"internet edge; their external uplinks are not in this BOM.")
    u = ls[0]
    return {"enabled": True, "endpoints": E, "leaves": leaves, "border_leaves": border_leaves - service_leaves,
            "service_leaves": service_leaves,
            "spines": spines, "superspines": SS, "tiers": 3, "leaf_model": leaf.model, "spine_model": spine.model,
            "up_per_leaf": u, "up_speed": up_speed, "achieved_oversub": round(c_bw * oversub / float(u * up_speed), 3),
            "pods": pods, "leaves_per_pod": lp_pod, "spines_per_pod": s_pod, "superspines_per_plane": per_group,
            "pod_plan": pod_list,
            "leaf_down_ports": lp["down_ports"], "leaf_down_ports_used_avg": round(native_need / leaves, 1),
            "classes": [{kk: v for kk, v in c.items() if not kk.startswith("_")} for c in classes],
            "links": links, "notes": notes, "collapsed": False, "leaf_uplinks": roles}
