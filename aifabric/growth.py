"""Growth model: split the target-size BOM into a per-SU block, a core/common block and phases.

Policy
  * The design is sized for the target cluster (cluster section). Spines and super-spines are
    sized for that target and deployed on day 1 ("core"), so adding an SU never re-cables
    existing leaves. Shared infrastructure ("common") is also day 1.
  * Everything else grows with the build-out: back-end leaves and their uplinks per SU,
    NIC-side optics and front-end compute leaves per node, OOB leaves per rack.
  * Phase quantities are cumulative-rounded, so the phases always add up exactly to the
    full BOM (spares are computed per phase on what that phase buys).

Input (all optional)
  growth:
    phases:                    # explicit phases, each in SUs, racks or nodes
      - {name: Day-1, sus: 2}
      - {name: Expansion 1, racks: 14}
      - {name: Expansion 2, nodes: 36}
    unit: racks                # or: grow in sus | racks | nodes | gpus ...
    initial: 10                # ... day-1 amount in that unit ...
    step: 4                    # ... then expansions of this size until the target is reached
    (initial_sus / step_sus still work and mean unit: sus)

  Racks and nodes need not fill an SU: the phase that starts an SU buys that SU's leaves, while NIC
  optics, compute-side cables and per-rack items follow the nodes and racks actually deployed.
"""
from __future__ import annotations

import math
from collections import OrderedDict
from typing import Any, Dict, List

from .clos import DesignError, ceil_div

PER_SU = ("sus", "nodes", "racks")
ORDER = ["Switches", "Software", "Optics", "Cables", "NICs", "Infrastructure"]


def _cum(total: int, frac: float, unit: int = 1) -> int:
    """Cumulative quantity at fraction `frac` of the build-out, in multiples of `unit`."""
    if frac >= 1.0 - 1e-12:
        return total
    q = int(math.ceil(total * frac / float(unit) - 1e-9)) * unit
    return min(q, total)


def su_geometry(cl: Dict[str, Any], nets: Dict[str, Any]) -> Dict[str, Any]:
    be = nets.get("backend", {})
    nodes, npr = cl["nodes"], cl["nodes_per_rack"]
    su_nodes, num_su = nodes, 1
    if be.get("enabled"):
        pl = be["plane"]
        if pl["tiers"] > 1 and pl.get("num_su", 1) > 1:
            su_nodes, num_su = pl["su_nodes"], pl["num_su"]
    return {"su_nodes": su_nodes, "num_su": num_su, "su_racks": su_nodes / float(npr),
            "su_gpus": su_nodes * cl["gpus_per_node"], "nodes": nodes, "nodes_per_rack": npr,
            "gpus_per_node": cl["gpus_per_node"]}


UNITS = ("sus", "racks", "nodes", "gpus")
UNIT_WORD = {"sus": "SU(s)", "racks": "rack(s)", "nodes": "GPU node(s)", "gpus": "GPUs"}


def _to_nodes(unit: str, n: float, geo: Dict[str, Any]) -> int:
    if unit == "sus":
        return int(n) * geo["su_nodes"]
    if unit == "racks":
        return int(math.ceil(float(n) * geo["nodes_per_rack"] - 1e-9))
    if unit == "gpus":                                       # whole nodes: 500 GPUs on 8-GPU nodes -> 63 nodes
        return int(math.ceil(float(n) / geo["gpus_per_node"] - 1e-9))
    return int(n)


