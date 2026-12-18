"""Data-hall layout, rack elevations and cable lengths.

Model (all distances in metres, every value overridable under `layout:` in the design input)
  * Compute racks are laid out SU by SU: one SU per row, split into rows of at most `max_compute_racks_per_row`
    compute racks; the network racks a row needs are added to it on top of that.
  * Each SU's network racks (shuffle patch racks first — none when the shuffle is built into trunk cables — then
    leaf racks holding the SU's back-end leaves and, with front-end leaf_scope "su", its front-end leaves) are
    spread evenly over every row of the SU, at the end (or middle) of each row; when the SU has shuffler boxes
    or cassettes, every one of its rows gets a shuffler rack and the SU's boxes are shared evenly between them.
  * After the last compute row, each kind of shared rack gets its own row(s), so the networks stay apart:
    back-end spine racks (spines, super-spines), front-end spine racks (front-end spines / super-spines), then
    the service pod row: storage node racks and control (head / login) node racks, with the service pod leaf
    racks (front-end border, control and storage leaves) and a dedicated storage fabric's racks in the middle.
  * Management switches (in-band access / aggregation / core, OOB aggregation / core) get no racks of their
    own: they go into free RU of the other racks (access switches spread over the compute rows' leaf racks,
    aggregation and core into the service pod leaf racks first). Only if nothing is free are
    front-end spine racks added for them.
  * AMD clusters call a back-end group of racks a "Rail pod" (NVIDIA: "SU").
  * Data halls (`halls`, default 1): the logical design is unchanged; whole SUs / rail pods are spread as evenly
    as possible over the halls, each kind of spine rack is shared out evenly across the halls (its rows after
    that hall's compute rows), and so are the service pod's racks (service leaf, storage, control and OOB).
    Rows are numbered per hall. A cable between two halls gets the longest standard length in `bins_m`.
  * Cable route = |dx| + |dy| over the overhead tray + `vertical_m` (rise + drop) + `slack_m`,
    rounded up to the next standard length in `bins_m`.
"""
from __future__ import annotations

import math
from collections import Counter, OrderedDict
from typing import Any, Dict, List, Optional, Tuple

