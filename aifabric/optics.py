"""Turn link groups into transceiver / harness / fiber line items.

Part names are vendor-neutral part classes (e.g. "OSFP 800G 2xDR4 SMF (finned-top)")
so they can be matched against any optics vendor's price list.

Connector rules per link end (pluggable module, or CPO faceplate):
  lanes on the module = legs x lanes-per-leg
  1 lane            -> LC duplex
  2..4 lanes        -> MPO-12            (one leg, or breakout harness to N x LC / MPO-12)
  8 lanes, 2 legs   -> twin MPO-12       (2xDR4 — each leg has its own connector)
  8 lanes, 1 leg    -> 2xDR4 twin (optics_style "2xdr4") or DR8 on MPO-16 (style "dr8",
                       and always when the far end is a CPO MMC-16 port)
  8 lanes, 4+ legs  -> MPO-16 + breakout harness (multiplane 4 x 200G / 8 x 100G legs)
  CPO               -> fixed faceplate connector from the switch catalog (MMC-16);
                       a breakout harness when a port carries several legs
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Tuple

MEDIA_FIBER = {"dr": "SMF", "sr": "OM4", "fr": "SMF", "lr": "SMF"}

_PARTS = None


def _parts() -> Dict[str, Dict[str, str]]:
    """Generic optic class -> {sku, desc} from data/optics_parts.yaml (the user's transceiver part numbers)."""
    global _PARTS
    if _PARTS is None:
        import yaml
        p = os.path.join(os.path.dirname(__file__), "data", "optics_parts.yaml")
        try:
            with open(p) as fh:
                _PARTS = (yaml.safe_load(fh) or {}).get("parts") or {}
        except OSError:
            _PARTS = {}
    return _PARTS


def part_no(generic: str) -> str:
    """The BOM part for a generic optic class: its part number when listed, else the class itself."""
    e = _parts().get(generic) if generic else None
    return e["sku"] if e else generic


def _with_part_numbers(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    for it in items:
        e = _parts().get(it.get("part")) if it.get("section") == "Optics" else None
        if e:
            it["description"] = "%s [%s]" % (e.get("desc") or "", it["part"])
            it["part"] = e["sku"]
    return items


def fmt_speed(g: int) -> str:
    if g >= 1000:
        return "%gT" % (g / 1000.0)
    return "%dG" % g


def _code(media: str, lanes: int) -> str:
    base = media.upper()
    if lanes == 1:
        return {"DR": "DR1", "FR": "FR1", "LR": "LR1", "SR": "SR1"}.get(base, base)
    return "%s%d" % (base, lanes)


def _pol(fiber: str) -> str:
    return "APC" if fiber == "SMF" else "UPC"


def end_plan(end: Dict[str, Any], leg_speed: int, media: str, style: str, far_cpo: bool) -> Dict[str, Any]:
    """Describe what one end of a link needs: module part, connector per leg, harness, lanes."""
    legs = max(int(end["split"]), 1)
    lpl = max(leg_speed // max(int(end["lane_gbps"]), 1), 1)        # lanes per leg
    total = legs * lpl
    fiber = MEDIA_FIBER.get(media, "SMF")
    plan = {"part": None, "desc": None, "lanes_per_leg": lpl, "leg_conn": None, "harness": None,
            "fibers_per_link": 1}
    if end["cage"] == "RJ45":
        return plan
    if end["cage"] == "CPO":
        conn = end.get("connector") or "MMC-16"
        plan["leg_conn"] = conn
        if legs > 1:
            leg_c = "LC duplex" if lpl == 1 else "MPO-12"
            plan["harness"] = "%s to %dx %s %s breakout harness" % (conn, legs, leg_c, fiber)
            plan["leg_conn"] = leg_c
        return plan

    hs = ""
    if end["cage"].startswith("OSFP"):
        hs = " (flat-top)" if end["heatsink"] == "flat" else " (finned-top)"
    port = fmt_speed(int(end["port_speed"]))

    if total == 1:
        name, conn = _code(media, 1), "LC duplex"
    elif total <= 4:
        if legs == 1:
            name, conn = _code(media, lpl), "MPO-12"
        else:
            name = "%dx%s" % (legs, _code(media, lpl))
            leg_c = "LC duplex" if lpl == 1 else "MPO-12"
            plan["harness"] = "MPO-12 to %dx %s %s breakout harness" % (legs, leg_c, fiber)
            conn = leg_c
    elif total == 8 and legs == 2:
        name, conn = "2x%s" % _code(media, 4), "MPO-12"              # twin-port, connector per leg
    elif total == 8 and legs == 1:
        if style == "2xdr4" and not far_cpo and end["cage"].startswith("OSFP"):
            name, conn = "2x%s" % _code(media, 4), "MPO-12"
            plan["fibers_per_link"] = 2                              # one link over two MPO-12 legs
        else:
            name, conn = _code(media, 8), "MPO-16"
    else:                                                           # 8 lanes, 4/8 legs (multiplane)
        name = "%dx%s" % (legs, _code(media, lpl))
        leg_c = "LC duplex" if lpl == 1 else "MPO-12"
        plan["harness"] = "MPO-16 to %dx %s %s breakout harness" % (legs, leg_c, fiber)
        conn = leg_c
    plan["part"] = "%s %s %s %s%s" % (end["cage"], port, name, fiber, hs)
    plan["desc"] = "%s %s transceiver (%s, %s legs), %s" % (
        end["cage"], port, name, fmt_speed(leg_speed), fiber)
    plan["leg_conn"] = conn
    return plan


def jumper_name(ca: str, cb: str, fiber: str) -> str:
    if ca == cb:
        if ca == "LC duplex":
            return "LC-LC duplex %s jumper" % fiber
        return "%s %s %s jumper (Type-B)" % (ca, _pol(fiber), fiber)
    return "%s to %s %s jumper" % (ca, cb, fiber)


def shuffle_end_part(end: Dict[str, Any], media: str) -> str:
    """Optic for a shuffle-cabled end: one DR4 (MPO-12) per 4 lanes, e.g. 'OSFP 1.6T 2xDR4 SMF (flat-top)'."""
    if end["cage"] in ("CPO", "RJ45"):
        return ""
    lanes = int(end["port_speed"]) // max(int(end["lane_gbps"]), 1)
    n = max(lanes // 4, 1)
    fiber = MEDIA_FIBER.get(media, "SMF")
    hs = ""
    if end["cage"].startswith("OSFP"):
        hs = " (flat-top)" if end["heatsink"] == "flat" else " (finned-top)"
    name = ("%dx" % n if n > 1 else "") + _code(media, 4)
    return "%s %s %s %s%s" % (end["cage"], fmt_speed(int(end["port_speed"])), name, fiber, hs)


def items_for_shuffle(lg: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    sh, a, b, media = lg["shuffle"], lg["a"], lg["b"], lg["media"]
    net, where = lg["network"], "%s %s (shuffle)" % (lg["network"], lg["tier"])
    fiber = MEDIA_FIBER.get(media, "SMF")
    items = []
    pa, pb = shuffle_end_part(a, media), shuffle_end_part(b, media)
    if pa:
        items.append({"section": "Optics", "network": net, "part": pa, "qty": lg["a_total"],
                      "description": "%s transceiver, one MPO-12 (DR4) per NIC port; legs split in the shuffle" % (
                          fmt_speed(int(a["port_speed"]))), "notes": where + " — NIC side"})
    if pb:
        items.append({"section": "Optics", "network": net, "part": pb, "qty": lg["b_total"],
                      "description": "%s transceiver, one MPO-12 (DR4) per 4 lanes; legs merged in the shuffle" % (
                          fmt_speed(int(b["port_speed"]))), "notes": where + " — leaf side"})
    if sh.get("form") in ("box", "ydirect"):
        if pa:
            items[0]["description"] = "%s transceiver, dual MPO-8 (one per NIC port)" % fmt_speed(int(a["port_speed"]))
        if sh["form"] == "ydirect":
            items.append({"section": "Cables", "network": net, "part": "MMC-16 to 2x MPO-8 %s Y cable" % fiber,
                          "description": "Same NIC port (rail) on 2 trays (MPO-8 each) straight to one CPO leaf "
                                         "MMC-16 port, length per floor plan", "qty": sh["count"],
                          "notes": where + " — tray to leaf", "len_kind": "trunk"})
        else:
            items += [
                {"section": "Cables", "network": net,
                 "part": "MMC-16 shuffler box, %d x %s cassettes (%dx MMC-16 tray side to %dx MMC-16 leaf side "
                         "per cassette, %s)" % (sh["per_box"], sh["size"], sh["nic_conns"], sh["sw_conns"], fiber),
                 "description": "Holds %d %s shuffle cassettes (%d used in all, boxes filled per SU); each cassette: "
                                "one rail of %d trays (%d Y cables) in, one MMC-16 per plane of that rail out" % (
                                    sh["per_box"], sh["size"], sh["count"], sh["group_nodes"], sh["nic_conns"]),
                 "qty": sh["boxes"], "notes": where},
                {"section": "Cables", "network": net, "part": "MMC-16 to 2x MPO-8 %s Y cable" % fiber,
                 "description": "Same NIC port (rail) on 2 trays (MPO-8 each) to one shuffler box input, "
                                "length per floor plan", "qty": sh["nic_jumpers"], "notes": where + " — tray side",
                 "len_kind": "nic"},
                {"section": "Cables", "network": net, "part": "MMC-16 to MMC-16 %s straight cable" % fiber,
                 "description": "Shuffler box output to CPO leaf MMC-16 port, one per box output, length per "
                                "floor plan", "qty": sh["sw_jumpers"], "notes": where + " — leaf side",
                 "len_kind": "sw"}]
        warns = []
        if b["cage"] == "CPO":
            warns.append("NOTE: %s: co-packaged optics side needs external laser source (ELS) modules — "
                         "confirm the ELS count per switch with Supermicro." % where)
        return items, warns
    if sh.get("form") == "trunk":
        items.append({"section": "Cables", "network": net,
                      "part": "Shuffler trunk cable %s (%dx MPO-12 NIC side to %dx %s leaf side, %s)" % (
                          sh["size"], sh["nic_conns"], sh["sw_conns"], sh["sw_conn"], fiber),
                      "description": "Pre-terminated trunk with the plane shuffle built in (switch x NIC connectors), "
                                     "NIC cages straight to the leaves, length per floor plan",
                      "qty": sh["count"], "notes": where, "len_kind": "trunk"})
        warns = []
        if a["lane_gbps"] != b["lane_gbps"]:
            warns.append("%s: lane mismatch %dG vs %dG" % (where, a["lane_gbps"], b["lane_gbps"]))
        if b["cage"] == "CPO":
            warns.append("NOTE: %s: co-packaged optics side needs external laser source (ELS) modules — "
                         "confirm the ELS count per switch with Supermicro." % where)
        return items, warns
    items.append({"section": "Cables", "network": net,
                  "part": "Fiber shuffle cassette %s (%dx MPO-12 NIC side to %dx %s leaf side, %s)" % (
                      sh["size"], sh["nic_conns"], sh["sw_conns"], sh["sw_conn"], fiber),
                  "description": "Transposes NIC-port legs onto per-plane leaf connectors (switch x NIC connectors)",
                  "qty": sh["count"], "notes": where})
    items.append({"section": "Cables", "network": net, "part": jumper_name("MPO-12", "MPO-12", fiber),
                  "description": "NIC port to shuffle, one per NIC port, length per floor plan",
                  "qty": sh["nic_jumpers"], "notes": where + " — NIC side", "len_kind": "nic"})
    items.append({"section": "Cables", "network": net, "part": jumper_name(sh["sw_conn"], sh["sw_conn"], fiber),
                  "description": "Shuffle to leaf connector, one per shuffle output, length per floor plan",
                  "qty": sh["sw_jumpers"], "notes": where + " — leaf side", "len_kind": "sw"})
    warns = []
    if a["lane_gbps"] != b["lane_gbps"]:
        warns.append("%s: lane mismatch %dG vs %dG" % (where, a["lane_gbps"], b["lane_gbps"]))
    if b["cage"] == "CPO":
        warns.append("NOTE: %s: co-packaged optics side needs external laser source (ELS) modules — "
                     "confirm the ELS count per switch with Supermicro." % where)
    return items, warns


def items_for_link_group(lg: Dict[str, Any], style: str = "2xdr4") -> Tuple[List[Dict[str, Any]], List[str]]:
    """Return (line items, warnings) for every plane of the link group; listed optics carry their part number."""
    items, warns = _items_for_link_group(lg, style)
    return _with_part_numbers(items), warns


def _items_for_link_group(lg: Dict[str, Any], style: str = "2xdr4") -> Tuple[List[Dict[str, Any]], List[str]]:
    if lg.get("shuffle"):
        return items_for_shuffle(lg)
    if lg.get("fabric_shuffle"):
        fs, net = lg["fabric_shuffle"], lg["network"]
        fiber = MEDIA_FIBER.get(lg["media"], "SMF")
        where = "%s %s (shuffle)" % (net, lg["tier"])
        return ([{"section": "Cables", "network": net,
                  "part": "MMC-16 shuffler cable %s (%dx MMC-16 leaf side to %dx MMC-16 spine side, %s)" % (
                      fs["size"], fs["k"], fs["k"], fiber),
                  "description": "Same uplink port of %d leaves to the same port of %d spines; each 1.6T port runs "
                                 "as %d x %s, length per floor plan" % (fs["k"], fs["k"], fs["k"],
                                                                       fmt_speed(fs["leg_speed"])),
                  "qty": fs["count"], "notes": where, "len_kind": "leaf-spine"}],
                ["NOTE: %s: co-packaged optics side needs external laser source (ELS) modules — confirm the ELS "
                 "count per switch with Supermicro." % where])
    m = lg["multiplier"]
    a, b, media, n, speed = lg["a"], lg["b"], lg["media"], lg["links"], lg["speed"]
    qa = lg.get("a_total", lg["a_ports"] * m)
    qb = lg.get("b_total", lg["b_ports"] * m)
    items: List[Dict[str, Any]] = []
    warns: List[str] = []
    net = lg["network"]
    where = "%s %s" % (net, lg["tier"])

    if a["cage"] == "RJ45" or b["cage"] == "RJ45":
        items.append({"section": "Cables", "network": net, "part": "Cat6A RJ45 patch cord",
                      "description": "1GbE copper patch, length per floor plan", "qty": n * m, "notes": where})
        return items, warns

    if media in ("aoc", "dac"):
        kind = media.upper()
        if a["split"] > 1 or b["split"] > 1:
            hi, lo = (a, b) if a["split"] >= b["split"] else (b, a)
            part = "%s %s to %dx %s %s %s breakout" % (hi["cage"], fmt_speed(hi["port_speed"]), hi["split"],
                                                       lo["cage"], fmt_speed(speed), kind)
            qty = qa if hi is a else qb
        else:
            part, qty = "%s-%s %s %s" % (a["cage"], b["cage"], fmt_speed(speed), kind), n * m
        items.append({"section": "Cables", "network": net, "part": part,
                      "description": "%s cable assembly" % kind, "qty": qty, "notes": where})
        if a["lane_gbps"] != b["lane_gbps"]:
            warns.append("%s: %s lane rate %dG vs %s %dG — %s must be a gearbox/retimed assembly; verify." % (
                where, a["model"], a["lane_gbps"], b["model"], b["lane_gbps"], kind))
        if "CPO" in (a["cage"], b["cage"]):
            warns.append("%s: a co-packaged-optics port cannot take %s; use fiber (media dr/sr)." % (where, kind))
        return items, warns

    fiber = MEDIA_FIBER.get(media, "SMF")
    pa = end_plan(a, speed, media, style, b["cage"] == "CPO")
    pb = end_plan(b, speed, media, style, a["cage"] == "CPO")
    for p, end, q in ((pa, a, qa), (pb, b, qb)):
        if p["part"]:
            items.append({"section": "Optics", "network": net, "part": p["part"], "description": p["desc"],
                          "qty": q, "notes": "%s — %s side" % (where, end["label"])})
        if p["harness"]:
            items.append({"section": "Cables", "network": net, "part": p["harness"],
                          "description": "Fan-out from one %s port to its %d legs" % (
                              fmt_speed(end["port_speed"]), end["split"]),
                          "qty": q, "notes": "%s — %s side" % (where, end["label"])})
    if "CPO" in (a["cage"], b["cage"]):
        warns.append("NOTE: %s: co-packaged optics side needs external laser source (ELS) modules — "
                     "confirm the ELS count per switch with Supermicro." % where)
    if pa["lanes_per_leg"] != pb["lanes_per_leg"]:
        warns.append("%s: optical lane mismatch — %s runs %dG lanes (%d lanes per %s leg), %s runs %dG lanes "
                     "(%d lanes per leg). These optics do not interoperate; pick a switch/NIC with the same "
                     "lane rate." % (where, a["model"], a["lane_gbps"], pa["lanes_per_leg"], fmt_speed(speed),
                                     b["model"], b["lane_gbps"], pb["lanes_per_leg"]))
    fpl = max(pa["fibers_per_link"], pb["fibers_per_link"])
    ca, cb = pa["leg_conn"], pb["leg_conn"]
    if fpl == 2:                       # twin 2xDR4 on a single 800G/1.6T link: two MPO-12 legs
        ca = cb = "MPO-12"
    items.append({"section": "Cables", "network": net, "part": jumper_name(ca, cb, fiber),
                  "description": "Fiber jumper/trunk, %d per %s link, length per floor plan" % (fpl, fmt_speed(speed)),
                  "qty": n * m * fpl, "notes": where, "len_kind": "link"})
    return items, warns