def resolve_phases(gcfg: Dict[str, Any], geo: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Phases as node counts. A phase can be given in SUs, racks or nodes; racks and nodes need not
    fill an SU (the leaves of an SU are bought by the phase that starts it)."""
    total = geo["nodes"]
    unit = gcfg.get("unit") or "sus"
    if unit not in UNITS:
        raise DesignError("growth unit must be one of %s" % ", ".join(UNITS))
    initial, step = gcfg.get("initial"), gcfg.get("step")
    if initial is None and gcfg.get("initial_sus"):          # older keys, always in SUs
        unit, initial, step = "sus", gcfg["initial_sus"], gcfg.get("step_sus")
    phases: List[Dict[str, Any]] = []
    if gcfg.get("phases"):
        for i, ph in enumerate(gcfg["phases"]):
            name = ph.get("name") or ("Day-1" if i == 0 else "Expansion %d" % i)
            u = next((k for k in UNITS if ph.get(k)), None)
            if not u:
                raise DesignError("growth phase '%s' needs sus, racks, nodes or gpus" % name)
            phases.append({"name": name, "nodes": _to_nodes(u, ph[u], geo)})
    elif initial:
        phases.append({"name": "Day-1", "nodes": _to_nodes(unit, initial, geo)})
        stepn = _to_nodes(unit, step, geo) if step else 0
        k = 1
        while stepn and sum(p["nodes"] for p in phases) < total:
            phases.append({"name": "Expansion %d" % k, "nodes": stepn})
            k += 1
    else:
        phases.append({"name": "Full build", "nodes": total})
    if any(p["nodes"] < 1 for p in phases):
        raise DesignError("every growth phase must add at least one node")
    if phases[0]["nodes"] > total and not gcfg.get("phases"):
        npr = geo["nodes_per_rack"]
        raise DesignError("Day-1 is %s %s but the whole cluster is %s SU(s) = %s racks = %s GPU nodes = %s GPUs; "
                          "enter a smaller Day-1 amount (or check the Grow by unit)" % (
                              format(int(initial), ","), UNIT_WORD[unit], format(geo["num_su"], ","),
                              format(int(math.ceil(total / float(npr))), ","), format(total, ","),
                              format(total * geo["gpus_per_node"], ",")))
    used = sum(p["nodes"] for p in phases)
    if used > total:
        # clip the last phase(s) to the target instead of failing on a step that overshoots
        over = used - total
        for p in reversed(phases):
            cut = min(over, p["nodes"])
            p["nodes"] -= cut
            over -= cut
            if not over:
                break
        phases = [p for p in phases if p["nodes"] > 0]
        phases[-1]["note"] = "trimmed to the target"
    elif used < total:
        phases.append({"name": "Remaining build-out", "nodes": total - used})
    return phases


def _aggregate(lines: List[Dict[str, Any]], sp: Dict[str, Any], spares_for) -> List[Dict[str, Any]]:
    agg: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
    for ln in sorted(lines, key=lambda x: ORDER.index(x["section"]) if x["section"] in ORDER else 99):
        if not ln["qty"]:
            continue
        a = agg.setdefault(ln["part"], {"section": ln["section"], "part": ln["part"],
                                        "description": ln["description"], "qty": 0})
        a["qty"] += ln["qty"]
    for a in agg.values():
        a["spares"] = spares_for(a["section"], a["qty"], sp)
        a["total"] = a["qty"] + a["spares"]
    return list(agg.values())


def build_growth(cfg: Dict[str, Any], cl: Dict[str, Any], nets: Dict[str, Any], bom: Dict[str, Any],
                 spares_for) -> Dict[str, Any]:
    geo = su_geometry(cl, nets)
    phases = resolve_phases(cfg.get("growth") or {}, geo)
    nodes, racks, npr = cl["nodes"], cl["racks"], cl["nodes_per_rack"]
    sp = cfg["spares"]

    n_cum, prev_sus, prev_r = 0, 0, 0
    prev = {"sus": 0.0, "nodes": 0.0, "racks": 0.0}
    out_phases = []
    for i, ph in enumerate(phases):
        n_cum = min(n_cum + ph["nodes"], nodes)
        cum_sus = min(ceil_div(n_cum, geo["su_nodes"]), geo["num_su"])       # SUs started so far
        r_cum = min(ceil_div(n_cum, npr), racks)
        frac = {"sus": cum_sus / float(geo["num_su"]), "nodes": n_cum / float(nodes),
                "racks": r_cum / float(racks)}
        notes = [ph["note"]] if ph.get("note") else []
        part = n_cum - (cum_sus - 1) * geo["su_nodes"]
        if geo["num_su"] > 1 and n_cum < nodes and part < geo["su_nodes"]:
            notes.append("SU %d partly filled (%d of %d nodes); its leaves are in place" % (
                cum_sus, part, geo["su_nodes"]))
        add_lines = []
        for ln in bom["lines"]:
            d, unit = ln.get("driver", "common"), ln.get("unit", 1)
            if d in PER_SU:
                q = _cum(ln["qty"], frac[d], unit) - _cum(ln["qty"], prev[d], unit)
            else:
                q = ln["qty"] if i == 0 else 0
            if q:
                add_lines.append(dict(ln, qty=q))
        prev = frac
        items = _aggregate(add_lines, sp, spares_for)
        sw: "OrderedDict[str, int]" = OrderedDict()
        for it in items:
            if it["section"] == "Switches":
                sw[it["part"]] = sw.get(it["part"], 0) + it["qty"]
        out_phases.append({
            "name": ph["name"], "note": "; ".join(notes), "sus_added": cum_sus - prev_sus, "sus_cum": cum_sus,
            "nodes_added": ph["nodes"], "racks_added": r_cum - prev_r, "nodes_cum": n_cum, "racks_cum": r_cum, "gpus_cum": n_cum * cl["gpus_per_node"],
            "switches_added": sw, "switch_count_added": sum(sw.values()),
            "optics_added": sum(it["total"] for it in items if it["section"] == "Optics"),
            "cables_added": sum(it["total"] for it in items if it["section"] == "Cables"),
            "items": items})
        prev_sus, prev_r = cum_sus, r_cum

    # one full SU (a block that repeats), and the core / common block
    one = {"sus": 1.0 / geo["num_su"], "nodes": min(geo["su_nodes"], nodes) / float(nodes),
           "racks": min(geo["su_racks"], racks) / float(racks)}
    su_lines, core_lines, common_lines = [], [], []
    for ln in bom["lines"]:
        d = ln.get("driver", "common")
        if d in PER_SU:
            q = _cum(ln["qty"], one[d], ln.get("unit", 1))
            if q:
                su_lines.append(dict(ln, qty=q))
        elif d == "core":
            core_lines.append(ln)
        else:
            common_lines.append(ln)
    return {"policy": "Spines/super-spines sized for the target and deployed on day 1; leaves, optics and "
                      "patching added per SU.",
            "su": geo, "phases": out_phases,
            "su_bom": _aggregate(su_lines, sp, spares_for),
            "core_bom": _aggregate(core_lines, sp, spares_for),
            "common_bom": _aggregate(common_lines, sp, spares_for)}


def lines_through(bom_lines: List[Dict[str, Any]], growth: Dict[str, Any], cl: Dict[str, Any],
                  k: int, start: int = 0) -> List[Dict[str, Any]]:
    """BOM lines installed by phases start+1..k (start=0: cumulative through phase k; core and common
    are day 1, so they only count when start is 0)."""
    geo = growth["su"]

    def frac(j):
        if j < 1:
            return {"sus": 0.0, "nodes": 0.0, "racks": 0.0}
        ph = growth["phases"][j - 1]
        return {"sus": ph["sus_cum"] / float(geo["num_su"]), "nodes": ph["nodes_cum"] / float(cl["nodes"]),
                "racks": ph["racks_cum"] / float(cl["racks"])}
    hi, lo = frac(k), frac(start)
    out = []
    for ln in bom_lines:
        d, unit = ln.get("driver", "common"), ln.get("unit", 1)
        if d in PER_SU:
            q = _cum(ln["qty"], hi[d], unit) - _cum(ln["qty"], lo[d], unit)
        else:
            q = ln["qty"] if start == 0 else 0
        if q:
            out.append(dict(ln, qty=q))
    return out
