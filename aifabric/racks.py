"""Rack blocks: the cluster as it is sold, in five rack blocks.

  1. Compute               server racks
  2. Rail-pod network      E/W (back-end) and N/S (front-end) leaf racks of each SU / rail pod, plus its
                           shuffler box racks
  3. E/W spine             back-end spine and super-spine racks
  4. N/S spine             front-end spine and super-spine racks
  5. Service aggregation   service leaf racks (border / control / storage leaves), storage and control node racks,
                           storage fabric racks and OOB racks (OOB aggregation and core switches)

Counts come from the hall layout (aifabric/layout.py), so they match the Layout tab and rack elevations.
"""
import re
from collections import OrderedDict
from typing import Any, Dict, List

BLOCKS = ("Compute", "Rail-pod network", "E/W spine", "N/S spine", "Service aggregation")

# layout rack kind -> (block, rack type)
KIND = {
    "leaf": ("Rail-pod network", "Rail-pod leaf rack (E/W + N/S leaves)"),
    "patch": ("Rail-pod network", "Rail-pod shuffler box rack"),
    "be-spine": ("E/W spine", "E/W spine rack"),
    "fe-spine": ("N/S spine", "N/S spine rack"),
    "svc-leaf": ("Service aggregation", "Service leaf rack"),
    "storage": ("Service aggregation", "Storage node rack"),
    "control": ("Service aggregation", "Control node rack"),
    "storage-net": ("Service aggregation", "Storage fabric rack"),
    "oob": ("Service aggregation", "OOB rack (aggregation + core)"),
    "mgmt": ("Service aggregation", "Management overflow rack"),
}

_NET = {"FRO": "N/S", "STO": "Storage", "INB": "In-band", "OOB": "OOB"}
_WORD = {"agg": "aggregation", "dist": "distribution", "net": "network-rack"}


def device_role(name: str, model: str) -> str:
    """What a layout device is, from its name (see layout.py and portmap.py naming)."""
    if name.startswith("SHB-") or model.startswith("MMC-16 shuffler box"):
        return "MMC-16 shuffler box"
    if name.startswith("STO-NODE"):
        return "Storage node"
    if name.startswith("CTL-NODE"):
        return "Control / head node"
    if re.match(r"^P\d+-SU\d+-L", name) or re.match(r"^P\d+-L\d", name):
        return "E/W leaf"
    if re.match(r"^P\d+-SS", name):
        return "E/W super-spine"
    if re.match(r"^P\d+-S\d", name):
        return "E/W spine"
    if name.startswith("FE-SU"):
        return "N/S leaf"
    m = re.match(r"^(FRO|STO|INB|OOB)-(.+)-\d+$", name)
    if m:
        net, role = _NET[m.group(1)], m.group(2).replace("-", " ")
        if net == "N/S" and role in ("leaf", "spine", "superspine", "super spine"):
            return "N/S " + ("super-spine" if "super" in role else role)
        if net == "N/S":
            return role[:1].upper() + role[1:]                 # border / control / storage leaf
        words = role.split()
        if words and words[0].lower() in ("inband", "oob", "storage"):
            words = words[1:]                                   # "inband access" -> "access"
        role = " ".join(_WORD.get(w, w) for w in words) or "switch"
        return "%s %s" % (net, role)
    return model


def rack_blocks(layout: Dict[str, Any], node_term: str = "node", nodes_per_rack: int = 0) -> Dict[str, Any]:
    """The five rack blocks with rack counts per rack type and what those racks hold."""
    if not layout or "racks" not in layout:
        return {}
    lines: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
    comp = int(layout.get("compute_racks") or 0)
    if comp:
        lines[("Compute", "Compute rack")] = {
            "racks": comp,
            "holds": OrderedDict([(("%ss" % node_term).capitalize(), comp * int(nodes_per_rack or 0))])
            if nodes_per_rack else OrderedDict()}
    overflow = {w["row"] for w in layout.get("rows") or [] if "management overflow" in str(w.get("label") or "")}
    for r in layout["racks"]:
        block, rtype = KIND.get(r["kind"], ("Service aggregation", r["kind"]))
        if r["kind"] == "fe-spine" and r.get("row") in overflow:
            block, rtype = KIND["mgmt"]
        ln = lines.setdefault((block, rtype), {"racks": 0, "holds": OrderedDict()})
        ln["racks"] += 1
        for x in r["devices"]:
            key = "%s — %s" % (device_role(x["name"], x["model"]), x["model"]) \
                if x["model"] not in ("storage node", "head / login / control node", "compute") \
                and not x["model"].startswith("MMC-16 shuffler box") else device_role(x["name"], x["model"])
            ln["holds"][key] = ln["holds"].get(key, 0) + 1
    out: List[Dict[str, Any]] = []
    for i, b in enumerate(BLOCKS):
        bl = [{"type": t, "racks": v["racks"], "holds": [{"item": k, "qty": q} for k, q in v["holds"].items()]}
              for (blk, t), v in lines.items() if blk == b]
        out.append({"block": b, "n": i + 1, "racks": sum(x["racks"] for x in bl), "lines": bl})
    return {"blocks": out, "total": sum(b["racks"] for b in out)}
