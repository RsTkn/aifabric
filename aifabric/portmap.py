"""Back-end port maps: every NIC leg -> leaf port, every leaf uplink -> spine port (and spine -> super-spine).

Naming
  node     R005-N12          rack 5, node/tray slot 12
  NIC      NIC3 port 2 leg 1 NIC card on the node, port on that card (dual-port CX-8/CX-9), breakout leg of
                             the port (a port fans out to at most 4 planes)
  leaf     P2-SU1-L3         plane 2, scalable unit 1, rail-3 leaf   (P1-L1 for single-switch / packed planes)
  spine    P2-S07            plane 2, spine 7                        (3-tier: P2-POD1-S07 pod spines)
  super    P2-SS3-02         plane 2, super-spine group 3 (fed by spine #3 of every pod), member 2
  port     12 or 12/3        faceplate port 12, breakout sub-port 3

Port layout on every switch: downlinks first (port 1 ..), uplinks after the downlink block.

Plane / rail mapping (matches the sizing engine)
  NICs form G plane groups (G = nic_groups); see nic_slot() for group / rail / GPU of each NIC port.
  Each NIC port splits S ways (S = port_split); leg l of a group-g NIC goes to plane g*S + l.
"""
from __future__ import annotations

import csv
import io
from typing import Any, Dict, Iterator, List, Optional

from .optics import end_plan, jumper_name, shuffle_end_part, part_no, MEDIA_FIBER

NIC_COLS = ["cable_id", "plane", "su", "rack", "node", "gpu", "nic", "nic_port", "nic_leg", "rail", "speed_g",
            "leaf", "leaf_port", "nic_optic", "nic_harness", "leaf_optic", "leaf_harness", "cable",
            "shuffle", "shuffle_in", "shuffle_out", "leaf_conn"]
FAB_COLS = ["cable_id", "plane", "tier", "a_device", "a_port", "b_device", "b_port", "speed_g",
            "a_optic", "a_harness", "b_optic", "b_harness", "cable", "shuffle"]


def _pname(idx0: int, split: int, base: int = 0) -> str:
    """0-based link index on a port block -> 'port' or 'port/sub' (ports are 1-based, after `base`)."""
    port = base + idx0 // split + 1
    return "%d/%d" % (port, idx0 % split + 1) if split > 1 else "%d" % port


def _parts(lg: Dict[str, Any], style: str) -> Dict[str, str]:
    a, b = lg["a"], lg["b"]
    pa = end_plan(a, lg["speed"], lg["media"], style, b["cage"] == "CPO")
    pb = end_plan(b, lg["speed"], lg["media"], style, a["cage"] == "CPO")
    fpl = max(pa["fibers_per_link"], pb["fibers_per_link"])
    ca, cb = ("MPO-12", "MPO-12") if fpl == 2 else (pa["leg_conn"], pb["leg_conn"])
    cable = jumper_name(ca, cb, MEDIA_FIBER.get(lg["media"], "SMF")) if lg["media"] not in ("aoc", "dac") \
        else "%s %s" % (lg["media"].upper(), "breakout" if max(a["split"], b["split"]) > 1 else "cable")
    if fpl == 2:
        cable = "2 x " + cable
    return {"a_optic": part_no(pa["part"] or ""), "a_harness": pa["harness"] or "",
            "b_optic": part_no(pb["part"] or ""), "b_harness": pb["harness"] or "", "cable": cable}


