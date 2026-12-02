"""Data-hall layout, rack elevations and cable lengths.

Model (all distances in metres, every value overridable under `layout:` in the design input)
  * Compute racks are laid out SU by SU: one SU per row, split into rows of at most `max_racks_per_row`.
  * Each SU gets a network group at the end (or middle) of its middle row: shuffle patch racks first
    (none when the shuffle is built into trunk cables), then leaf racks holding the SU's back-end leaves and,
    with front-end leaf_scope "su", its front-end leaves.
  * Back-end spines / super-spines and shared switches (front-end, storage, OOB aggregation) sit in core
    rows after the last compute row.
  * Cable route = |dx| + |dy| over the overhead tray + `vertical_m` (rise + drop) + `slack_m`,
    rounded up to the next standard length in `bins_m`.
"""
from __future__ import annotations

import math
from collections import Counter, OrderedDict
from typing import Any, Dict, List, Optional, Tuple

DEFAULTS = {"rack_width_m": 0.6, "rack_depth_m": 1.2, "aisle_m": 1.2, "max_racks_per_row": 24,
            "network_position": "end", "vertical_m": 3.0, "slack_m": 2.0, "rack_ru": 42, "usable_ru": 40,
            "cassettes_per_ru": 4,
            # compute_rack_width_m: compute rack width (None = rack_width_m; Helios double-wide ORv3 = 1.2)
            # core_racks_per_row: "auto" = as many network racks as fit in the longest compute row, or a number
            "compute_rack_width_m": None, "core_racks_per_row": "auto",
            "bins_m": [1, 2, 3, 5, 7, 10, 15, 20, 25, 30, 40, 50, 60, 70, 80, 100, 120, 150, 200]}


def bin_length(m: float, bins: List[float]) -> float:
    for b in bins:
        if m <= b + 1e-9:
            return b
    return float(math.ceil(m / 10.0) * 10)


