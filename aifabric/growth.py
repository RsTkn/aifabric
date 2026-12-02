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
    phases:                    # explicit phases, each in SUs or racks
      - {name: Day-1, sus: 2}
      - {name: Expansion 1, racks: 14}
    initial_sus: 2             # or: day-1 SUs ...
    step_sus: 1                # ... then expansions of this many SUs until the target is reached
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
            "su_gpus": su_nodes * cl["gpus_per_node"]}


def resolve_phases(gcfg: Dict[str, Any], geo: Dict[str, Any]) -> List[Dict[str, Any]]:
    num_su = geo["num_su"]
    phases: List[Dict[str, Any]] = []
    if gcfg.get("phases"):
        for i, ph in enumerate(gcfg["phases"]):
            name = ph.get("name") or ("Day-1" if i == 0 else "Expansion %d" % i)
            if ph.get("sus"):
                n = int(ph["sus"])
            elif ph.get("racks"):
                n = int(math.ceil(float(ph["racks"]) / geo["su_racks"] - 1e-9))
            else:
                raise DesignError("growth phase '%s' needs sus or racks" % name)
            phases.append({"name": name, "sus": n})
    elif gcfg.get("initial_sus"):
        phases.append({"name": "Day-1", "sus": int(gcfg["initial_sus"])})
        step = int(gcfg.get("step_sus") or 0)
        k = 1
        while step and sum(p["sus"] for p in phases) < num_su:
            phases.append({"name": "Expansion %d" % k, "sus": step})
            k += 1
    else:
        phases.append({"name": "Full build", "sus": num_su})
    used = sum(p["sus"] for p in phases)
    if used > num_su:
        # clip the last phase(s) to the target instead of failing on a step that overshoots
        over = used - num_su
        for p in reversed(phases):
            cut = min(over, p["sus"])
            p["sus"] -= cut
            over -= cut
            if not over:
                break
        phases = [p for p in phases if p["sus"] > 0]
        phases[-1]["note"] = "trimmed to the %d-SU target" % num_su
    elif used < num_su:
        phases.append({"name": "Remaining build-out", "sus": num_su - used})
    if any(p["sus"] < 1 for p in phases):
        raise DesignError("every growth phase must add at least one SU")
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

    cum_sus = 0
    prev = {"sus": 0.0, "nodes": 0.0, "racks": 0.0}
    out_phases = []
    for i, ph in enumerate(phases):
        cum_sus += ph["sus"]
        n_cum = min(cum_sus * geo["su_nodes"], nodes)
        r_cum = min(ceil_div(n_cum, npr), racks)
        frac = {"sus": cum_sus / float(geo["num_su"]), "nodes": n_cum / float(nodes),
                "racks": r_cum / float(racks)}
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
            "name": ph["name"], "note": ph.get("note", ""), "sus_added": ph["sus"], "sus_cum": cum_sus,
            "nodes_cum": n_cum, "racks_cum": r_cum, "gpus_cum": n_cum * cl["gpus_per_node"],
            "switches_added": sw, "switch_count_added": sum(sw.values()),
            "optics_added": sum(it["total"] for it in items if it["section"] == "Optics"),
            "cables_added": sum(it["total"] for it in items if it["section"] == "Cables"),
            "items": items})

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