def nic_slot(i: int, nic: Dict[str, Any], gpn: int, G: int) -> Dict[str, int]:
    """Where NIC port i of a node sits (all 0-based; ports are numbered cage by cage: cage = i // ports_per_cage).
    Returns gpu, nic (NIC number in GPU order), cage, port (in cage), group (plane group), rail.
    Default: a cage holds one GPU's NIC ports, group = i % G, rail = i // G.
    cage_map "paired" (Helios): GPU g owns adjacent NICs, each NIC goes to the adjacent cage, so a block of
    `ports_per_cage` GPUs shares a block of NICs-per-GPU cages and a GPU's NICs land in different cages. Each cage
    serves one plane group (cage c -> group c % G: OSFP1/3 -> planes 1-2, OSFP2/4 -> planes 3-4 at 4 planes), so a
    GPU's NICs cover every group; rails within a group = that group's cage ports in order."""
    n = int(nic["count"])
    ppc = int(nic.get("ports_per_cage", 1))
    c, k = divmod(i, ppc)
    npg = max(n // gpn, 1) if n % gpn == 0 else 1
    if nic.get("cage_map") == "paired" and ppc > 1 and npg > 1 and n % (ppc * npg) == 0 and G == npg:
        gpu = (c // npg) * ppc + k
        # whole cages belong to one plane group: odd cages (OSFP1, 3) -> group 1, even (OSFP2, 4) -> group 2;
        # a group's rails are its cages' ports in order (group 1: OSFP1/1, OSFP1/2, OSFP3/1, OSFP3/2)
        return {"gpu": gpu, "nic": gpu * npg + c % npg, "cage": c, "port": k, "group": c % G,
                "rail": (c // G) * ppc + k}
    return {"gpu": i // npg, "nic": i, "cage": c, "port": k, "group": i % G, "rail": i // G}


def nic_gpu(i: int, nic: Dict[str, Any], gpn: int, G: int = 1) -> int:
    return nic_slot(i, nic, gpn, G)["gpu"]


def node_term(d: Dict[str, Any]) -> str:
    return (d.get("platform") or {}).get("node_term") or "node"


class BackendPortMap:
    def __init__(self, d: Dict[str, Any]):
        be = d["networks"]["backend"]
        if not be.get("enabled"):
            raise ValueError("back-end network disabled")
        self.be, self.pl, cl = be, be["plane"], d["cluster"]
        self.P, self.G, self.S = be["planes"], be["nic_groups"], be["port_split"]
        self.rails = be["rails_per_plane"]
        self.n_nics = int(be["nic"]["count"])                 # NIC ports per node
        self.ppc = int(be["nic"].get("ports_per_cage", 1))
        self.nodes, self.npr, self.gpn = cl["nodes"], cl["nodes_per_rack"], cl["gpus_per_node"]
        self.npg = max(self.n_nics // self.gpn, 1) if self.n_nics % self.gpn == 0 else 1
        self.slots = [nic_slot(i, be["nic"], self.gpn, self.G) for i in range(self.n_nics)]
        self.gpu_of = [x["gpu"] for x in self.slots]
        paired = be["nic"].get("cage_map") == "paired" and self.ppc > 1
        # paired: name the NIC itself (GPU order) and its cage/port; otherwise the NIC module and its port
        self.nic_cols = [["NIC%d" % (x["nic"] + 1), "OSFP%d/%d" % (x["cage"] + 1, x["port"] + 1)] if paired else
                         ["NIC%d" % (i // self.ppc + 1), i % self.ppc + 1 if self.ppc > 1 else ""]
                         for i, x in enumerate(self.slots)]
        self.node_tag = "T" if (d.get("platform") or {}).get("node_term") == "compute tray" else "N"
        self.speed, self.up_speed = be["endpoint_speed"], self.pl["up_speed"]
        style = d["config"]["backend"].get("optics_style", "2xdr4")
        links = {l["tier"]: l for l in be["links"]}
        self.nl = links["nic-leaf"]
        self.ls, self.ss = links.get("leaf-spine"), links.get("spine-superspine")
        self.f = self.nl["b"]["split"]                         # leaf downlink breakout
        self.sh = self.nl.get("shuffle")
        if self.sh:
            fb = MEDIA_FIBER.get(self.nl["media"], "SMF")
            self.nl_parts = {"a_optic": part_no(shuffle_end_part(self.nl["a"], self.nl["media"])), "a_harness": "",
                             "b_optic": part_no(shuffle_end_part(self.nl["b"], self.nl["media"])), "b_harness": "",
                             "cable": ("MMC-16 to 2x MPO-8 %s Y cable -> shuffler box %s -> MMC-16 straight cable" % (
                                           fb, self.sh["size"]) if self.sh.get("form") == "box" else
                                       "MMC-16 to 2x MPO-8 %s Y cable (2 trays -> leaf port)" % fb
                                       if self.sh.get("form") == "ydirect" else
                                       "shuffler trunk %s %s (MPO-12 -> %s)" % (self.sh["size"], fb, self.sh["sw_conn"])
                                       if self.sh.get("form") == "trunk" else
                                       "MPO-12 %s jumper -> shuffle %s -> %s jumper" % (fb, self.sh["size"],
                                                                                       self.sh["sw_conn"]))}
        else:
            self.nl_parts = _parts(self.nl, style)
        self.fsh = self.ls.get("fabric_shuffle") if self.ls else None
        self.ls_parts = _parts(self.ls, style) if self.ls else None
        if self.fsh:
            self.ls_parts = {"a_optic": "", "a_harness": "", "b_optic": "", "b_harness": "",
                             "cable": "MMC-16 shuffler cable %s" % self.fsh["size"]}
        self.ss_parts = _parts(self.ss, style) if self.ss else None
        pl = self.pl
        self.rail_opt = bool(d["config"]["backend"].get("rail_optimized", True))
        self.rpl = pl["rails_per_leaf"]
        self.leaves_per_su = max(self.rails // self.rpl, 1)
        self.su_nodes = pl["su_nodes"]
        self.packed = pl["tiers"] == 1 or (self.rail_opt and self.rpl > 1)
        # non-rail: cumulative endpoint offsets per leaf
        self.cum = []
        c = 0
        for x in pl["leaf_down_links"]:
            self.cum.append(c)
            c += x

    # ---- naming --------------------------------------------------------------
    def node_name(self, j: int) -> str:
        return "R%03d-%s%02d" % (j // self.npr + 1, self.node_tag, j % self.npr + 1)

    def leaf_name(self, p: int, li: int) -> str:
        if self.pl["tiers"] == 1:
            return "P%d-L1" % (p + 1)
        if self.rail_opt and not self.packed:
            return "P%d-SU%d-L%d" % (p + 1, li // self.leaves_per_su + 1, li % self.leaves_per_su + 1)
        return "P%d-L%d" % (p + 1, li + 1)

    def su_of_node(self, j: int) -> int:
        return 1 if self.packed or not self.rail_opt else j // self.su_nodes + 1

    def su_of_leaf(self, li: int) -> int:
        return 1 if self.packed or not self.rail_opt else li // self.leaves_per_su + 1

    def leaf_slot(self, j: int, r: int):
        """(leaf index in plane, 0-based downlink index on that leaf) for node j, rail r."""
        if self.pl["tiers"] == 1:
            return 0, r * self.nodes + j
        if self.rail_opt:
            if self.rpl > 1:
                return r // self.rpl, (r % self.rpl) * self.nodes + j
            return (j // self.su_nodes) * self.rails + r, j % self.su_nodes
        e = j * self.rails + r
        lo, hi = 0, len(self.cum) - 1
        while lo < hi:                                         # last leaf whose start <= e
            mid = (lo + hi + 1) // 2
            if self.cum[mid] <= e:
                lo = mid
            else:
                hi = mid - 1
        return lo, e - self.cum[lo]

    # ---- rows ---------------------------------------------------------------
    def nic_rows(self, su: Optional[int] = None) -> Iterator[List[Any]]:
        n = 0
        for j in range(self.nodes):
            if su is not None and self.su_of_node(j) != su:
                continue
            for i in range(self.n_nics):
                g, r = self.slots[i]["group"], self.slots[i]["rail"]
                for leg in range(self.S):
                    p = g * self.S + leg
                    li, idx = self.leaf_slot(j, r)
                    n += 1
                    q = self.nl_parts
                    shx = ["", "", "", ""]
                    if self.sh and self.sh.get("form") in ("box", "ydirect"):
                        T, jj, su_ = self.sh["group_nodes"], j % self.su_nodes, self.su_of_node(j)
                        if self.sh["form"] == "ydirect":    # Y cable id, its MPO-8 leg, straight to the leaf
                            shx = ["Y-SU%d-R%d-G%d-%03d" % (su_, r + 1, g + 1, jj // 2 + 1), jj % 2 + 1, "", 1]
                        else:
                            lpl = self.sh["lanes_per_leg"]
                            out = leg * self.sh["outs_per_plane"] + (jj % T) * lpl // self.sh["leaf_conn_lanes"]
                            shx = ["SH-SU%d-R%d-G%d-%03d" % (su_, r + 1, g + 1, jj // T + 1),
                                   (jj % T) // 2 + 1, out + 1, 1]
                    elif self.sh:
                        k = self.sh["nic_conns"]
                        jj = j % self.su_nodes
                        shx = ["SH-SU%d-R%d-G%d-%03d" % (self.su_of_node(j), r + 1, g + 1, jj // k + 1),
                               jj % k + 1, leg + 1, (idx % self.f) // k + 1]
                    yield ["BE-N%07d" % n, p + 1, self.su_of_node(j), "R%03d" % (j // self.npr + 1),
                           self.node_name(j), "GPU%d" % (self.gpu_of[i] + 1)] + self.nic_cols[i] + [
                           leg + 1 if self.S > 1 else "", r + 1, self.speed, self.leaf_name(p, li),
                           _pname(idx, self.f), q["a_optic"], q["a_harness"], q["b_optic"], q["b_harness"],
                           q["cable"]] + shx

    def fabric_rows(self, su: Optional[int] = None) -> Iterator[List[Any]]:
        pl = self.pl
        if pl["tiers"] < 2:
            return
        u, fu, fs = pl["up_per_leaf"], self.ls["a"]["split"], self.ls["b"]["split"]
        base = pl["leaf_down_ports"]
        n = 0
        q = self.ls_parts
        for p in range(self.P):
            for li in range(pl["leaves"]):
                if su is not None and self.su_of_leaf(li) != su:
                    continue
                for k in range(u):
                    if pl["tiers"] == 2:
                        S = pl["spines"]
                        lps = pl["links_per_leaf_spine"]
                        sp, idx = k % S, li * lps + k // S
                        spine = "P%d-S%02d" % (p + 1, sp + 1)
                    else:
                        pod = li // pl["leaves_per_pod"]
                        spine = "P%d-POD%d-S%02d" % (p + 1, pod + 1, k + 1)
                        idx = li % pl["leaves_per_pod"]
                    n += 1
                    shc = ("LS-P%d-%03d-U%02d" % (p + 1, li // self.fsh["k"] + 1, k // fu + 1)
                           if self.fsh else "")
                    yield ["BE-F%07d" % n, p + 1, "leaf-spine", self.leaf_name(p, li), _pname(k, fu, base),
                           spine, _pname(idx, fs), self.up_speed, q["a_optic"], q["a_harness"], q["b_optic"],
                           q["b_harness"], q["cable"], shc]
        if pl["tiers"] == 3:
            q = self.ss_parts
            half = pl["spine_ports"] // 2
            per_group = pl["superspine_per_group"]
            lpp = half // per_group
            fa, fb = self.ss["a"]["split"], self.ss["b"]["split"]
            first_pod = None
            if su is not None:
                li0 = (su - 1) * self.leaves_per_su
                first_pod = li0 // pl["leaves_per_pod"]
            for p in range(self.P):
                for pod in range(pl["pods"]):
                    if first_pod is not None and pod != first_pod:
                        continue
                    for k in range(u):
                        for m in range(half):
                            ssi, jj = m % per_group, m // per_group
                            n += 1
                            yield ["BE-F%07d" % n, p + 1, "spine-superspine",
                                   "P%d-POD%d-S%02d" % (p + 1, pod + 1, k + 1), _pname(half + m, fa),
                                   "P%d-SS%d-%02d" % (p + 1, k + 1, ssi + 1), _pname(pod * lpp + jj, fb),
                                   self.up_speed, q["a_optic"], q["a_harness"], q["b_optic"], q["b_harness"],
                                   q["cable"], ""]

    # ---- checks -------------------------------------------------------------
    def counts(self) -> Dict[str, int]:
        pl = self.pl
        nic = self.nodes * self.n_nics * self.S
        fab = 0
        if pl["tiers"] >= 2:
            fab = self.P * pl["leaves"] * pl["up_per_leaf"]
        if pl["tiers"] == 3:
            fab += self.P * pl["pods"] * pl["up_per_leaf"] * (pl["spine_ports"] // 2)
        return {"nic_leaf": nic, "fabric": fab}

    def verify(self) -> Dict[str, Any]:
        """Every NIC leg mapped once, no switch port used twice, every port within the switch radix."""
        seen = set()
        dup = 0
        n_nic = 0
        lim_leaf = self.pl["leaf_down_ports"] if self.pl["tiers"] > 1 else 10 ** 9
        over = 0
        sh_out, sh_in = {}, {}
        for row in self.nic_rows():
            n_nic += 1
            if row[18]:
                # a shuffle output feeds exactly one leaf connector; an input takes exactly one NIC port
                sh_out.setdefault((row[18], row[20]), set()).add((row[11], row[12].split("/")[0], row[21]))
                sh_in.setdefault((row[18], row[19]), set()).add(
                    (row[4], row[6]) if self.sh.get("form") == "box" else (row[4], row[6], row[7]))
            key = (row[11], row[12])
            dup += key in seen
            seen.add(key)
            over += int(str(row[12]).split("/")[0]) > lim_leaf
        n_fab = 0
        fcab: Dict[str, List[set]] = {}
        for row in self.fabric_rows():
            n_fab += 1
            if row[13]:
                c = fcab.setdefault(row[13], [set(), set(), set(), set()])
                c[0].add((row[3], row[4].split("/")[0]))         # leaf connectors in
                c[1].add((row[5], row[6].split("/")[0]))         # spine connectors out
                c[2].add(row[3])
                c[3].add(row[5])
            for key in ((row[3], row[4]), (row[5], row[6])):
                dup += key in seen
                seen.add(key)
        exp = self.counts()
        # a box input is one Y cable: the same NIC port on up to 2 trays
        cap_in = 2 if self.sh and self.sh.get("form") == "box" else 1
        bad_sh = sum(len(v) != 1 for v in sh_out.values()) + sum(not 1 <= len(v) <= cap_in for v in sh_in.values())
        if self.fsh:
            kk = self.fsh["k"]
            # a cable: at most k leaf ports in (one per leaf), exactly k spine ports out (one per spine)
            bad_sh += sum(len(c[0]) != len(c[2]) or len(c[0]) > kk or len(c[1]) != kk or len(c[3]) != kk
                          for c in fcab.values())
            bad_sh += len(fcab) != self.fsh["count"]
        n_sh = len({key[0] for key in sh_out})
        ok = dup == 0 and over == 0 and n_nic == exp["nic_leaf"] and n_fab == exp["fabric"] and bad_sh == 0 and \
            (not self.sh or n_sh == self.sh["count"])
        return {"ok": ok, "nic_rows": n_nic, "fabric_rows": n_fab, "duplicate_ports": dup,
                "leaf_ports_over_radix": over, "shuffles": n_sh, "shuffle_errors": bad_sh, "expected": exp}


def to_csv(cols: List[str], rows: Iterator[List[Any]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


def preview(d: Dict[str, Any], limit: int = 200) -> Dict[str, Any]:
    pm = BackendPortMap(d)
    nic, fab = [], []
    nic_cols, fab_cols = list(NIC_COLS), list(FAB_COLS)
    if d.get("layout") and "options" in d["layout"]:
        from .layout import Layout, nic_rows_with_lengths, fabric_rows_with_lengths, NIC_LEN_COLS, FAB_LEN_COLS
        lay = Layout(d)
        nic_it, fab_it = nic_rows_with_lengths(lay, su=1), fabric_rows_with_lengths(lay, su=1)
        nic_cols += NIC_LEN_COLS
        fab_cols += FAB_LEN_COLS
    else:
        nic_it, fab_it = pm.nic_rows(su=1), pm.fabric_rows(su=1)
    for r in nic_it:
        nic.append(r)
        if len(nic) >= limit:
            break
    for r in fab_it:
        fab.append(r)
        if len(fab) >= limit:
            break
    return {"nic_cols": nic_cols, "fabric_cols": fab_cols, "nic": nic, "fabric": fab, "counts": pm.counts()}