class Layout:
    def __init__(self, d: Dict[str, Any], cat=None):
        from .catalog import Catalog
        from .portmap import BackendPortMap
        self.cat = cat or Catalog()
        cfg = d["config"]
        self.o = dict(DEFAULTS)
        self.o.update({k: v for k, v in (cfg.get("layout") or {}).items() if v is not None})
        cl, nets = d["cluster"], d["networks"]
        self.npr, self.racks, self.nodes = cl["nodes_per_rack"], cl["racks"], cl["nodes"]
        nr = cfg["network_racks"]
        self.max_sw = int(nr["max_switches_per_rack"])
        self.leaf_max = int(nr.get("leaf_rack_switches") or self.max_sw)
        self.core_max = int(nr.get("core_rack_switches") or self.max_sw)
        fe = nets.get("frontend") or {}
        self.fe_per_su = fe.get("per_su_leaves") if fe.get("enabled") else None
        self.fe_leaf_model = fe.get("leaf_model")
        self.pos: Dict[str, Tuple[float, float]] = {}
        self.rack_list: List[Dict[str, Any]] = []
        self.rows: List[Dict[str, Any]] = []
        be = nets["backend"]
        self.pm = BackendPortMap(d) if be.get("enabled") else None
        self.trunk = bool(self.pm and self.pm.sh and self.pm.sh.get("form") == "trunk")
        self._place_compute_and_groups(be)
        self._place_core(nets, be)

    # ---------------------------------------------------------------- geometry
    @property
    def pitch(self) -> float:
        return self.o["rack_depth_m"] + self.o["aisle_m"]

    @property
    def cw(self) -> float:
        """Compute rack width (double-wide racks such as Helios are wider than network racks)."""
        return float(self.o.get("compute_rack_width_m") or self.o["rack_width_m"])

    def _add_rack(self, name: str, kind: str, row: int, slot: int, su: Optional[int] = None,
                  x0: Optional[float] = None, w: Optional[float] = None) -> Dict[str, Any]:
        w = float(w if w is not None else self.o["rack_width_m"])
        x0 = float(x0 if x0 is not None else slot * w)
        r = {"rack": name, "kind": kind, "row": row + 1, "slot": slot + 1, "su": su, "devices": [],
             "ru_used": 0, "x_m": round(x0, 3), "w_m": w}
        self.rack_list.append(r)
        self.pos[name] = (x0 + w / 2.0, row * self.pitch)
        return r

    def _fill(self, racks: List[Dict[str, Any]], devices: List[Tuple[str, str, int]], per_rack: int):
        """devices: (name, model, ru). Fill racks bottom-up, at most per_rack switches / usable RU each."""
        i = 0
        for name, model, ru in devices:
            while i < len(racks) and (len(racks[i]["devices"]) >= per_rack or
                                      racks[i]["ru_used"] + ru > self.o["usable_ru"]):
                i += 1
            if i >= len(racks):
                raise ValueError("not enough network racks")
            rk = racks[i]
            rk["devices"].append({"name": name, "model": model, "ru": ru, "u": rk["ru_used"] + 1})
            rk["ru_used"] += ru
            self.pos[name] = self.pos[rk["rack"]]

    # ---------------------------------------------------------------- SU groups
    def _su_groups(self, be) -> List[Dict[str, Any]]:
        pm = self.pm
        if not pm or pm.packed or not pm.rail_opt or pm.pl["tiers"] < 2:
            return [{"su": 1, "racks": list(range(self.racks)), "leaves": self._all_leaves(), "shuffles": []}]
        out = []
        for s in range(pm.pl["num_su"]):
            n0, n1 = s * pm.su_nodes, min((s + 1) * pm.su_nodes, self.nodes) - 1
            racks = list(range(n0 // self.npr, n1 // self.npr + 1))
            if out and racks and racks[0] in out[-1]["racks"]:
                racks = racks[1:]                                   # node-aligned SUs can share a rack
            leaves = [pm.leaf_name(p, li) for p in range(pm.P)
                      for li in range(s * pm.leaves_per_su, (s + 1) * pm.leaves_per_su)]
            shuffles = []
            if pm.sh:
                k = pm.sh["nic_conns"]
                n_s = min(pm.su_nodes, self.nodes - s * pm.su_nodes)
                for r in range(pm.rails):
                    for g in range(pm.G):
                        for i in range(int(math.ceil(n_s / float(k)))):
                            shuffles.append("SH-SU%d-R%d-G%d-%03d" % (s + 1, r + 1, g + 1, i + 1))
            fe = []
            if self.fe_per_su and s < len(self.fe_per_su):
                fe = ["FE-SU%d-L%02d" % (s + 1, i + 1) for i in range(self.fe_per_su[s])]
            out.append({"su": s + 1, "racks": racks, "leaves": leaves, "fe_leaves": fe,
                        "shuffles": [] if self.trunk else shuffles})
        return out

    def _all_leaves(self) -> List[str]:
        pm = self.pm
        if not pm:
            return []
        return [pm.leaf_name(p, li) for p in range(pm.P) for li in range(pm.pl["leaves"])]

    def _place_compute_and_groups(self, be):
        o = self.o
        leaf_model = be["plane"]["leaf_model"] if be.get("enabled") else None
        leaf_ru = self.cat.switch(leaf_model).ru if leaf_model else 0
        row = 0
        cw, nw = self.cw, float(o["rack_width_m"])
        self.max_row_len = 0.0
        self.su_groups = self._su_groups(be)
        for gi, g in enumerate(self.su_groups):
            racks = g["racks"]
            n_rows = max(1, int(math.ceil(len(racks) / float(o["max_racks_per_row"]))))
            per_row = int(math.ceil(len(racks) / float(n_rows))) if racks else 0
            mid = n_rows // 2
            cas_per_rack = int(o["cassettes_per_ru"]) * int(o["usable_ru"])
            n_patch = int(math.ceil(len(g["shuffles"]) / float(cas_per_rack))) if g["shuffles"] else 0
            fe_l = g.get("fe_leaves") or []
            fe_ru = self.cat.switch(self.fe_leaf_model).ru if fe_l else 0
            n_sw = len(g["leaves"]) + len(fe_l)
            ru_all = len(g["leaves"]) * leaf_ru + len(fe_l) * fe_ru
            n_leaf = max(int(math.ceil(n_sw / float(self.leaf_max))),
                         int(math.ceil(ru_all / float(o["usable_ru"])))) if n_sw else 0
            n_net = n_patch + n_leaf
            for ri in range(n_rows):
                chunk = racks[ri * per_row:(ri + 1) * per_row]
                net_here = n_net if ri == mid else 0
                half = len(chunk) // 2 if o["network_position"] == "middle" else len(chunk)
                slots = [k if k < half else k + net_here for k in range(len(chunk))]

                def x_of(k):                       # left edge of compute rack k in this row (metres)
                    return k * cw if k < half else half * cw + net_here * nw + (k - half) * cw
                row_len = len(chunk) * cw + net_here * nw
                self.max_row_len = max(self.max_row_len, row_len)
                for k, rk in enumerate(chunk):
                    rec = self._add_rack("R%03d" % (rk + 1), "compute", row, slots[k], g["su"], x_of(k), cw)
                    rec["devices"].append({"name": "%d compute nodes" % self.npr, "model": "compute", "ru": 0,
                                           "u": 1})
                if net_here:
                    base = half
                    patch = [self._add_rack("NET-SU%d-PP%d" % (g["su"], i + 1), "patch", row, base + i, g["su"],
                                            half * cw + i * nw, nw) for i in range(n_patch)]
                    leafr = [self._add_rack("NET-SU%d-LF%d" % (g["su"], i + 1), "leaf", row, base + n_patch + i,
                                            g["su"], half * cw + (n_patch + i) * nw, nw) for i in range(n_leaf)]
                    for i, sh in enumerate(g["shuffles"]):
                        rk = patch[i // cas_per_rack]
                        u = (i % cas_per_rack) // int(o["cassettes_per_ru"]) + 1
                        if not rk["devices"] or rk["devices"][-1]["u"] != u:
                            rk["devices"].append({"name": "Shuffle panel U%d" % u, "model": "shuffle panel",
                                                  "ru": 1, "u": u})
                            rk["ru_used"] = u
                        self.pos[sh] = self.pos[rk["rack"]]
                    # spread back-end and front-end leaves evenly over the SU's leaf racks
                    be_l = [(lf, leaf_model, leaf_ru) for lf in g["leaves"]]
                    fe_d = [(lf, self.fe_leaf_model, fe_ru) for lf in fe_l]
                    for i, rk in enumerate(leafr):
                        b0, b1 = i * len(be_l) // n_leaf, (i + 1) * len(be_l) // n_leaf
                        f0, f1 = i * len(fe_d) // n_leaf, (i + 1) * len(fe_d) // n_leaf
                        self._fill([rk], be_l[b0:b1] + fe_d[f0:f1], 10 ** 6)
                self.rows.append({"row": row + 1, "kind": "compute", "su": g["su"], "compute_racks": len(chunk),
                                  "network_racks": net_here, "length_m": round(row_len, 2)})
                row += 1
        self.compute_rows = row

    # ---------------------------------------------------------------- core rows
    def _core_devices(self, nets, be) -> List[Tuple[str, str, int]]:
        devs = []
        pm = self.pm
        if pm and pm.pl["tiers"] >= 2:
            pl = pm.pl
            sp_ru = self.cat.switch(pl["spine_model"]).ru
            for p in range(pm.P):
                if pl["tiers"] == 2:
                    devs += [("P%d-S%02d" % (p + 1, s + 1), pl["spine_model"], sp_ru) for s in range(pl["spines"])]
                else:
                    u = pl["up_per_leaf"]
                    devs += [("P%d-POD%d-S%02d" % (p + 1, pod + 1, k + 1), pl["spine_model"], sp_ru)
                             for pod in range(pl["pods"]) for k in range(u)]
                    ss_ru = self.cat.switch(pl["superspine_model"]).ru
                    devs += [("P%d-SS%d-%02d" % (p + 1, k + 1, i + 1), pl["superspine_model"], ss_ru)
                             for k in range(u) for i in range(pl["superspine_per_group"])]
        for net in ("frontend", "storage", "inband", "oob"):
            n = nets.get(net, {})
            for s in n.get("switches", []):
                if s["role"] in ("oob-leaf", "oob-access"):
                    continue                     # OOB access lives in the compute / network racks themselves
                if net == "frontend" and s["role"] == "leaf" and self.fe_per_su:
                    continue                     # racked with the SU leaves
                ru = self.cat.switch(s["model"]).ru
                devs += [("%s-%s-%02d" % (net.upper()[:3], s["role"], i + 1), s["model"], ru) for i in range(s["qty"])]
        return devs

    def _place_core(self, nets, be):
        devs = self._core_devices(nets, be)
        if not devs:
            self.core_rows = 0
            return
        n_racks = 0
        used = 0
        cnt = 0
        for _, _, ru in devs:                                   # count racks the fill will need
            if cnt == 0 or cnt >= self.core_max or used + ru > self.o["usable_ru"]:
                n_racks += 1
                cnt, used = 0, 0
            cnt += 1
            used += ru
        nw = float(self.o["rack_width_m"])
        cpr = self.o.get("core_racks_per_row", "auto")
        if str(cpr).lower() == "auto" or not cpr:
            # keep core rows no longer than the compute rows (Helios: 7 x 1.2 m + 2 network racks -> 16 racks)
            per_row = max(4, int((self.max_row_len + 1e-6) // nw)) if self.max_row_len else \
                int(self.o["max_racks_per_row"])
        else:
            per_row = int(cpr)
        self.core_per_row = per_row
        racks = []
        row = self.compute_rows
        for i in range(n_racks):
            r, s = row + i // per_row, i % per_row
            racks.append(self._add_rack("CORE-%02d" % (i + 1), "core", r, s))
        self.core_rows = int(math.ceil(n_racks / float(per_row)))
        for r in range(self.core_rows):
            k = min(per_row, n_racks - r * per_row)
            self.rows.append({"row": row + r + 1, "kind": "core", "su": None, "compute_racks": 0,
                              "network_racks": k, "length_m": round(k * nw, 2)})
        self._fill(racks, devs, self.core_max)

    # ---------------------------------------------------------------- lengths
    def length(self, a: str, b: str) -> float:
        (xa, ya), (xb, yb) = self.pos[a], self.pos[b]
        return round(abs(xa - xb) + abs(ya - yb) + self.o["vertical_m"] + self.o["slack_m"], 1)

    def binned(self, m: float) -> float:
        return bin_length(m, self.o["bins_m"])

    def nic_lengths(self, row: List[Any]) -> Tuple[float, Optional[float]]:
        """(NIC -> shuffle or leaf, shuffle -> leaf) for a NIC port-map row."""
        rack, leaf, shuffle = row[3], row[11], row[18]
        if shuffle and self.trunk:
            return self.length(rack, leaf), None
        if shuffle:
            return self.length(rack, shuffle), self.length(shuffle, leaf)
        return self.length(rack, leaf), None

    def histograms(self) -> Dict[str, Counter]:
        """Cable counts per standard length, per back-end cable kind."""
        h = {"nic": Counter(), "sw": Counter(), "trunk": Counter(), "leaf-spine": Counter(),
             "spine-superspine": Counter()}
        if not self.pm:
            return h
        seen_nic, seen_sw = set(), set()
        trunk_len: Dict[str, float] = {}
        for row in self.pm.nic_rows():
            l1, l2 = self.nic_lengths(row)
            if row[18] and self.trunk:                         # one trunk per shuffle: its longest leg
                trunk_len[row[18]] = max(trunk_len.get(row[18], 0.0), l1)
            elif row[18]:
                key = (row[4], row[6], row[7])                 # one jumper per NIC port
                if key not in seen_nic:
                    seen_nic.add(key)
                    h["nic"][self.binned(l1)] += 1
                key2 = (row[18], row[20])                      # one jumper per shuffle output
                if key2 not in seen_sw:
                    seen_sw.add(key2)
                    h["sw"][self.binned(l2)] += 1
            else:
                h["nic"][self.binned(l1)] += 1
        for m in trunk_len.values():
            h["trunk"][self.binned(m)] += 1
        for row in self.pm.fabric_rows():
            h[row[2]][self.binned(self.length(row[3], row[5]))] += 1
        return h

    # ---------------------------------------------------------------- summary
    def summary(self) -> Dict[str, Any]:
        kinds = Counter(r["kind"] for r in self.rack_list)
        return {"options": {k: v for k, v in self.o.items()}, "rows": self.rows,
                "compute_racks": kinds["compute"], "patch_racks": kinds["patch"], "leaf_racks": kinds["leaf"],
                "core_racks": kinds["core"], "network_racks": kinds["patch"] + kinds["leaf"] + kinds["core"],
                "core_racks_per_row": getattr(self, "core_per_row", None),
                "compute_rack_width_m": self.cw,
                "hall_m": (round(max(r["x_m"] + r["w_m"] for r in self.rack_list), 1),
                           round(max(y for _, y in self.pos.values()) + self.o["rack_depth_m"], 1)),
                "racks": [{k: v for k, v in r.items()} for r in self.rack_list if r["kind"] != "compute"],
                "compute_rack_positions": [{"rack": r["rack"], "row": r["row"], "slot": r["slot"], "su": r["su"],
                                            "x_m": r["x_m"], "w_m": r["w_m"]}
                                           for r in self.rack_list if r["kind"] == "compute"]}


NIC_LEN_COLS = ["len_nic_m", "len_nic_std_m", "len_leaf_m", "len_leaf_std_m"]
FAB_LEN_COLS = ["length_m", "length_std_m"]


def nic_rows_with_lengths(lay: "Layout", su=None):
    for row in lay.pm.nic_rows(su=su):
        l1, l2 = lay.nic_lengths(row)
        yield row + [l1, lay.binned(l1), "" if l2 is None else l2, "" if l2 is None else lay.binned(l2)]


def fabric_rows_with_lengths(lay: "Layout", su=None):
    for row in lay.pm.fabric_rows(su=su):
        m = lay.length(row[3], row[5])
        yield row + [m, lay.binned(m)]