DEFAULTS = {"halls": 1, "rack_width_m": 0.6, "rack_depth_m": 1.2, "aisle_m": 1.2, "max_compute_racks_per_row": 24,
            "network_position": "end", "vertical_m": 3.0, "slack_m": 2.0, "rack_ru": 42, "usable_ru": 40,
            "cassettes_per_ru": 4,
            # MMC-16 shuffler boxes (CPO per-rail cabling): RU per box, and whether boxes first fill the free RU
            # of the SU's leaf racks before dedicated shuffle racks are added
            "shuffle_box_ru": 1, "boxes_in_leaf_racks": False,
            # compute_rack_width_m: compute rack width (None = rack_width_m; Helios double-wide ORv3 = 1.2)
            # core_racks_per_row: "auto" = as many network racks as fit in the longest compute row, or a number
            "compute_rack_width_m": None, "core_racks_per_row": "auto",
            # storage and control (head / login) node racks: RU per node and a per-rack cap (power / cooling).
            # These are assumptions: use the server model's height and the rack's power budget.
            "storage_node_ru": 2, "storage_nodes_per_rack": 16, "control_node_ru": 1, "control_nodes_per_rack": 16,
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
        user = {k: v for k, v in (cfg.get("layout") or {}).items() if v is not None}
        if "max_racks_per_row" in user and "max_compute_racks_per_row" not in user:
            user["max_compute_racks_per_row"] = user["max_racks_per_row"]      # older inputs
        self.o.update(user)
        cl, nets = d["cluster"], d["networks"]
        self.npr, self.racks, self.nodes = cl["nodes_per_rack"], cl["racks"], cl["nodes"]
        vendor = str((cl.get("platform") or {}).get("vendor") or "") if isinstance(cl.get("platform"), dict) else ""
        self.unit = "Rail pod" if vendor.upper() == "AMD" else "SU"
        self.unit_tag = "RP" if self.unit == "Rail pod" else "SU"
        st = cfg.get("storage") or {}
        self.storage_nodes = int(st.get("nodes") or 0) if st.get("enabled", True) else 0
        fe_c = cfg.get("frontend") or {}
        self.control_nodes = sum(int(e.get("count") or 0) for e in (fe_c.get("extra_endpoints") or [])) \
            if fe_c.get("enabled", True) else 0
        nr = cfg["network_racks"]
        self.max_sw = int(nr["max_switches_per_rack"])
        self.leaf_max = int(nr.get("leaf_rack_switches") or self.max_sw)
        self.core_max = int(nr.get("core_rack_switches") or self.max_sw)
        fe = nets.get("frontend") or {}
        self.fe_per_su = fe.get("per_su_leaves") if fe.get("enabled") else None
        self.fe_leaf_model = fe.get("leaf_model")
        self.pos: Dict[str, Tuple[float, float, int]] = {}      # name -> (x m, y m within its hall, hall)
        self.halls = max(1, int(self.o.get("halls") or 1))
        self.cur_hall = 1
        self.hall_row: Dict[int, Tuple[int, int]] = {}          # global row index -> (hall, row index in hall)
        self.hall_next: Counter = Counter()
        self.box_members: Dict[str, List[str]] = {}            # shuffler box -> the cassettes it holds
        self.rack_list: List[Dict[str, Any]] = []
        self.rows: List[Dict[str, Any]] = []
        be = nets["backend"]
        self.pm = BackendPortMap(d) if be.get("enabled") else None
        # trunk: shuffle built into the cable; ydirect: Y cables straight to the leaves — no patch racks either way
        self.trunk = bool(self.pm and self.pm.sh and self.pm.sh.get("form") in ("trunk", "ydirect"))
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
        hall, local = self._hrow(row)
        r = {"rack": name, "kind": kind, "row": row + 1, "slot": slot + 1, "su": su, "devices": [],
             "ru_used": 0, "x_m": round(x0, 3), "w_m": w, "hall": hall, "hall_row": local + 1}
        self.rack_list.append(r)
        self.pos[name] = (x0 + w / 2.0, local * self.pitch, hall)
        return r

    def _hrow(self, row: int) -> Tuple[int, int]:
        """(hall, row index within the hall) of a global row: a row joins the current hall when first used."""
        if row not in self.hall_row:
            self.hall_row[row] = (self.cur_hall, self.hall_next[self.cur_hall])
            self.hall_next[self.cur_hall] += 1
        return self.hall_row[row]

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
            if pm.sh and pm.sh.get("form") == "box":
                T = pm.sh["group_nodes"]
                n_s = min(pm.su_nodes, self.nodes - s * pm.su_nodes)
                for r in range(pm.rails):
                    for g in range(pm.G):
                        for i in range(int(math.ceil(n_s / float(T)))):
                            shuffles.append("SH-SU%d-R%d-G%d-%03d" % (s + 1, r + 1, g + 1, i + 1))
                pb = max(int(pm.sh.get("per_box") or 1), 1)         # cassettes per shuffler box, filled per SU
                cas, shuffles = shuffles, []
                for j in range(0, len(cas), pb):
                    bx = "SHB-SU%d-%02d" % (s + 1, j // pb + 1)
                    self.box_members[bx] = cas[j:j + pb]
                    shuffles.append(bx)
            elif pm.sh:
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
        self.halls = max(1, min(self.halls, len(self.su_groups)))      # whole SUs per hall
        for gi, g in enumerate(self.su_groups):
            self.cur_hall = gi * self.halls // len(self.su_groups) + 1   # SUs spread evenly over the halls
            g["hall"] = self.cur_hall
            racks = g["racks"]
            n_rows = max(1, int(math.ceil(len(racks) / float(o["max_compute_racks_per_row"]))))
            per_row = int(math.ceil(len(racks) / float(n_rows))) if racks else 0
            fe_l = g.get("fe_leaves") or []
            fe_ru = self.cat.switch(self.fe_leaf_model).ru if fe_l else 0
            n_sw = len(g["leaves"]) + len(fe_l)
            ru_all = len(g["leaves"]) * leaf_ru + len(fe_l) * fe_ru
            n_leaf = max(int(math.ceil(n_sw / float(self.leaf_max))),
                         int(math.ceil(ru_all / float(o["usable_ru"])))) if n_sw else 0
            # leaves spread evenly over the leaf racks: RU used per leaf rack
            be_l = [(lf, leaf_model, leaf_ru) for lf in g["leaves"]]
            fe_d = [(lf, self.fe_leaf_model, fe_ru) for lf in fe_l]
            split = [(be_l[i * len(be_l) // n_leaf:(i + 1) * len(be_l) // n_leaf] +
                      fe_d[i * len(fe_d) // n_leaf:(i + 1) * len(fe_d) // n_leaf]) for i in range(n_leaf)]
            box = bool(self.pm and self.pm.sh and self.pm.sh.get("form") == "box")
            unit_ru = int(o["shuffle_box_ru"]) if box else 1
            per_ru = 1 if box else int(o["cassettes_per_ru"])
            in_leaf = []                                       # (leaf rack index, free RU) for boxes
            if box and o.get("boxes_in_leaf_racks"):
                in_leaf = [int(o["usable_ru"]) - sum(x[2] for x in sp) for sp in split]
            free_units = sum(f // unit_ru for f in in_leaf)
            rest = max(len(g["shuffles"]) - free_units, 0)
            cas_per_rack = per_ru * (int(o["usable_ru"]) // unit_ru)
            n_patch = int(math.ceil(rest / float(cas_per_rack))) if rest else 0
            if rest:                                           # a shuffler rack in every row of the SU
                n_patch = min(max(n_patch, n_rows), rest)
            patch: List[Dict[str, Any]] = []
            leafr: List[Dict[str, Any]] = []
            for ri in range(n_rows):
                chunk = racks[ri * per_row:(ri + 1) * per_row]
                # this row's even share of the SU's patch and leaf racks (every row of the SU gets some)
                p_ids = list(range(ri * n_patch // n_rows, (ri + 1) * n_patch // n_rows))
                l_ids = list(range(ri * n_leaf // n_rows, (ri + 1) * n_leaf // n_rows))
                net_here = len(p_ids) + len(l_ids)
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
                for j, i in enumerate(p_ids):
                    patch.append(self._add_rack("NET-%s%d-PP%d" % (self.unit_tag, g["su"], i + 1), "patch", row,
                                                half + j, g["su"], half * cw + j * nw, nw))
                for j, i in enumerate(l_ids):
                    jj = len(p_ids) + j
                    leafr.append(self._add_rack("NET-%s%d-LF%d" % (self.unit_tag, g["su"], i + 1), "leaf", row,
                                                half + jj, g["su"], half * cw + jj * nw, nw))
                self.rows.append({"row": row + 1, "kind": "compute", "su": g["su"], "compute_racks": len(chunk),
                                  "network_racks": net_here, "length_m": round(row_len, 2)})
                row += 1
            for i, rk in enumerate(leafr):
                self._fill([rk], split[i], 10 ** 6)
            shs = list(g["shuffles"])
            if box:
                model = "MMC-16 shuffler box (%d x %s cassettes)" % (self.pm.sh.get("per_box") or 1,
                                                                  self.pm.sh["size"])

                def holds(bx):
                    m = self.box_members.get(bx) or [bx]
                    return "%s (%s%s)" % (bx, m[0], (" \u2026 %s, %d cassettes" % (m[-1], len(m)))
                                          if len(m) > 1 else "")

                def at(bx, rk):
                    for c in self.box_members.get(bx) or []:
                        self.pos[c] = self.pos[rk["rack"]]
                    self.pos[bx] = self.pos[rk["rack"]]
                for i, f in enumerate(in_leaf):          # boxes first into the leaf racks' free RU
                    for _ in range(f // unit_ru):
                        if not shs:
                            break
                        sh, rk = shs.pop(0), leafr[i]
                        rk["devices"].append({"name": holds(sh), "model": model, "ru": unit_ru,
                                              "u": rk["ru_used"] + 1})
                        rk["ru_used"] += unit_ru
                        at(sh, rk)
                for i, sh in enumerate(shs):
                    rk = patch[i * len(patch) // len(shs)]     # spread evenly over the SU's shuffler racks
                    rk["devices"].append({"name": holds(sh), "model": model, "ru": unit_ru,
                                          "u": rk["ru_used"] + 1})
                    rk["ru_used"] += unit_ru
                    at(sh, rk)
            else:
                first: Dict[int, int] = {}
                for i, sh in enumerate(shs):
                    pi = i * len(patch) // len(shs)            # spread evenly over the SU's shuffler racks
                    rk = patch[pi]
                    u = (i - first.setdefault(pi, i)) // per_ru + 1
                    if not rk["devices"] or rk["devices"][-1]["u"] != u:
                        rk["devices"].append({"name": "Shuffle panel U%d" % u, "model": "shuffle panel",
                                              "ru": 1, "u": u})
                        rk["ru_used"] = u
                    self.pos[sh] = self.pos[rk["rack"]]
        self.compute_rows = row

    # ---------------------------------------------------------------- core rows
    def _core_devices(self, nets, be) -> "OrderedDict[str, List[Tuple[str, str, int]]]":
        """Shared devices by rack group: back-end spines, front-end spines, management, storage network."""
        grp: "OrderedDict[str, List[Tuple[str, str, int]]]" = OrderedDict(
            (k, []) for k in ("be-spine", "fe-spine", "svc-leaf", "mgmt", "storage-net", "oob"))
        pm = self.pm
        if pm and pm.pl["tiers"] >= 2:
            pl = pm.pl
            sp_ru = self.cat.switch(pl["spine_model"]).ru
            devs = grp["be-spine"]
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
        for net, key in (("frontend", "fe-spine"), ("storage", "storage-net"), ("inband", "mgmt"), ("oob", "mgmt")):
            n = nets.get(net, {})
            for s in n.get("switches", []):
                if s["role"] in ("oob-leaf", "oob-access"):
                    continue                     # OOB access lives in the compute / network racks themselves
                if net == "frontend" and s["role"] == "leaf" and self.fe_per_su:
                    continue                     # racked with the SU leaves
                ru = self.cat.switch(s["model"]).ru
                k_ = "svc-leaf" if net == "frontend" and s["role"].endswith("-leaf") else key
                if net == "oob":
                    k_ = "oob"                   # OOB aggregation / core: their own OOB racks in the service pod
                grp[k_] += [("%s-%s-%02d" % (net.upper()[:3], s["role"], i + 1), s["model"], ru)
                            for i in range(s["qty"])]
        return grp

    def _racks_needed(self, devs, per_rack) -> int:
        n_racks, used, cnt = 0, 0, 0
        for _, _, ru in devs:
            if cnt == 0 or cnt >= per_rack or used + ru > self.o["usable_ru"]:
                n_racks += 1
                cnt, used = 0, 0
            cnt += 1
            used += ru
        return n_racks

    def _place_core(self, nets, be):
        nw = float(self.o["rack_width_m"])
        cpr = self.o.get("core_racks_per_row", "auto")
        if str(cpr).lower() == "auto" or not cpr:
            # keep these rows no longer than the compute rows (Helios: 7 x 1.2 m + 2 network racks -> 16 racks)
            per_row = max(4, int((self.max_row_len + 1e-6) // nw)) if self.max_row_len else \
                int(self.o["max_compute_racks_per_row"])
        else:
            per_row = int(cpr)
        self.core_per_row = per_row
        grp = self._core_devices(nets, be)
        o = self.o
        st_ru, ct_ru = int(o["storage_node_ru"]), int(o["control_node_ru"])
        st_per = max(1, min(int(o["storage_nodes_per_rack"]), int(o["usable_ru"]) // max(st_ru, 1)))
        ct_per = max(1, min(int(o["control_nodes_per_rack"]), int(o["usable_ru"]) // max(ct_ru, 1)))
        # rows after the compute rows, one block of rows per rack group (a group never shares a rack or a row)
        blocks = [("be-spine", "BE-SP", "Back-end spines", grp["be-spine"], self.core_max),
                  ("fe-spine", "FE-SP", "Front-end spines", grp["fe-spine"], self.core_max)]
        node_row = [("svc-leaf", "NET-SVC-LF", grp["svc-leaf"], self.leaf_max),
                    ("storage", "STO", [("STO-NODE-%03d" % (i + 1), "storage node", st_ru)
                                        for i in range(self.storage_nodes)], st_per),
                    ("control", "CTL", [("CTL-NODE-%03d" % (i + 1), "head / login / control node", ct_ru)
                                        for i in range(self.control_nodes)], ct_per),
                    ("storage-net", "STO-SW", grp["storage-net"], self.core_max),
                    ("oob", "NET-OOB", grp["oob"], 10 ** 6)]       # 1U OOB switches: limited by RU only
        row = self.compute_rows
        self.core_rows = 0
        for kind, tag, label, devs, cap in blocks:
            if not devs:
                continue
            n_racks = self._racks_needed(devs, cap)
            racks = []
            for h in range(1, self.halls + 1):                 # each hall gets an even share of the spine racks
                idx = [i for i in range(n_racks) if i * self.halls // n_racks + 1 == h]
                if not idx:
                    continue
                self.cur_hall = h
                racks += [self._add_rack("%s-%02d" % (tag, i + 1), kind, row + j // per_row, j % per_row)
                          for j, i in enumerate(idx)]
                nrows = int(math.ceil(len(idx) / float(per_row)))
                for r in range(nrows):
                    k = min(per_row, len(idx) - r * per_row)
                    self.rows.append({"row": row + r + 1, "kind": kind, "label": label, "su": None,
                                      "compute_racks": 0, "network_racks": k, "length_m": round(k * nw, 2)})
                row += nrows
                self.core_rows += nrows
            self._fill(racks, devs, cap)
        self.cur_hall = 1                                      # service pod (and any overflow) in hall 1
        # storage and control nodes (and a dedicated storage fabric's switches) share the storage & control rows,
        # each kind in its own racks
        plan = [(kind, tag, devs, cap, self._racks_needed(devs, cap)) for kind, tag, devs, cap in node_row if devs]
        total = sum(p_[4] for p_ in plan)
        if total:
            # slot order: the service pod leaf racks (and a storage fabric's racks) in the middle of the node racks
            nodes_ = [(kind, k) for kind, _, _, _, n_ in plan if kind in ("storage", "control") for k in range(n_)]
            nets_ = [(kind, k) for kind, _, _, _, n_ in plan if kind not in ("storage", "control") for k in range(n_)]
            half = (len(nodes_) + 1) // 2
            seq = nodes_[:half] + nets_ + nodes_[half:]
            # the service pod's racks are shared out evenly across the halls, in that order
            place: Dict[Tuple[str, int], Tuple[int, int]] = {}
            hall_rows: List[Tuple[int, int, int]] = []          # (global row, racks, node racks)
            for h in range(1, self.halls + 1):
                mine = [key for j, key in enumerate(seq) if j * self.halls // total + 1 == h]
                if not mine:
                    continue
                self.cur_hall = h
                nrows = int(math.ceil(len(mine) / float(per_row)))
                for r_ in range(nrows):
                    self._hrow(row + r_)                       # claim this hall's service pod rows in order
                for p_, key in enumerate(mine):
                    place[key] = (row + p_ // per_row, p_ % per_row)
                for r_ in range(nrows):
                    keys = mine[r_ * per_row:(r_ + 1) * per_row]
                    hall_rows.append((row + r_, len(keys), sum(1 for kk in keys if kk[0] in ("storage", "control"))))
                row += nrows
                self.core_rows += nrows
            for kind, tag, devs, cap, n_racks in plan:
                racks = [self._add_rack("%s-%02d" % (tag, k + 1), kind, *place[(kind, k)]) for k in range(n_racks)]
                self._fill(racks, devs, cap)
            for rw, k, nd in hall_rows:
                self.rows.append({"row": rw + 1, "kind": "storage", "label": "Service pod",
                                  "su": None, "compute_racks": 0, "network_racks": k - nd,
                                  "node_racks": nd, "length_m": round(k * nw, 2)})
            self.cur_hall = 1
        self._place_mgmt(grp["mgmt"], row, per_row, nw)

    def _place_mgmt(self, devs, row, per_row, nw):
        """Management switches into free RU of the other racks; extra front-end spine racks only if none is free."""
        if not devs:
            return
        usable = int(self.o["usable_ru"])
        by_kind: Dict[str, List[Dict[str, Any]]] = {}
        for r in self.rack_list:
            by_kind.setdefault(r["kind"], []).append(r)

        def put(rk, name, model, ru):
            rk["devices"].append({"name": name, "model": model, "ru": ru, "u": rk["ru_used"] + 1})
            rk["ru_used"] += ru
            self.pos[name] = self.pos[rk["rack"]]

        left = []
        access = [d_ for d_ in devs if "access" in d_[0]]
        others = [d_ for d_ in devs if "access" not in d_[0]]
        # access switches: spread round-robin over the compute rows' leaf racks (then patch racks)
        cand = by_kind.get("leaf", []) + by_kind.get("patch", [])
        i = 0
        for name, model, ru in access:
            for k in range(len(cand)):
                rk = cand[(i + k) % len(cand)]
                if rk["ru_used"] + ru <= usable:
                    put(rk, name, model, ru)
                    i = (i + k + 1) % len(cand)
                    break
            else:
                left.append((name, model, ru))
        # aggregation / core: service pod leaf racks first (most free RU), then a storage fabric's racks, the
        # front-end and back-end spine racks, and last the compute rows' leaf racks
        cand = (by_kind.get("svc-leaf", []) + by_kind.get("storage-net", []) + by_kind.get("fe-spine", []) +
                by_kind.get("be-spine", []) + by_kind.get("leaf", []))
        for name, model, ru in others:
            rk = next((r for r in cand if r["ru_used"] + ru <= usable), None)
            if rk is None:
                left.append((name, model, ru))
            else:
                put(rk, name, model, ru)
        if left:
            n_fe = len(by_kind.get("fe-spine", []))
            n_racks = self._racks_needed(left, 10 ** 6)
            racks = [self._add_rack("FE-SP-%02d" % (n_fe + k + 1), "fe-spine", row + k // per_row, k % per_row)
                     for k in range(n_racks)]
            nrows = int(math.ceil(n_racks / float(per_row)))
            for r in range(nrows):
                k = min(per_row, n_racks - r * per_row)
                self.rows.append({"row": row + r + 1, "kind": "fe-spine",
                                  "label": "Front-end spines (management overflow)", "su": None,
                                  "compute_racks": 0, "network_racks": k, "length_m": round(k * nw, 2)})
            self._fill(racks, left, 10 ** 6)
            self.core_rows += nrows

    # ---------------------------------------------------------------- lengths
    def length(self, a: str, b: str) -> float:
        (xa, ya, ha), (xb, yb, hb) = self.pos[a], self.pos[b]
        if ha != hb:                                           # between data halls: longest standard length
            return float(self.o["bins_m"][-1])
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
                key = ((row[18], row[19]) if self.pm.sh.get("form") == "box"   # one Y cable per cage
                       else (row[4], row[6], row[7]))          # one jumper per NIC port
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
        fsh_len: Dict[str, float] = {}
        for row in self.pm.fabric_rows():
            m = self.length(row[3], row[5])
            if len(row) > 13 and row[13]:                      # one shuffler cable per id: its longest leg
                fsh_len[row[13]] = max(fsh_len.get(row[13], 0.0), m)
            else:
                h[row[2]][self.binned(m)] += 1
        for m in fsh_len.values():
            h["leaf-spine"][self.binned(m)] += 1
        return h

    # ---------------------------------------------------------------- summary
    def summary(self) -> Dict[str, Any]:
        kinds = Counter(r["kind"] for r in self.rack_list)
        for w in self.rows:                                    # each row's hall and its row number in that hall
            h_, r_ = self.hall_row.get(w["row"] - 1, (1, w["row"] - 1))
            w["hall"], w["hall_row"] = h_, r_ + 1
        hall_m = {}
        for h in sorted({r["hall"] for r in self.rack_list}):
            rs = [r for r in self.rack_list if r["hall"] == h]
            hall_m[h] = (round(max(r["x_m"] + r["w_m"] for r in rs), 1),
                         round(max(self.pos[r["rack"]][1] for r in rs) + self.o["rack_depth_m"], 1))
        core = kinds["be-spine"] + kinds["fe-spine"] + kinds["svc-leaf"] + kinds["storage-net"] + kinds["oob"]
        return {"options": {k: v for k, v in self.o.items()}, "rows": self.rows, "unit": self.unit,
                "compute_racks": kinds["compute"], "patch_racks": kinds["patch"], "leaf_racks": kinds["leaf"],
                "be_spine_racks": kinds["be-spine"], "fe_spine_racks": kinds["fe-spine"],
                "svc_leaf_racks": kinds["svc-leaf"], "storage_net_racks": kinds["storage-net"],
                "oob_racks": kinds["oob"],
                "storage_racks": kinds["storage"], "control_racks": kinds["control"],
                "storage_nodes": self.storage_nodes, "control_nodes": self.control_nodes,
                "core_racks": core, "network_racks": kinds["patch"] + kinds["leaf"] + core,
                "core_racks_per_row": getattr(self, "core_per_row", None),
                "compute_rack_width_m": self.cw,
                "hall_m": max(hall_m.values()) if hall_m else (0, 0), "halls": self.halls,
                "hall_list": [{"hall": h, "size_m": hall_m[h],
                               "compute_racks": sum(1 for r in self.rack_list if r["hall"] == h
                                                    and r["kind"] == "compute"),
                               "network_racks": sum(1 for r in self.rack_list if r["hall"] == h
                                                    and r["kind"] not in ("compute", "storage", "control")),
                               "node_racks": sum(1 for r in self.rack_list if r["hall"] == h
                                                 and r["kind"] in ("storage", "control")),
                               "sus": [g["su"] for g in self.su_groups if g.get("hall") == h]}
                              for h in sorted(hall_m)],
                "racks": [{k: v for k, v in r.items()} for r in self.rack_list if r["kind"] != "compute"],
                "compute_rack_positions": [{"rack": r["rack"], "row": r["row"], "slot": r["slot"], "su": r["su"],
                                            "x_m": r["x_m"], "w_m": r["w_m"], "hall": r["hall"],
                                            "hall_row": r["hall_row"]}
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
