import glob
import os
import sys
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from aifabric import run_design  # noqa: E402
from aifabric.catalog import Catalog  # noqa: E402
from aifabric.export.report import bom_csv, to_markdown  # noqa: E402
from aifabric.export.svg import all_svgs  # noqa: E402
from aifabric.export.xlsx import to_xlsx  # noqa: E402


# front-end topology tests keep the original fixed 8 storage nodes (one storage leaf pair)
FIXED8 = {"sizing": "fixed", "nodes": 8}


def design(**kw):
    d = run_design(kw)
    assert d["ok"], d.get("error")
    return d


def bom_qty(d, part):
    return sum(c["qty"] for c in d["bom"]["consolidated"] if c["part"] == part)


class BackendSizing(unittest.TestCase):
    def test_h100_1k_two_tier_rail_optimized(self):
        d = design(cluster={"platform": "hgx-h100", "gpus": 1024})
        pl = d["networks"]["backend"]["plane"]
        # TH5 64x800G as 2x400G: 32 down ports -> 64 nodes per SU, 8 rails
        self.assertEqual((pl["tiers"], pl["leaves"], pl["spines"]), (2, 16, 8))
        self.assertEqual(pl["su_nodes"], 64)
        self.assertEqual(pl["achieved_oversub"], 1.0)
        # one 400G optic per NIC, leaf side twin-port 800G optics
        self.assertEqual(bom_qty(d, "OSFP 400G DR4 SMF (flat-top)"), 1024)
        self.assertTrue(all(c["ok"] for c in d["checks"]), d["checks"])

    def test_helios_vulcano_needs_th6(self):
        # Vulcano 800G = 4 x 200G lanes: default is TH6 SSE-T8264S; SSE-T8264C also fits; TH5 is flagged
        d = design(cluster={"platform": "mi450-helios", "racks": 8}, backend={"planes": 2})
        pl = d["networks"]["backend"]["plane"]
        self.assertEqual(pl["leaf_model"], "SSE-T8264S")
        self.assertEqual(pl["endpoints"], 576)          # 2 x 400G multiplane: every NIC in every plane
        self.assertTrue(d["summary"]["checks_passed"], d["checks"])
        cpo = design(cluster={"platform": "mi450-helios", "racks": 8},
                     backend={"leaf": "SSE-T8264C", "spine": "SSE-T8264C"})
        self.assertTrue(cpo["summary"]["checks_passed"], cpo["checks"])
        th5 = design(cluster={"platform": "mi450-helios", "racks": 8},
                     backend={"leaf": "SSE-T8164", "spine": "SSE-T8164"})
        self.assertFalse(th5["summary"]["checks_passed"])

    def test_clos_math_non_rail(self):
        # 72 B300 nodes x 8 NICs, 2 x 400G planes on TH5: 576 x 400G per plane, 64 downlinks per leaf
        # -> 9 leaves per plane, spine count divides the 32 x 800G uplinks evenly
        d = design(cluster={"platform": "hgx-b300", "gpus": 576},
                   backend={"planes": 2, "rail_optimized": False, "uplink_speed": "native"})
        pl = d["networks"]["backend"]["plane"]
        self.assertEqual((pl["endpoints"], pl["leaves"]), (576, 9))
        self.assertEqual(32 % pl["spines"], 0)

    def test_single_switch_plane_only_without_rail_optimization(self):
        d = design(cluster={"platform": "hgx-h100", "gpus": 128}, backend={"rail_optimized": False})
        pl = d["networks"]["backend"]["plane"]
        self.assertEqual((pl["tiers"], pl["leaves"], pl["spines"]), (1, 1, 0))

    def test_rails_never_converged_small_cluster(self):
        # 16 H100 nodes would fit one switch, but each of the 8 rails still gets its own leaf
        d = design(cluster={"platform": "hgx-h100", "gpus": 128})
        pl = d["networks"]["backend"]["plane"]
        self.assertEqual((pl["tiers"], pl["leaves"], pl["rails_per_leaf"]), (2, 8, 1))
        self.assertTrue(pl["spines"] > 0)
        self.assertEqual(pl["leaf_down_links"], [16] * 8)
        self.assertTrue(all(c["ok"] for c in d["checks"]))

    def test_helios_frontend_dual_homed_salina(self):
        d = design(cluster={"platform": "mi450-helios", "racks": 14}, backend={"planes": 4})
        fe = d["networks"]["frontend"]
        self.assertIn("port 1 -> leaf A, port 2 -> leaf B", fe["dual_homing"])
        self.assertEqual(fe["leaf_groups"]["group_size"], 2)
        self.assertTrue(all(c["ok"] for c in d["checks"]))

    def test_helios_frontend_per_su_for_7_and_14_rack_su(self):
        for planes, su_racks in ((4, 7), (8, 14)):
            d = design(cluster={"platform": "mi450-helios", "racks": 140}, backend={"planes": planes})
            fe = d["networks"]["frontend"]
            self.assertEqual(d["networks"]["backend"]["su_racks"], su_racks)
            self.assertEqual(fe["leaf_scope"], "su")
            # 126 / 252 trays per SU spread evenly: 63 trays per leaf pair (Supermicro deck: 63 down per leaf)
            self.assertEqual({g["nodes"] for g in fe["leaf_groups"]["groups"]}, {63})
            self.assertEqual(fe["leaves"], 80)

    def test_helios_frontend_fills_ports_for_3_rack_su(self):
        # port optimized (leaf_scope cluster): leaf ports filled across the cluster, SUs ignored
        d = design(cluster={"platform": "mi450-helios", "racks": 8}, backend={"planes": 2},
                   frontend={"leaf_scope": "cluster"})
        fe = d["networks"]["frontend"]
        self.assertEqual(d["networks"]["backend"]["su_racks"], 3)
        self.assertEqual(fe["leaf_scope"], "cluster")
        gs = fe["leaf_groups"]["groups"]
        cap = fe["leaf_groups"]["nodes_per_group_max"]
        self.assertEqual([g["nodes"] for g in gs], [cap, cap, 144 - 2 * cap])     # filled in order
        self.assertEqual(sum(g["nodes"] for g in gs), 144)
        svg = all_svgs(d)["frontend"]
        self.assertIn("R001", svg)
        self.assertIn("Leaf B", svg)

    def test_helios_small_cluster_one_leaf_per_rail(self):
        # 2 Helios racks, 4 planes: 36 trays per rail per plane fit one leaf, still 4 rail leaves per plane
        d = design(cluster={"platform": "mi450-helios", "racks": 2}, backend={"planes": 4})
        be = d["networks"]["backend"]
        pl = be["plane"]
        self.assertEqual((pl["leaves"], pl["rails_per_leaf"], be["rack_rail_plane_links"]), (4, 1, 18))
        self.assertEqual(pl["leaf_down_links"], [36] * 4)
        self.assertTrue(all(c["ok"] for c in d["checks"]))
        # port map: no leaf carries legs of two rails
        from aifabric.portmap import BackendPortMap, NIC_COLS
        ri, li = NIC_COLS.index("rail"), NIC_COLS.index("leaf")
        rails_on_leaf = {}
        for row in BackendPortMap(d).nic_rows():
            rails_on_leaf.setdefault(row[li], set()).add(row[ri])
        self.assertEqual(len(rails_on_leaf), 16)                    # 4 rails x 4 planes
        self.assertTrue(all(len(v) == 1 for v in rails_on_leaf.values()))

    def test_single_rack_scale_rack_has_no_backend(self):
        # one rack of a rack-scale system: all 72 GPUs share the scale-up domain -> no back-end leaves or spines
        for plat in ("mi450-helios", "gb300-nvl72", "vr-nvl144"):
            d = design(cluster={"platform": plat, "racks": 1})
            be = d["networks"]["backend"]
            self.assertEqual((be["enabled"], be.get("skipped")), (False, "single_rack"))
            self.assertTrue(d["assumptions"][0].startswith("Back-end (scale-out) fabric not built"))
            self.assertFalse(any(l.get("network") == "backend" for l in d["bom"]["lines"]))
            self.assertTrue(all(c["ok"] for c in d["checks"]))
        # two racks do get a back-end; 8-GPU servers in one rack still need one between servers
        self.assertTrue(design(cluster={"platform": "mi450-helios", "racks": 2})["networks"]["backend"]["enabled"])
        self.assertTrue(design(cluster={"platform": "hgx-h100", "gpus": 32})["networks"]["backend"]["enabled"])

    def test_8032_front_end_for_small_clusters(self):
        # SSE-T8032 (alias SSE-8032S): 100G SerDes, OSFP 800G breaks out 2x400G / 4x200G -> BF3 / Salina front-end
        for plat in ("mi450-helios", "hgx-b300", "gb300-nvl72"):
            d = design(cluster={"platform": plat, "racks": 2}, frontend={"leaf": "SSE-8032S", "spine": "SSE-8032S"})
            fe = d["networks"]["frontend"]
            self.assertEqual({s["model"] for s in fe["switches"]}, {"SSE-T8032"})
            self.assertTrue(all(c["ok"] for c in d["checks"]), [c for c in d["checks"] if not c["ok"]])
            self.assertEqual(d["bom"]["warnings"], [])

    def test_frontend_uplinks_one_to_one_per_leaf_role(self):
        # 1 Helios rack + 12 storage nodes (2 x 400G): each leaf pair gets uplinks equal to its own downlinks
        d = design(cluster={"platform": "mi450-helios", "racks": 1}, storage={"nodes": 12})
        fe = d["networks"]["frontend"]
        up = {r["role"]: (r["uplinks"], r["up_speed"]) for r in fe["leaf_uplinks"]}
        self.assertEqual(up, {"compute": (18, 400), "storage": (12, 400), "control": (2, 400), "border": (2, 400)})
        self.assertEqual((fe["spines"], fe["achieved_oversub"]), (2, 1.0))
        ls = [l for l in fe["links"] if l["tier"] == "leaf-spine"][0]
        self.assertEqual(ls["links"], 2 * (18 + 12 + 2 + 2))
        svg = all_svgs(d)["frontend"]
        for txt in ("18 x 400G per leaf \u00b7 9 to each spine", "12 x 400G per leaf \u00b7 6 per spine",
                    "18 x 400G</text>", "to A and B", "12 x 400G</text>", "4 x 200G</text>"):
            self.assertIn(txt, svg)
        # the Helios 140-rack reference front-end is unchanged: 64 spines, 64 x 400G per compute leaf
        ref = design(cluster={"platform": "mi450-helios", "racks": 140})["networks"]["frontend"]
        self.assertEqual((ref["spines"], ref["up_per_leaf"], ref["up_speed"]), (64, 64, 400))

    def test_frontend_links_at_least_400g_and_64_spines(self):
        # 128 Helios racks: whatever the front-end switches, leaf-spine links stay >= 400G and a 2-tier front-end
        # has at most 64 spines; past that it goes 3-tier (was: 128 spines at 400G, or 128 x 200G uplinks)
        for leaf, spine, scope in (("SSE-T8164", "SSE-T8164", "cluster"), ("SSE-T8196", "SSE-T8196", "su"),
                                   ("SSE-T8032", "SSE-T8164", "su")):
            fe = design(cluster={"platform": "mi450-helios", "racks": 128}, storage=FIXED8,
                        frontend={"leaf": leaf, "spine": spine, "leaf_scope": scope})["networks"]["frontend"]
            for l in fe["links"]:
                if "spine" in l["tier"]:
                    self.assertGreaterEqual(l["speed"], 400, (leaf, spine, l["tier"]))
            if fe["tiers"] == 2:
                self.assertLessEqual(fe["spines"], 64, (leaf, spine))
            else:
                self.assertLessEqual(fe["spines_per_pod"], 64)
            self.assertLessEqual(fe["achieved_oversub"], 1.0)
        # SSE-T8032 leaves (16 x 800G up) on SSE-T8164: 3-tier, 5 compute pods x 16 spines + a 1-spine services
        # pod, one plane of 64 super-spines (64 x 400G up per spine)
        d = design(cluster={"platform": "mi450-helios", "racks": 128}, storage=FIXED8,
                   frontend={"leaf": "SSE-T8032", "spine": "SSE-T8164", "leaf_scope": "su"})
        fe = d["networks"]["frontend"]
        self.assertEqual((fe["tiers"], fe["pods"], fe["spines_per_pod"], fe["spines"], fe["superspines"],
                          fe["up_per_leaf"], fe["up_speed"]), (3, 6, 16, 81, 64, 16, 800))
        for pd in fe["pod_plan"]:                                             # spine uplinks non-blocking
            self.assertGreaterEqual(pd["spine_up"] * fe["ss_speed"], pd["spine_down"] * fe["up_speed"])
        self.assertIn("1 to each pod spine", all_svgs(d)["frontend"])
        # default Helios front-end (SSE-T8164) at 128 racks stays 2-tier: 64 spines, 64 x 400G per leaf
        fe = design(cluster={"platform": "mi450-helios", "racks": 128}, storage=FIXED8)["networks"]["frontend"]
        self.assertEqual((fe["tiers"], fe["spines"], fe["up_per_leaf"], fe["up_speed"]), (2, 64, 64, 400))

    def test_frontend_224_helios_racks_three_tier_pods(self):
        # 224 Helios racks: 2 tiers would need > 64 spines, so 3-tier with fully populated pods: 4 compute pods of
        # 56 racks = 32 leaves (16 dual-homed pairs, 32 x 800G up) and 32 spines each; storage / control / border
        # leaves in a 2-spine services pod. Super-spines in 2 planes of 64: spines 1-16 of every pod + services
        # spine 1 -> plane 1, spines 17-32 + services spine 2 -> plane 2; each spine 64 x 400G up (non-blocking)
        d = design(cluster={"platform": "mi450-helios", "racks": 224}, storage=FIXED8)
        fe = d["networks"]["frontend"]
        self.assertEqual((fe["tiers"], fe["leaves"], fe["up_per_leaf"], fe["up_speed"]), (3, 128, 32, 800))
        self.assertEqual([(pd["kind"], pd["leaves"], pd["spines"]) for pd in fe["pod_plan"]],
                         [("compute", 32, 32)] * 4 + [("services", 6, 2)])
        self.assertEqual(fe["pod_plan"][-1]["roles"], {"control": 2, "storage": 2, "border": 2})
        self.assertEqual((fe["spines"], fe["superspines"], fe["ss_planes"], fe["superspines_per_plane"],
                          fe["ss_speed"]), (130, 128, 2, 64, 400))
        for pd in fe["pod_plan"]:
            self.assertGreaterEqual(pd["spine_up"] * fe["ss_speed"], pd["spine_down"] * fe["up_speed"])
        ls = {l["tier"]: (l["links"], l["speed"]) for l in fe["links"]}
        self.assertEqual(ls["leaf-spine"], (128 * 32 + 2 * (2 + 4 + 2), 800))
        self.assertEqual(ls["spine-superspine"], (130 * 64, 400))
        self.assertIn("plane 1: spines 1-16 of every compute pod + services spine 1; plane 2: spines 17-32 of "
                      "every compute pod + services spine 2", " ".join(fe["notes"]))
        svg = all_svgs(d)["frontend"]
        for txt in ("Super-spine", "x128 SSE-T8164", "2 planes x 64", "Plane 1 \u00b7 SS1\u2013SS64 \u00b7 spines 1\u201316",
                    "Plane 2 \u00b7 SS1\u2013SS64 \u00b7 spines 17\u201332", ">Compute pod 1<", "Pod spines \u00b7 32 x SSE-T8164",
                    ">Services pod 5<", "Pod spines \u00b7 2 x SSE-T8164", "control, storage, border leaf pairs", "32 x 800G per leaf \u00b7 1 to each pod spine",
                    "4 x 800G per leaf \u00b7 2 per spine",
                    # grouped by compute pod (8 x 7-rack SUs per 56-rack pod, pods 1, 2 and 4 drawn): each pod
                    # shows its first and last leaf pair, the pair count and one endpoint box
                    "SU 1\u20138 \u00b7 R001\u2013R056 \u00b7 56 racks", "16 leaf pairs (32 leaves), 2 drawn",
                    "LP01 A", "LP16 B", "LP64 B", "56 racks (R169\u2013R224)", "1 more pod"):
            self.assertIn(txt, svg)
        # leaf ports filled across the cluster: 126 leaves, the last compute pod part-filled (30 leaves)
        fe = design(cluster={"platform": "mi450-helios", "racks": 224}, storage=FIXED8,
                    frontend={"leaf_scope": "cluster"})["networks"]["frontend"]
        self.assertEqual([pd["leaves"] for pd in fe["pod_plan"]], [32, 32, 32, 30, 6])
        self.assertEqual((fe["spines"], fe["superspines"]), (130, 128))

    def test_summary_breakdown_by_role(self):
        # summary: switches per network and role, optics and cables per link tier; they add up to the totals
        for cfg in ({"cluster": {"platform": "mi450-helios", "racks": 224}, "storage": {"mode": "dedicated"}},
                    {"cluster": {"platform": "hgx-b300", "gpus": 1024}, "growth": {"phases": [{"racks": 4}], "view": "1"}}):
            d = design(**cfg)
            s, br = d["summary"], d["summary"]["by_role"]
            self.assertEqual(sum(r["switches_total"] for r in br["rows"]), s["switch_count"])
            self.assertEqual(sum(r["optics_total"] for r in br["rows"]) + br["spares"]["optics"], s["optics_total"])
            self.assertEqual(sum(r["cables_total"] for r in br["rows"]) + br["spares"]["cables"], s["cables_total"])
        d = design(cluster={"platform": "mi450-helios", "racks": 224}, storage=FIXED8)
        rows = {r["network"]: r for r in d["summary"]["by_role"]["rows"]}
        be = {x["role"]: x["qty"] for x in rows["backend"]["switches"]}
        fe = {x["role"]: x["qty"] for x in rows["frontend"]["switches"]}
        self.assertEqual((be["Leaf \u2014 SSE-T8264S"], be["Spine \u2014 SSE-T8264S"]), (512, 256))   # 4 planes x (128, 64)
        self.assertEqual((fe["Leaf \u2014 SSE-T8164"], fe["Spine \u2014 SSE-T8164"], fe["Super-spine \u2014 SSE-T8164"]),
                         (128, 130, 128))
        self.assertIn("Access (network racks) \u2014 SSE-G3850", [x["role"] for x in rows["oob"]["switches"]])
        self.assertIn("Spine \u2013 super-spine", [x["role"] for x in rows["frontend"]["optics"]])
        self.assertIn("oob", rows)
        self.assertIn("Switches by role", to_markdown(d))

    def test_frontend_rejects_200g_lane_switches(self):
        # Helios and Vera Rubin front-end NICs run 100G SerDes lanes: SSE-T8264S/C (200G lanes) cannot be a
        # front-end or storage leaf or spine, and the web UI does not offer them there
        for plat in ("mi450-helios", "vr-nvl144"):
            for fe in ({"leaf": "SSE-T8264S", "spine": "SSE-T8264S"}, {"leaf": "SSE-T8164", "spine": "SSE-T8264S"},
                       {"leaf": "SSE-T8264C", "spine": "SSE-T8164"}):
                r = run_design({"cluster": {"platform": plat, "racks": 4}, "frontend": fe})
                self.assertFalse(r["ok"], (plat, fe))
                self.assertIn("SerDes lanes", r["error"])
        r = run_design({"cluster": {"platform": "mi450-helios", "racks": 4},
                        "storage": {"mode": "dedicated", "spine": "SSE-T8264S"}})
        self.assertFalse(r["ok"])
        cat = Catalog()
        for m in ("SSE-T8264S", "SSE-T8264C"):
            self.assertFalse({"fe-leaf", "fe-spine", "storage-leaf", "storage-spine"} & set(cat.switch(m).roles), m)

    def test_part_filled_leaf_uplinks_match_load(self):
        # 2 Helios racks, 2 planes: 36 x 800G down per leaf -> 18 x 1.6T up (1:1), not the whole 32-port group
        d = design(cluster={"platform": "mi450-helios", "racks": 2}, backend={"planes": 2})
        pl = d["networks"]["backend"]["plane"]
        self.assertEqual(pl["leaf_down_links"], [36] * 4)
        self.assertEqual((pl["up_per_leaf"], pl["up_speed"], pl["spines"], pl["links_per_leaf_spine"]),
                         (18, 1600, 2, 9))
        self.assertEqual(pl["achieved_oversub"], 1.0)
        ls = [l for l in pl["links"] if l["tier"] == "leaf-spine"][0]
        self.assertEqual(ls["a_total"], 4 * 18 * 2)                 # 4 leaves x 18 uplinks x 2 planes
        # a leaf its SU fills keeps the whole uplink group for scale: 140 racks, 4 planes, 126 x 400G down ->
        # 64 x 800G up, 64 spines per plane (Supermicro reference, 320 leaves + 256 spines)
        full = design(cluster={"platform": "mi450-helios", "racks": 140}, backend={"planes": 4})["networks"]["backend"]
        self.assertEqual((full["plane"]["up_per_leaf"], full["plane"]["up_speed"], full["plane"]["spines"]), (64, 800, 64))
        self.assertEqual((full["plane"]["leaves"] * 4, full["plane"]["spines"] * 4), (320, 256))
        # GB200 NVL72, 128 racks: 3-rack SU uses 54 of 64 leaf ports (< 95%) -> still 1:1, also at 3 tiers
        gb = design(cluster={"platform": "gb200-nvl72", "racks": 128})["networks"]["backend"]["plane"]
        self.assertEqual((gb["tiers"], gb["up_per_leaf"] * gb["up_speed"], gb["achieved_oversub"]), (3, 54 * 400, 1.0))

    def test_three_tier(self):
        d = design(cluster={"platform": "hgx-h100", "gpus": 16384})
        pl = d["networks"]["backend"]["plane"]
        self.assertEqual(pl["tiers"], 3)
        self.assertTrue(all(c["ok"] for c in d["checks"]))

    def test_th6_halves_leaf_count(self):
        th5 = design(cluster={"platform": "gb300-nvl72", "racks": 112},
                     backend={"leaf": "SSE-T8164", "spine": "SSE-T8164"})
        th6 = design(cluster={"platform": "gb300-nvl72", "racks": 112},
                     backend={"leaf": "SSE-T8264", "spine": "SSE-T8264"})
        total = lambda d: d["networks"]["backend"]["plane"]["leaves"] * d["networks"]["backend"]["planes"]
        self.assertEqual(total(th6) * 2, total(th5))

    def test_cx8_is_100g_lanes_th5_ok_th6s_flagged(self):
        # ConnectX-8 800G = 8 x 100G lanes: fine on TH5 (SSE-T8164); both TH6 boxes run 200G lanes
        # (SSE-T8264S pluggable, SSE-T8264C CPO), so both are flagged
        th5 = design(cluster={"platform": "hgx-b300", "gpus": 1024})
        self.assertTrue(th5["summary"]["checks_passed"], th5["checks"])
        self.assertEqual(th5["networks"]["backend"]["plane"]["leaf_model"], "SSE-T8164")
        th6s = design(cluster={"platform": "hgx-b300", "gpus": 1024},
                      backend={"leaf": "SSE-T8264S", "spine": "SSE-T8264S"})
        self.assertFalse(th6s["summary"]["checks_passed"])
        cpo = design(cluster={"platform": "gb300-nvl72", "racks": 16},
                     backend={"leaf": "SSE-T8264C", "spine": "SSE-T8264C"})
        self.assertFalse(cpo["summary"]["checks_passed"])

    def test_old_t8264_name_is_alias(self):
        d = design(cluster={"platform": "vr-nvl144", "racks": 8}, backend={"leaf": "SSE-T8264", "spine": "SSE-T8264"})
        self.assertEqual(d["networks"]["backend"]["plane"]["leaf_model"], "SSE-T8264S")

    def test_uneven_planes_rejected(self):
        d = run_design({"cluster": {"platform": "mi355x", "gpus": 1024}, "backend": {"planes": 3}})
        self.assertFalse(d["ok"])
        self.assertIn("planes", d["error"])

    def test_multi_plane(self):
        d = design(cluster={"platform": "mi450-helios", "racks": 8, "overrides": {"backend_nic": {"count": 8}}},
                   backend={"planes": 2, "leaf": "SSE-T8264", "spine": "SSE-T8264"})
        be = d["networks"]["backend"]
        self.assertEqual(be["endpoints_per_plane"] * 2, be["endpoints_total"])


class OtherNetworks(unittest.TestCase):
    def test_frontend_dual_homed_even_leaves(self):
        d = design(cluster={"platform": "mi355x", "gpus": 2048})
        fe = d["networks"]["frontend"]
        self.assertEqual(fe["leaves"] % 2, 0)
        self.assertEqual(fe["up_per_leaf"] % max(fe["spines"], 1), 0)

    def test_dedicated_storage(self):
        d = design(cluster={"platform": "hgx-h100", "gpus": 1024},
                   storage={"mode": "dedicated", "nodes": 40})
        st = d["networks"]["storage"]
        self.assertEqual(st["mode"], "dedicated")
        self.assertGreaterEqual(st["leaves"], 2)

    def test_oob_covers_all_ports(self):
        d = design(cluster={"platform": "gb200-nvl72", "racks": 4}, oob={"scheme": "flat"})
        o = d["networks"]["oob"]
        self.assertGreaterEqual(o["leaves"] * 44, o["ports"])
        self.assertEqual(bom_qty(d, "Cat6A RJ45 patch cord"), o["ports"])

    def test_oob_tiered_default_for_every_platform(self):
        # rack-scale: rack-integrated OOB switch; servers: one SSE-G3850 per compute rack; all dual-homed 2 x 100G
        for plat, kw, integrated in (("gb300-nvl72", {"racks": 16}, True), ("gb200-nvl72", {"racks": 4}, True),
                                     ("vr-nvl144", {"racks": 8}, True), ("hgx-h100", {"gpus": 1024}, False),
                                     ("mi355x", {"gpus": 512}, False)):
            d = design(cluster=dict(platform=plat, **kw))
            o = d["networks"]["oob"]
            self.assertEqual(o["scheme"], "tiered", plat)
            self.assertEqual(o["compute_uplinks"], "2 x 100G", plat)
            self.assertEqual(o["compute_access_supplied"], integrated, plat)
            self.assertEqual(o["compute_access_model"] == "SSE-G3850", not integrated, plat)
            racks = d["cluster"]["racks"]
            self.assertEqual(o["compute_access"], racks, plat)
            al = [l for l in o["links"] if l["tier"] == "access-agg"][0]
            self.assertEqual(al["links"] * al["multiplier"], 2 * racks, plat)
            self.assertTrue(any(l["tier"] == "mclag-peer" for l in o["links"]), plat)
            self.assertTrue(d["summary"]["checks_passed"], [c for c in d["checks"] if not c["ok"]])
            if not integrated:                           # BMC cabling to the in-rack G3850 is in the BOM
                self.assertIn(racks * o["per_rack_ports"],
                              [l["links"] for l in o["links"] if l["tier"] == "device-leaf"])

    def test_oob_distribution_tier_for_large_clusters(self):
        d = design(cluster={"platform": "vr-nvl144", "racks": 512})
        o = d["networks"]["oob"]
        self.assertGreater(o["compute_aggs"] + o["network_aggs"], o["core_ports"])
        self.assertGreater(o["dists"], 0)
        self.assertEqual(o["dists"] % 2, 0)
        tiers = {l["tier"] for l in o["links"]}
        self.assertTrue({"agg-dist", "dist-core"} <= tiers)
        self.assertNotIn("agg-core", tiers)
        self.assertTrue(d["summary"]["checks_passed"], [c for c in d["checks"] if not c["ok"]])


class Exports(unittest.TestCase):
    def test_examples_and_exports(self):
        for f in glob.glob(os.path.join(ROOT, "examples", "*.yaml")):
            with open(f) as fh:
                d = run_design(yaml.safe_load(fh))
            self.assertTrue(d["ok"], f)
            self.assertTrue(to_xlsx(d)[:2] == b"PK")
            self.assertIn("Bill of materials", to_markdown(d))
            self.assertIn("Part", bom_csv(d))
            self.assertIn("backend", all_svgs(d))

    def test_no_invented_prices(self):
        d = design(cluster={"platform": "hgx-h100", "gpus": 256})
        self.assertTrue(all(c["unit_price"] is None for c in d["bom"]["consolidated"]))



class VeraRubinNic(unittest.TestCase):
    def test_two_cx9_per_gpu_on_one_cage(self):
        from aifabric.export.svg import all_svgs
        from aifabric.portmap import nic_slot
        for plat, size, gpn in (("vr-nvl144", {"racks": 16}, 4), ("hgx-rubin", {"gpus": 1024}, 8)):
            for planes in (2, 4, 8):
                self._check(plat, size, gpn, planes, all_svgs, nic_slot)

    def _check(self, plat, size, gpn, planes, all_svgs, nic_slot):
        n = 2 * gpn
        d = run_design({"cluster": dict(platform=plat, **size), "backend": {"planes": planes}})
        be = d["networks"]["backend"]
        assert d["ok"] and be["nic_groups"] == 2
        assert be["nic_desc"].startswith(
            "%d x ConnectX-9 SuperNIC 800G (2 per GPU, both on the GPU's 1.6T OSFP" % n)
        slots = [nic_slot(i, be["nic"], gpn, 2) for i in range(n)]
        for g in range(gpn):            # GPU g: NIC 2g -> group 1, NIC 2g+1 -> group 2, both in OSFP g, rail g
            a, b = slots[2 * g], slots[2 * g + 1]
            assert (a["gpu"], a["cage"], a["group"], a["rail"]) == (g, g, 0, g)
            assert (b["gpu"], b["cage"], b["group"], b["rail"]) == (g, g, 1, g)
        svg = all_svgs(d)["backend"]
        last = "NIC%d -> OSFP%d/2" % (n, gpn)
        assert last in svg or last.replace(">", "&gt;") in svg
        assert "ConnectX-9 #" not in svg


class GB300Nic(unittest.TestCase):
    def test_one_cx8_per_gpu_two_ports(self):
        from aifabric.export.svg import all_svgs
        for planes in (2, 4):
            cfg = yaml.safe_load(open(os.path.join(ROOT, "examples", "gb300-nvl72-16rack.yaml")))
            cfg["backend"]["planes"] = planes
            d = run_design(cfg)
            be = d["networks"]["backend"]
            assert be["nic"]["ports_per_nic"] == 2
            assert be["nic_desc"].startswith("4 x ConnectX-8 SuperNIC (1 per GPU, 2 x 400G ports each)")
            svg = all_svgs(d)["backend"]
            assert "ConnectX-8 #4" in svg and "ConnectX-8 #5" not in svg
            assert svg.count(">Port 1 ") == 4 and svg.count(">Port 2 ") == 4
            assert "NIC8" not in svg



class PartNumbers(unittest.TestCase):
    def test_user_transceiver_part_numbers(self):
        d = design(cluster={"platform": "mi450-helios", "racks": 140})
        parts = {c["part"]: c for c in d["bom"]["consolidated"] if c["section"] == "Optics"}
        for sku in ("TRX-CTPRD82D4C-S1-11", "TRX-1128-DR8C-PL", "TRX-1105-DR4-R", "TRX-1107-DR8-R"):
            self.assertIn(sku, parts)
        self.assertEqual(parts["TRX-CTPRD82D4C-S1-11"]["qty"], 140 * 18 * 4)      # one per tray 1.6T cage
        self.assertGreaterEqual(parts["TRX-1105-DR4-R"]["qty"], 140 * 18 * 2)   # Salina 2 x 400G per tray (+ storage)
        self.assertEqual(d["networks"]["frontend"]["links"][0]["a"]["cage"], "QSFP112")
        from aifabric.portmap import BackendPortMap
        row = next(BackendPortMap(d).nic_rows(su=1))
        self.assertIn("TRX-CTPRD82D4C-S1-11", row)


class DataHalls(unittest.TestCase):
    def test_halls_keep_the_network_and_split_the_layout(self):
        one = design(cluster={"platform": "mi450-helios", "racks": 336})
        three = design(cluster={"platform": "mi450-helios", "racks": 336}, layout={"halls": 3})
        sw = lambda d: sorted((s["role"], s["model"], s["qty"]) for n in d["networks"].values()
                              for s in n.get("switches", []))
        self.assertEqual(sw(one), sw(three))                              # logical design unchanged
        lo = three["layout"]
        self.assertEqual(lo["halls"], 3)
        self.assertEqual([h["sus"] for h in lo["hall_list"]],
                         [list(range(1, 9)), list(range(9, 17)), list(range(17, 25))])   # whole rail pods per hall
        self.assertEqual(lo["network_racks"], one["layout"]["network_racks"])
        from collections import Counter
        be = Counter(r["hall"] for r in lo["racks"] if r["kind"] == "be-spine")
        self.assertEqual(sorted(be.values()), [10, 11, 11])               # E/W spine racks shared out
        svc = Counter(r["hall"] for r in lo["racks"] if r["kind"] in ("svc-leaf", "storage", "control", "oob"))
        self.assertEqual(sorted(svc.values()), [1, 1, 2])                 # service pod racks shared out too
        tot = Counter(r["hall"] for r in lo["racks"]) + Counter(r["hall"] for r in lo["compute_rack_positions"])
        self.assertLessEqual(max(tot.values()) - min(tot.values()), 2)     # halls balanced

        ls = lo["cable_lengths"]["leaf-spine"]
        self.assertGreater(ls.get("200", 0), 0)                           # cross-hall links: longest length
        self.assertEqual(sum(ls.values()), sum(one["layout"]["cable_lengths"]["leaf-spine"].values()))
        self.assertEqual(one["layout"]["halls"], 1)
        self.assertNotIn("200", one["layout"]["cable_lengths"]["leaf-spine"])

    def test_network_racks_in_every_row(self):
        d = design(cluster={"platform": "mi450-helios", "racks": 336}, layout={"max_compute_racks_per_row": 7})
        rows = [r for r in d["layout"]["rows"] if r["kind"] == "compute"]
        self.assertEqual(len(rows), 48)                                   # 14-rack rail pod -> 2 rows of 7
        self.assertTrue(all(r["compute_racks"] == 7 and r["network_racks"] == 2 for r in rows))
        cpo = design(cluster={"platform": "mi450-helios", "racks": 336},
                     backend={"leaf": "SSE-T8264C", "spine": "SSE-T8264C"}, layout={"max_compute_racks_per_row": 7})
        lo = cpo["layout"]
        patch = [r for r in lo["racks"] if r["kind"] == "patch"]
        self.assertEqual(len({r["row"] for r in patch}), 48)              # a shuffler rack in every row
        self.assertTrue(all(sum(1 for x in r["devices"] if x["model"].startswith("MMC-16 shuffler box")) == 8
                            for r in patch))                            # 16 boxes per rail pod, 8 per row
        old = design(cluster={"platform": "mi450-helios", "racks": 336}, layout={"max_racks_per_row": 7})
        self.assertEqual(len([r for r in old["layout"]["rows"] if r["kind"] == "compute"]), 48)   # older input


class RackBlocks(unittest.TestCase):
    def test_five_blocks_match_layout(self):
        d = design(cluster={"platform": "mi450-helios", "racks": 140})
        rb, lo = d["summary"]["rack_blocks"], d["layout"]
        self.assertEqual([b["block"] for b in rb["blocks"]],
                         ["Compute", "Rail-pod network", "E/W spine", "N/S spine", "Service aggregation"])
        self.assertEqual([b["racks"] for b in rb["blocks"]], [140, 40, 16, 4, 4])
        self.assertEqual(rb["total"], lo["compute_racks"] + lo["network_racks"] + lo["storage_racks"]
                         + lo["control_racks"])
        rp = {h["item"]: h["qty"] for h in rb["blocks"][1]["lines"][0]["holds"]}
        self.assertEqual((rp["E/W leaf \u2014 SSE-T8264S"], rp["N/S leaf \u2014 SSE-T8164"]), (320, 80))
        svc = {l["type"]: l["racks"] for l in rb["blocks"][4]["lines"]}
        self.assertEqual(svc, {"Service leaf rack": 1, "Storage node rack": 1, "Control node rack": 1,
                               "OOB rack (aggregation + core)": 1})
        from aifabric.export.xlsx import bom_summary_xlsx
        import io
        from openpyxl import load_workbook
        ws = load_workbook(io.BytesIO(bom_summary_xlsx(d))).active
        vals = [r for r in ws.iter_rows(values_only=True)]
        self.assertIn(("All blocks", "Total racks", rb["total"]), [v[:3] for v in vals])


class CablingChains(unittest.TestCase):
    def test_box_chain_and_wiring(self):
        from aifabric.cabling import cabling_plan
        d = run_design({"cluster": {"platform": "mi450-helios", "racks": 28},
                        "backend": {"leaf": "SSE-T8264C", "spine": "SSE-T8264C", "planes": 4}})
        cs = cabling_plan(d)
        nl = [c for c in cs if c["network"] == "backend" and c["tier"] == "nic-leaf"][0]
        self.assertEqual((nl["a"]["role"], nl["b"]["role"]), ("Host", "Leaf"))
        self.assertEqual([x["kind"] for x in nl["chain"]], ["cable", "shuffler", "cable"])
        sh = nl["shuffle"] if "shuffle" in nl else d["networks"]["backend"]["links"][0]["shuffle"]
        self.assertEqual((nl["shufflers"], nl["cassettes"]), (sh["boxes"], sh["count"]))
        self.assertEqual(nl["cables"], sh["nic_jumpers"] + sh["sw_jumpers"])
        w = nl["wiring"]
        self.assertEqual((len(w["ins"]), len(w["outs"])), (4, 4))
        # every output gets 8 lanes (one full MMC-16 leaf port); every input sends out all 8 of its lanes
        lanes = lambda x: int(x["label"].split(" x ")[0])
        for o in range(4):
            self.assertEqual(sum(lanes(x) for x in w["wires"] if x["b"] == o), 8)
        for i in range(4):
            self.assertEqual(sum(lanes(x) for x in w["wires"] if x["a"] == i), 8)
        # the example box is named from the port map: trays + OSFP ports in, plane / leaf / port out
        self.assertIn("SH-SU1-R1-G1-001", w["title"])
        self.assertEqual(w["ins"][2], "Y cable 3\nTray R001-T05 \u00b7 OSFP1/1 (NIC1)\nTray R001-T06 \u00b7 OSFP1/1 (NIC1)")
        self.assertEqual(w["outs"], ["Plane 1 \u00b7 Leaf P1-SU1-L1\nport 1 (MMC-16)", "Plane 1 \u00b7 Leaf P1-SU1-L1\nport 2 (MMC-16)",
                                     "Plane 2 \u00b7 Leaf P2-SU1-L1\nport 1 (MMC-16)", "Plane 2 \u00b7 Leaf P2-SU1-L1\nport 2 (MMC-16)"])
        roles = {(c["tier"], c["a"]["role"], c["b"]["role"]) for c in cs if c["network"] == "backend"}
        self.assertIn(("leaf-spine", "Leaf", "Spine"), roles)

    def test_pluggable_trunk_says_mpo12(self):
        # SSE-T8264S (pluggable OSFP1600, 2 x MPO-12 per 1.6T port): no MMC connector anywhere in the cabling cards
        import json
        from aifabric.cabling import cabling_plan
        cs = cabling_plan(run_design({"cluster": {"platform": "mi450-helios", "racks": 336}}))
        self.assertNotIn("MMC", json.dumps(cs))
        w = [c for c in cs if c["network"] == "backend" and c["tier"] == "nic-leaf"][0]["wiring"]
        self.assertEqual(w["outs"][0], "Plane 1 \u00b7 Leaf P1-SU1-L1\nport 1 (MPO-12 #1)")
        self.assertEqual(w["ins"][1], "NIC port 2\nTray R001-T02 \u00b7 OSFP1/1 (NIC1)")

    def test_fabric_shuffler_cable(self):
        from aifabric.cabling import cabling_plan
        d = run_design({"cluster": {"platform": "mi450-helios", "racks": 336},
                        "backend": {"leaf": "SSE-T8264C", "spine": "SSE-T8264C"}})
        ls = [c for c in cabling_plan(d) if c["network"] == "backend" and c["tier"] == "leaf-spine"][0]
        self.assertEqual([x["kind"] for x in ls["chain"]], ["shuffler-cable"])
        self.assertEqual((ls["shufflers"], ls["cables"]), (12288, 0))
        self.assertEqual(len(ls["wiring"]["wires"]), 4)
        self.assertEqual(ls["wiring"]["ins"], ["Plane 1 \u00b7 Leaf P1-SU1-L1\nuplink port 33",
                                               "Plane 1 \u00b7 Leaf P1-SU1-L2\nuplink port 33"])
        self.assertEqual(ls["wiring"]["outs"][1], "Plane 1 \u00b7 Spine P1-S02\nport 1")
        nl = [c for c in cabling_plan(d) if c["network"] == "backend" and c["tier"] == "nic-leaf"][0]
        self.assertEqual((nl["shufflers"], nl["cassettes"]), (384, 6144))


if __name__ == "__main__":
    unittest.main()


class Multiplane(unittest.TestCase):
    def test_b300_port_split_four_planes(self):
        d = design(cluster={"platform": "hgx-b300", "gpus": 8192},
                   backend={"planes": 4, "uplink_speed": "match", "shuffle_form": "cassette"})
        be = d["networks"]["backend"]
        # ConnectX-8 = 2 x 400G ports per GPU: 2 port groups x each port to 2 planes at 200G
        self.assertEqual((be["planes"], be["nic_groups"], be["port_split"], be["endpoint_speed"]), (4, 2, 2, 200))
        self.assertEqual(be["endpoints_per_plane"], 1024 * 8)          # every GPU in every plane
        self.assertEqual(be["plane"]["tiers"], 2)
        nic_optics = sum(l["qty"] for l in d["bom"]["lines"] if l["section"] == "Optics"
                         and l["description"].endswith("[OSFP 800G 2xDR4 SMF (flat-top)]"))
        self.assertEqual(nic_optics, 8192)                              # one TRX-1107-DR8-R per 800G NIC cage
        self.assertEqual(bom_qty(d, "Fiber shuffle cassette 2x2 (2x MPO-12 NIC side to 2x MPO-12 leaf side, SMF)"),
                         8192)                                              # 2x2 shuffles replace harnesses
        self.assertTrue(d["summary"]["checks_passed"], d["checks"])

    def test_auto_keeps_32k_b300_at_two_tiers(self):
        d = design(cluster={"platform": "hgx-b300", "gpus": 32768})
        be = d["networks"]["backend"]
        self.assertEqual(be["plane"]["tiers"], 2)
        self.assertGreater(be["planes"], 1)

    def test_128k_b300_on_th5_goes_three_tier(self):
        d = design(cluster={"platform": "hgx-b300", "gpus": 131072}, storage=FIXED8)
        be = d["networks"]["backend"]
        self.assertEqual(be["plane"]["leaf_model"], "SSE-T8164")
        self.assertEqual(be["plane"]["tiers"], 3)
        self.assertTrue(d["summary"]["checks_passed"], d["checks"])
        self.assertEqual(d["networks"]["frontend"]["tiers"], 3)       # front-end grows to 3 tiers
        th6 = {o["model"]: o for o in be["switch_options"]}
        self.assertFalse(th6["SSE-T8264C"]["compatible"])              # CX-8 100G lanes vs CPO 200G lanes

    def test_large_vera_rubin_two_tiers_on_cpo(self):
        # 448 racks: the largest Vera Rubin cluster that stays 2-tier with 8 planes of <= 64 spines
        d = design(cluster={"platform": "vr-nvl144", "racks": 448},
                   backend={"leaf": "SSE-T8264C", "spine": "SSE-T8264C"})
        be = d["networks"]["backend"]
        self.assertEqual(be["plane"]["tiers"], 2)
        self.assertGreater(be["planes"], 1)
        self.assertTrue(d["summary"]["checks_passed"], d["checks"])

    def test_helios_vera_rubin_8_planes_above_224_racks(self):
        # auto: up to 224 racks 4 planes of 64 spines; above, 8 planes (64 spines each up to 448 racks, then
        # 3-tier pods) — never 4 planes of 128 spines unless 4 planes are asked for
        for plat in ("mi450-helios", "vr-nvl144"):
            for racks, planes, tiers in ((224, 4, 2), (225, 8, 2), (448, 8, 2), (512, 8, 3)):
                be = design(cluster={"platform": plat, "racks": racks})["networks"]["backend"]
                self.assertEqual((be["planes"], be["plane"]["tiers"]), (planes, tiers), (plat, racks))
                if tiers == 2:
                    self.assertLessEqual(be["plane"]["spines"], 64, (plat, racks))
            be = design(cluster={"platform": plat, "racks": 256}, backend={"planes": 4})["networks"]["backend"]
            self.assertEqual((be["planes"], be["plane"]["tiers"], be["plane"]["spines"]), (4, 2, 128))
        be = design(cluster={"platform": "mi450-helios", "racks": 256})["networks"]["backend"]
        self.assertIn("8 planes above 224 racks", be["notes"][0])

    def test_auto_never_picks_rail_only_planes(self):
        d = design(cluster={"platform": "hgx-h100", "gpus": 1024})
        self.assertEqual(d["networks"]["backend"]["planes"], 1)

    def test_vera_rubin_on_th6s(self):
        ok = design(cluster={"platform": "vr-nvl144", "racks": 64})
        self.assertEqual(ok["networks"]["backend"]["plane"]["leaf_model"], "SSE-T8264S")
        self.assertTrue(ok["summary"]["checks_passed"], ok["checks"])
        bad = design(cluster={"platform": "vr-nvl144", "racks": 64},
                     backend={"leaf": "SSE-T8164", "spine": "SSE-T8164"})
        self.assertFalse(bad["summary"]["checks_passed"])

    def test_helios_planes_by_nic(self):
        d = design(cluster={"platform": "mi450-helios", "racks": 32, "overrides": {"backend_nic": {"count": 8}}},
                   backend={"planes": 2, "plane_mode": "nic"})
        be = d["networks"]["backend"]
        self.assertEqual(be["endpoints_per_plane"] * 2, be["endpoints_total"])
        self.assertTrue(d["summary"]["checks_passed"], d["checks"])

    def test_cpo_uses_mmc16_and_no_switch_module(self):
        d = design(cluster={"platform": "vr-nvl144", "racks": 16},
                   backend={"leaf": "SSE-T8264C", "spine": "SSE-T8264C", "planes": 2})
        self.assertTrue(d["summary"]["checks_passed"], d["checks"])
        parts = [c["part"] for c in d["bom"]["consolidated"] if "backend" in c["networks"]]
        self.assertTrue(any("MMC-16" in p for p in parts), parts)
        self.assertFalse(any(p.startswith("CPO") for p in parts))
        # 1.6T NIC split 2 x 800G: twin 2xDR4 optic (two MPO-12), one per ConnectX-9 port
        self.assertEqual(bom_qty(d, "TRX-CTPRD82D4C-S1-11"), 16 * 18 * 4)

    def test_switch_and_plane_comparisons(self):
        d = design(cluster={"platform": "gb300-nvl72", "racks": 64})
        be = d["networks"]["backend"]
        self.assertEqual([o["model"] for o in be["switch_options"]], ["SSE-T8164", "SSE-T8264S", "SSE-T8264C"])
        self.assertEqual(sum(1 for o in be["options"] if o.get("selected")), 1)


class PlaneRules(unittest.TestCase):
    def allowed(self, plat, size):
        out = {}
        for P in (1, 2, 4, 8):
            d = run_design({"cluster": dict(platform=plat, **size), "backend": {"planes": P}})
            out[P] = d["ok"]
        return out

    def test_b300_two_or_four_planes(self):
        self.assertEqual(self.allowed("hgx-b300", {"gpus": 2048}), {1: False, 2: True, 4: True, 8: False})

    def test_gb300_two_or_four_planes(self):
        self.assertEqual(self.allowed("gb300-nvl72", {"racks": 16}), {1: False, 2: True, 4: True, 8: False})

    def test_vera_rubin_two_four_eight(self):
        self.assertEqual(self.allowed("vr-nvl144", {"racks": 16}), {1: False, 2: True, 4: True, 8: True})

    def test_helios_two_four_eight(self):
        self.assertEqual(self.allowed("mi450-helios", {"racks": 16}), {1: False, 2: True, 4: True, 8: True})

    def test_helios_eight_planes_is_two_nic_groups_x_four(self):
        d = design(cluster={"platform": "mi450-helios", "racks": 28}, backend={"planes": 8})
        be = d["networks"]["backend"]
        self.assertEqual((be["nic_groups"], be["port_split"], be["endpoint_speed"]), (2, 4, 200))
        self.assertEqual(be["plane_mode"], "hybrid")
        self.assertTrue(d["summary"]["checks_passed"], d["checks"])

    def test_helios_three_vulcano_per_gpu_three_six_twelve(self):
        h12 = {"racks": 16, "overrides": {"backend_nic": {"count": 12}}}
        ok = {}
        for P in (2, 3, 4, 6, 8, 12):
            ok[P] = run_design({"cluster": dict(platform="mi450-helios", **h12), "backend": {"planes": P}})["ok"]
        self.assertEqual(ok, {2: False, 3: True, 4: False, 6: True, 8: False, 12: True})
        for P in (3, 6, 12):                                 # the 2-NIC build keeps 2 / 4 / 8 only
            self.assertFalse(run_design({"cluster": {"platform": "mi450-helios", "racks": 16},
                                         "backend": {"planes": P}})["ok"])
        ref = design(cluster={"platform": "mi450-helios", "racks": 140}, backend={"planes": 4})["networks"]["backend"]
        for P, split, speed, su in ((3, 1, 800, 3), (6, 2, 400, 7), (12, 4, 200, 14)):
            d = design(cluster=dict(platform="mi450-helios", racks=140, overrides={"backend_nic": {"count": 12}}),
                       backend={"planes": P})
            be = d["networks"]["backend"]
            self.assertEqual((be["nic_groups"], be["port_split"], be["endpoint_speed"], be["su_racks"]),
                             (3, split, speed, su))
            self.assertEqual(be["rails_per_plane"], 4)          # still one rail per GPU position
            self.assertEqual(be["rack_rail_plane_links"], 18)
            self.assertTrue(d["summary"]["checks_passed"], d["checks"])
            if P == 6:                                          # 1.5 x the 4-plane reference (320 leaves + 256 spines)
                self.assertEqual((be["plane"]["leaves"] * 6, be["plane"]["spines"] * 6),
                                 (ref["plane"]["leaves"] * 6, ref["plane"]["spines"] * 6))
                self.assertEqual(ref["plane"]["leaves"] * 4, 320)

    def test_helios_three_vulcano_cage_wiring(self):
        from aifabric.portmap import nic_slot
        nic = {"count": 12, "ports_per_cage": 2, "cage_map": "paired"}
        got = [(s["cage"], s["gpu"], s["group"]) for s in (nic_slot(i, nic, 4, 3) for i in range(12))]
        self.assertEqual(got, [(0, 0, 0), (0, 1, 0), (1, 0, 1), (1, 1, 1), (2, 0, 2), (2, 1, 2),
                               (3, 2, 0), (3, 3, 0), (4, 2, 1), (4, 3, 1), (5, 2, 2), (5, 3, 2)])

    def test_one_vulcano_per_gpu_cannot_reach_eight_planes(self):
        d = run_design({"cluster": {"platform": "mi450-helios", "racks": 16,
                                    "overrides": {"backend_nic": {"count": 4}}}, "backend": {"planes": 8}})
        self.assertFalse(d["ok"])                           # 1 port per GPU x max 4 legs per port < 8 planes


class ScalableUnits(unittest.TestCase):
    # SU capacity tests use >= 96 racks: below that a 72-GPU rack defaults to a 3-rack SU
    def su(self, plat, racks, planes, **be):
        be.update({"planes": planes})
        d = design(cluster={"platform": plat, "racks": racks}, backend=be)
        return d["networks"]["backend"]

    def test_vera_rubin_8_planes_su_is_14_racks(self):
        be = self.su("vr-nvl144", 112, 8)
        self.assertEqual((be["su_nodes"], be["su_racks"]), (252, 14))     # 256 leaf ports -> 14 x 18 trays
        self.assertEqual(be["plane"]["num_su"], 8)

    def test_72_gpu_racks_below_96_default_to_3_rack_su(self):
        # 3-rack SU at 2 planes only; more planes = slower legs, so the SU grows to fill the leaf with whole racks
        for plat in ("mi450-helios", "vr-nvl144", "gb300-nvl72"):
            for planes, racks in ((2, 3), (4, 7), (8, 14)) if plat != "gb300-nvl72" else ((2, 3), (4, 7)):
                for size in (15, 56):
                    self.assertEqual(self.su(plat, size, planes)["su_racks"], racks, (plat, size, planes))
        self.assertEqual(self.su("mi450-helios", 95, 2)["su_racks"], 3)
        self.assertEqual(self.su("mi450-helios", 96, 4)["su_racks"], 7)          # 96 racks and up: fill the leaf
        self.assertEqual(self.su("mi450-helios", 56, 2)["plane"]["num_su"], 19)
        self.assertEqual(self.su("mi450-helios", 56, 4)["plane"]["num_su"], 8)
        d = design(cluster={"platform": "mi450-helios", "racks": 56}, backend={"planes": 4}, su={"racks_per_su": 7})
        self.assertEqual(d["networks"]["backend"]["su_racks"], 7)               # an explicit size still wins
        # 25 Helios racks: auto picks 2 planes (3-rack SU fills a 64 x 800G leaf), uplinks 1:1
        d = design(cluster={"platform": "mi450-helios", "racks": 25})
        be = d["networks"]["backend"]
        self.assertEqual((be["planes"], be["su_racks"]), (2, 3))
        self.assertEqual((be["plane"]["up_per_leaf"] * be["plane"]["up_speed"],
                          max(be["plane"]["leaf_down_links"]) * be["endpoint_speed"]), (54 * 800, 54 * 800))

    def test_helios_su_matches_vera_rubin(self):
        # 2 Vulcano per GPU always in 2 plane groups: 2 / 4 / 8 planes -> 800G / 400G / 200G per plane
        for planes, racks, speed in ((2, 3, 800), (4, 7, 400), (8, 14, 200)):
            h = self.su("mi450-helios", 112, planes)
            v = self.su("vr-nvl144", 112, planes)
            self.assertEqual((h["su_racks"], h["endpoint_speed"], h["nic_groups"]), (racks, speed, 2))
            self.assertEqual(h["su_racks"], v["su_racks"])

    def test_gb300_su_whole_racks(self):
        self.assertEqual(self.su("gb300-nvl72", 112, 2)["su_racks"], 3)    # 64 ports -> 3 racks
        self.assertEqual(self.su("gb300-nvl72", 112, 4)["su_racks"], 7)    # 128 ports -> 7 racks

    def test_node_alignment_and_forced_size(self):
        d = design(cluster={"platform": "vr-nvl144", "racks": 112}, backend={"planes": 8}, su={"align": "node"})
        self.assertEqual(d["networks"]["backend"]["su_nodes"], 256)
        d = design(cluster={"platform": "vr-nvl144", "racks": 56}, backend={"planes": 8}, su={"racks_per_su": 7})
        self.assertEqual(d["networks"]["backend"]["su_racks"], 7)
        bad = run_design({"cluster": {"platform": "vr-nvl144", "racks": 56}, "backend": {"planes": 8},
                          "su": {"racks_per_su": 15}})
        self.assertFalse(bad["ok"])


class Growth(unittest.TestCase):
    def plan(self, **growth):
        # 14-rack SUs pinned (below 96 racks a 72-GPU rack defaults to 3-rack SUs)
        return design(cluster={"platform": "vr-nvl144", "racks": 56}, backend={"planes": 8}, su={"racks_per_su": 14},
                      growth=growth)

    def test_default_is_one_full_build_phase(self):
        d = design(cluster={"platform": "hgx-h100", "gpus": 1024})
        self.assertEqual([p["name"] for p in d["growth"]["phases"]], ["Full build"])

    def test_phases_add_up_and_spines_are_day1(self):
        d = self.plan(initial_sus=1, step_sus=1)
        g = d["growth"]
        self.assertEqual(g["su"]["num_su"], 4)
        self.assertEqual([p["sus_added"] for p in g["phases"]], [1, 1, 1, 1])
        self.assertTrue(all(c["ok"] for c in d["checks"] if "Growth" in c["check"]))
        spines = 8 * d["networks"]["backend"]["plane"]["spines"]
        leaves_su = 8 * d["networks"]["backend"]["rails_per_plane"]          # 8 planes x 4 rails
        day1 = g["phases"][0]["switches_added"]["SSE-T8264S"]
        self.assertEqual(day1, spines + leaves_su)
        self.assertEqual(g["phases"][1]["switches_added"]["SSE-T8264S"], leaves_su)
        self.assertEqual(g["phases"][-1]["gpus_cum"], 56 * 72)

    def test_phase_in_racks_and_remainder(self):
        g = self.plan(phases=[{"name": "Day-1", "racks": 14}])["growth"]
        self.assertEqual([p["sus_added"] for p in g["phases"]], [1, 3])
        self.assertEqual(g["phases"][1]["name"], "Remaining build-out")

    def test_overshoot_is_trimmed(self):
        g = self.plan(phases=[{"sus": 3}, {"sus": 3}])["growth"]
        self.assertEqual([p["sus_added"] for p in g["phases"]], [3, 1])

    def test_grow_by_racks(self):
        d = self.plan(unit="racks", initial=10, step=4)
        g = d["growth"]
        self.assertEqual([p["racks_added"] for p in g["phases"]], [10] + [4] * 11 + [2])
        self.assertEqual(g["phases"][-1]["name"], "Expansion 12")
        self.assertEqual([p["sus_added"] for p in g["phases"]][:3], [1, 0, 1])     # 10 starts SU1, 14 fills it, 18 starts SU2
        self.assertIn("SU 1 partly filled (180 of 252 nodes)", g["phases"][0]["note"])
        self.assertTrue(all(c["ok"] for c in d["checks"] if "Growth" in c["check"]))
        leaves_su = 8 * d["networks"]["backend"]["rails_per_plane"]
        spines = 8 * d["networks"]["backend"]["plane"]["spines"]
        self.assertEqual(g["phases"][0]["switches_added"]["SSE-T8264S"], spines + leaves_su)
        self.assertNotIn("SSE-T8264S", g["phases"][1]["switches_added"])           # fills SU 1: no new leaves

    def test_grow_by_nodes(self):
        g = self.plan(unit="nodes", initial=100)["growth"]
        self.assertEqual([p["nodes_added"] for p in g["phases"]], [100, 56 * 18 - 100])
        self.assertEqual(g["phases"][0]["racks_cum"], 6)                            # 100 trays -> 6 racks started
        g = self.plan(phases=[{"nodes": 36}, {"racks": 12}, {"sus": 1}])["growth"]
        self.assertEqual([p["nodes_cum"] for p in g["phases"]], [36, 252, 504, 1008])

    def test_bad_unit(self):
        self.assertFalse(run_design({"cluster": {"platform": "vr-nvl144", "racks": 56}, "backend": {"planes": 8},
                                     "growth": {"unit": "rows", "initial": 1}})["ok"])

    def test_phase_view_matches_growth_plan(self):
        full = self.plan(unit="racks", initial=10, step=14)
        g = full["growth"]
        for k in (1, 2):
            d = self.plan(unit="racks", initial=10, step=14, view=k)
            v, s = d["view"], d["summary"]
            self.assertEqual((v["phase"], s["compute_racks"]), (k, g["phases"][k - 1]["racks_cum"]))
            want = {}
            for ph in g["phases"][:k]:
                for it in ph["items"]:
                    want[it["part"]] = want.get(it["part"], 0) + it["qty"]
            self.assertEqual({c["part"]: c["qty"] for c in d["bom"]["consolidated"]}, want)
            self.assertEqual(s["switch_count"], sum(q for p, q in want.items()
                                                    if any(c["part"] == p and c["section"] == "Switches"
                                                           for c in full["bom"]["consolidated"])))
            self.assertEqual(s["phases"], full["summary"]["phases"])
            self.assertTrue(d["summary"]["checks_passed"])
        self.assertEqual(self.plan(unit="racks", initial=10, step=14, view=1)["view"]["label"], "Day-1")

    def test_phase_view_last_or_bad_is_full_build(self):
        for v in (5, 99, 0, None, "x", "9 only", "5"):
            d = self.plan(unit="racks", initial=10, step=14, view=v)
            self.assertIsNone(d["view"], v)

    def test_phase_view_diagrams(self):
        from aifabric.export.svg import all_svgs
        svgs = all_svgs(self.plan(unit="racks", initial=10, step=14, view=1))
        self.assertTrue(all("Phase view — Day-1: 10 of 56 racks" in v for v in svgs.values()))
        self.assertIn("later phase", svgs["backend"])

    def test_single_phase_view_matches_growth_plan(self):
        full = self.plan(unit="racks", initial=10, step=14)
        g = full["growth"]
        for k in (2, 3, 4):
            for v in ("%d only" % k, "only %d" % k):
                d = self.plan(unit="racks", initial=10, step=14, view=v)
                vw, s = d["view"], d["summary"]
                ph = g["phases"][k - 1]
                self.assertEqual((vw["phase"], vw["mode"]), (k, "only"))
                self.assertEqual(vw["label"], ph["name"] + " only")
                self.assertEqual(s["compute_racks"], ph["racks_added"])
                self.assertEqual(s["gpus"], ph["gpus_cum"] - g["phases"][k - 2]["gpus_cum"])
                self.assertEqual({c["part"]: c["qty"] for c in d["bom"]["consolidated"]},
                                 {it["part"]: it["qty"] for it in ph["items"]})
                self.assertEqual(s["switch_count"], ph["switch_count_added"])
        self.assertEqual(self.plan(unit="racks", initial=10, step=14, view="1 only")["view"]["mode"], "through")

    def test_single_phase_view_diagrams(self):
        from aifabric.export.svg import all_svgs
        svgs = all_svgs(self.plan(unit="racks", initial=10, step=14, view="2 only"))
        self.assertTrue(all("Phase view — Expansion 1 only: adds 14 rack(s)" in v for v in svgs.values()))
        self.assertIn("later phase", svgs["backend"])
        self.assertIn("installed on Day-1", svgs["backend"])
        self.assertEqual(self.plan(unit="racks", initial=10, step=14, view="5 only")["summary"]["switches_by_model"]
                         .get("SSE-T8264S", 0) % 32, 0)                     # leaves only: whole SUs of 32
        self.assertNotIn("installed on Day-1", all_svgs(self.plan(unit="racks", initial=10, step=14, view=1))["backend"])

    def test_grow_by_gpus_and_day1_too_big(self):
        d = design(cluster={"platform": "hgx-h100", "gpus": 1024}, growth={"unit": "gpus", "initial": 512})
        self.assertEqual([p["gpus_cum"] for p in d["growth"]["phases"]], [512, 1024])
        d = design(cluster={"platform": "hgx-h100", "gpus": 1024}, growth={"unit": "gpus", "initial": 500})
        self.assertEqual(d["growth"]["phases"][0]["nodes_added"], 63)              # whole 8-GPU nodes
        bad = run_design({"cluster": {"platform": "hgx-h100", "gpus": 1024},
                          "growth": {"unit": "nodes", "initial": 512}})
        self.assertFalse(bad["ok"])
        self.assertIn("Day-1 is 512 GPU node(s) but the whole cluster is 2 SU(s) = 32 racks = 128 GPU nodes = 1,024 GPUs",
                      bad["error"])

    def test_su_bom_and_core(self):
        g = self.plan(initial_sus=2)["growth"]
        parts = {i["part"]: i["qty"] for i in g["su_bom"]}
        self.assertEqual(parts["SSE-T8264S"], 32)                     # one SU = 8 planes x 4 rail leaves
        self.assertEqual({i["part"]: i["qty"] for i in g["core_bom"]}["SSE-T8264S"], 64)
        self.assertEqual(parts["TRX-CTPRD82D4C-S1-11"], 252 * 4)   # one dual-MPO optic per GPU cage


class PortMaps(unittest.TestCase):
    CASES = [
        {"cluster": {"platform": "hgx-h100", "gpus": 128}},                                   # 1-tier
        {"cluster": {"platform": "hgx-h100", "gpus": 256}},                                   # packed rails
        {"cluster": {"platform": "hgx-h100", "gpus": 1024}, "backend": {"rail_optimized": False}},
        {"cluster": {"platform": "hgx-h100", "gpus": 16384}},                                 # 3-tier
        {"cluster": {"platform": "hgx-b300", "gpus": 8192}, "backend": {"planes": 4, "uplink_speed": "match"}},
        {"cluster": {"platform": "vr-nvl144", "racks": 56}, "backend": {"planes": 8}},
        {"cluster": {"platform": "mi450-helios", "racks": 28}, "backend": {"planes": 8}},     # NIC groups x split
    ]

    def test_every_leg_once_no_port_reused(self):
        from aifabric.portmap import BackendPortMap
        for cfg in self.CASES:
            v = BackendPortMap(design(**cfg)).verify()
            self.assertTrue(v["ok"], (cfg, v))

    def test_helios_hybrid_wiring(self):
        from aifabric.portmap import BackendPortMap
        rows = list(BackendPortMap(design(cluster={"platform": "mi450-helios", "racks": 28},
                                          backend={"planes": 8}, su={"racks_per_su": 14})).nic_rows(su=1))
        first = rows[:8]                    # OSFP1 (odd cage) -> planes 1-4: port 1 GPU1 NIC1, port 2 GPU2 NIC3
        self.assertEqual([r[1] for r in first], [1, 2, 3, 4] * 2)
        self.assertEqual([(r[5], r[6], r[7], r[9]) for r in first],
                         [("GPU1", "NIC1", "OSFP1/1", 1)] * 4 + [("GPU2", "NIC3", "OSFP1/2", 2)] * 4)
        second = rows[8:16]                 # OSFP2 (even cage) -> planes 5-8: GPU1 NIC2, GPU2 NIC4
        self.assertEqual([(r[1], r[5], r[6], r[7]) for r in second],
                         [(p, "GPU1", "NIC2", "OSFP2/1") for p in range(5, 9)] +
                         [(p, "GPU2", "NIC4", "OSFP2/2") for p in range(5, 9)])
        self.assertTrue(all(r[11].endswith("-L1") for r in first[:4]))
        self.assertEqual(len(rows), 252 * 8 * 4)            # SU1: 252 trays x 8 NICs x 4 legs
        self.assertEqual(rows[0][4], "R001-T01")              # compute tray naming

    def test_helios_gpu_nics_in_two_cages(self):
        """GPU g owns adjacent NICs, each NIC goes to the adjacent cage (GPU1+GPU2 share OSFP1/2): a GPU's 2 NICs sit
        in 2 different OSFP cages, and every GPU still reaches every plane."""
        from aifabric.portmap import BackendPortMap
        rows = list(BackendPortMap(design(cluster={"platform": "mi450-helios", "racks": 7},
                                          backend={"planes": 4})).nic_rows(su=1))
        tray = [r for r in rows if r[4] == "R001-T01"]
        for g in range(1, 5):
            mine = [r for r in tray if r[5] == "GPU%d" % g]
            self.assertEqual(len({r[7].split("/")[0] for r in mine}), 2)
            self.assertEqual(sorted({r[1] for r in mine}), [1, 2, 3, 4])
            self.assertEqual(sorted({r[6] for r in mine}), ["NIC%d" % (2 * g - 1), "NIC%d" % (2 * g)])
            pair = (g + 1) // 2                                    # GPUs 1-2 -> OSFP1-2, GPUs 3-4 -> OSFP3-4
            self.assertEqual(sorted({r[7].split("/")[0] for r in mine}),
                             ["OSFP%d" % (2 * pair - 1), "OSFP%d" % (2 * pair)])
        # whole cages serve one plane pair: OSFP1 + OSFP3 -> planes 1-2, OSFP2 + OSFP4 -> planes 3-4
        for cage, planes in (("OSFP1", [1, 2]), ("OSFP3", [1, 2]), ("OSFP2", [3, 4]), ("OSFP4", [3, 4])):
            self.assertEqual(sorted({r[1] for r in tray if r[7].startswith(cage + "/")}), planes)

    def test_portmap_check_in_design(self):
        d = design(cluster={"platform": "vr-nvl144", "racks": 56}, backend={"planes": 8})
        c = [c for c in d["checks"] if c["check"].startswith("Port map")]
        self.assertTrue(c and c[0]["ok"])


class DualPortNics(unittest.TestCase):
    def rows(self, plat, size, planes):
        from aifabric.portmap import BackendPortMap
        d = design(cluster=dict(platform=plat, **size), backend={"planes": planes})
        return d, list(BackendPortMap(d).nic_rows(su=1))

    def test_port_fans_out_to_two_or_four_planes(self):
        for plat, size in (("vr-nvl144", {"racks": 56}), ("hgx-b300", {"gpus": 8192})):
            for planes, fan in ((4, 2), (8, 4)):
                if plat == "hgx-b300" and planes == 8:
                    continue
                d, rows = self.rows(plat, size, planes)
                legs = {}
                for r in rows:
                    legs.setdefault((r[4], r[6], r[7]), set()).add(r[1])     # (node, NIC, port) -> planes
                self.assertEqual({len(v) for v in legs.values()}, {fan}, (plat, planes))
                self.assertTrue(d["summary"]["checks_passed"], d["checks"])

    def test_vr_8_planes_port1_planes_1_4_port2_planes_5_8(self):
        d, rows = self.rows("vr-nvl144", {"racks": 56}, 8)
        first = rows[:8]
        self.assertEqual([(r[6], r[7], r[1]) for r in first],
                         [("NIC1", 1, p) for p in (1, 2, 3, 4)] + [("NIC1", 2, p) for p in (5, 6, 7, 8)])
        self.assertEqual(bom_qty(d, "TRX-CTPRD82D4C-S1-11"), 56 * 18 * 4)   # one optic per 1.6T cage

    def test_no_port_splits_more_than_four(self):
        for plat in ("hgx-b300", "gb300-nvl72", "vr-nvl144", "mi450-helios"):
            d = design(cluster={"platform": plat, "racks": 16} if plat != "hgx-b300" else
                       {"platform": plat, "gpus": 2048})
            self.assertTrue(all(o.get("port_split", 1) <= 4 for o in d["networks"]["backend"]["options"]))


class HeliosCage(unittest.TestCase):
    def test_helios_matches_vera_rubin_optics(self):
        h = design(cluster={"platform": "mi450-helios", "racks": 56}, backend={"planes": 8})
        v = design(cluster={"platform": "vr-nvl144", "racks": 56}, backend={"planes": 8})
        part = "TRX-CTPRD82D4C-S1-11"
        self.assertEqual(bom_qty(h, part), 56 * 18 * 4)                 # one 1.6T cage per GPU
        self.assertEqual(bom_qty(h, part), bom_qty(v, part))
        self.assertTrue(h["summary"]["checks_passed"], h["checks"])


class StorageSizing(unittest.TestCase):
    def test_nodes_from_per_gpu_target(self):
        # 1024 H100, good tier 1 / 0.5 GB/s per GPU on 40 / 20 GB/s nodes: 26 nodes either way
        d = design(cluster={"platform": "hgx-h100", "gpus": 1024}, storage={"sizing": "per_gpu", "checkpoint_params_b": 405})
        p = d["networks"]["storage"]["plan"]
        self.assertEqual((p["tier"], p["nodes_by_read"], p["nodes_by_write"], p["nodes"]), ("good", 26, 26, 26))
        self.assertEqual(p["nic_ceiling_per_gpu"], 6.25)                    # 2 x 200G per 8 GPUs
        self.assertEqual(p["checkpoint"]["size_tb"], 6.48)
        self.assertEqual(d["networks"]["frontend"]["classes"][-1]["count"], 26)
        self.assertGreaterEqual(len(p["guidelines"]), 8)
        self.assertIn("Storage design guidelines", to_markdown(d))
        # small cluster: the minimum node count wins; high tier scales up
        self.assertEqual(design(cluster={"platform": "mi450-helios", "racks": 2},
                                storage={"sizing": "per_gpu"})["networks"]["storage"]["plan"]["nodes"], 4)
        hi = design(cluster={"platform": "hgx-h100", "gpus": 1024}, storage={"sizing": "per_gpu", "tier": "high"})
        self.assertEqual(hi["networks"]["storage"]["plan"]["nodes"], 103)

    def test_diagram_draws_every_storage_leaf_pair(self):
        # high tier: 103 storage nodes -> 4 storage leaves = 2 pairs; the diagram must show both, with each
        # leaf's share of the storage ports (not all 103 on one leaf)
        d = design(cluster={"platform": "hgx-h100", "gpus": 1024}, storage={"sizing": "per_gpu", "tier": "high"})
        self.assertEqual(d["networks"]["frontend"]["service_leaf_groups"]["storage"], 4)
        svg = all_svgs(d)["frontend"]
        for txt in ("Storage leaf pairs \u00b7 2 pairs (4 leaves)", "ST-LP01 A", "ST-LP02 B", "52 nodes", "51 nodes",
                    "52 x 400G"):
            self.assertIn(txt, svg)
        self.assertNotIn("103 x 400G", svg)

    def test_default_is_fixed_node_count(self):
        # fixed 8 nodes by default; the plan still reports what the good tier would need
        p = design(cluster={"platform": "hgx-h100", "gpus": 1024})["networks"]["storage"]["plan"]
        self.assertEqual((p["sizing"], p["nodes"], p["nodes_sized"]), ("fixed", 8, 26))

    def test_fixed_and_saved_designs_keep_their_node_count(self):
        d = design(cluster={"platform": "hgx-h100", "gpus": 1024}, storage={"nodes": 16})   # YAML naming nodes
        p = d["networks"]["storage"]["plan"]
        self.assertEqual((p["sizing"], p["nodes"], p["nodes_sized"]), ("fixed", 16, 26))
        self.assertTrue(any("26 nodes are needed" in w for w in p["warnings"]))

    def test_too_many_converged_nodes_explains(self):
        d = run_design({"cluster": {"platform": "hgx-b300", "gpus": 131072}, "storage": {"sizing": "per_gpu"}})
        self.assertFalse(d["ok"])
        self.assertIn("dedicated storage fabric", d["error"])


class FrontendDefaults(unittest.TestCase):
    def test_small_helios_frontend_uses_2_spines(self):
        # border / service leaves are lightly loaded: they must not push a 2-rack front end to 3 spines
        for racks in (2, 4):
            fe = run_design({"cluster": {"platform": "mi450-helios", "racks": racks}})["networks"]["frontend"]
            self.assertEqual(fe["spines"], 2)

    def test_default_leaf_is_8164_not_8196(self):
        from aifabric.design import DEFAULTS
        self.assertEqual(DEFAULTS["frontend"]["leaf"], "SSE-T8164")
        self.assertEqual(DEFAULTS["storage"]["leaf"], "SSE-T8164")
        self.assertEqual(DEFAULTS["frontend"]["service_leaves"], "dedicated")

    def test_h100_1024_compute_leaves_have_equal_uplinks(self):
        # storage / head nodes on their own leaf pairs: every SU's compute leaves carry the same load
        fe = run_design({"cluster": {"platform": "hgx-h100", "gpus": 1024}})["networks"]["frontend"]
        self.assertEqual(fe["service_leaves"], 4)
        self.assertEqual(sorted(set(g["uplinks"] for g in fe["leaf_groups"]["groups"])), [16])


class Shuffles(unittest.TestCase):
    def spec(self, plat, size, **be):
        d = design(cluster=dict(platform=plat, **size), backend=be)
        lg = [l for l in d["networks"]["backend"]["links"] if l["tier"] == "nic-leaf"][0]
        return d, lg.get("shuffle")

    def test_sizes(self):
        vr = ("vr-nvl144", {"racks": 56})
        cpo = {"leaf": "SSE-T8264C", "spine": "SSE-T8264C"}
        self.assertEqual(self.spec(*vr, planes=8)[1]["size"], "4x4")      # 1.6T dual MPO both ends
        self.assertEqual(self.spec(*vr, planes=4)[1]["size"], "2x2")
        self.assertEqual(self.spec(*vr, planes=8, **cpo)[1]["size"], "4x4")   # per-rail MMC-16 box, 8 trays
        self.assertEqual(self.spec(*vr, planes=8, shuffle_box=2, **cpo)[1]["size"], "4x8")   # 2x2 unfit: trunk
        self.assertEqual(self.spec(*vr, planes=4, **cpo)[1]["size"], "4x4")   # per-rail MMC-16 box, 8 trays
        self.assertEqual(self.spec(*vr, planes=4, **cpo)[1]["form"], "box")
        self.assertEqual(self.spec("mi450-helios", {"racks": 28}, planes=8)[1]["size"], "4x4")
        self.assertEqual(self.spec("hgx-b300", {"gpus": 8192}, planes=4)[1]["size"], "2x2")
        self.assertIsNone(self.spec(*vr, planes=2)[1])                    # no split -> no shuffle
        self.assertIsNone(self.spec(*vr, planes=8, cabling="harness")[1])

    def test_trunk_cables_are_default(self):
        d = design(cluster={"platform": "hgx-b300", "gpus": 128}, backend={"planes": 4})
        sh = d["networks"]["backend"]["links"][0]["shuffle"]
        self.assertEqual((sh["form"], sh["size"]), ("trunk", "2x2"))
        self.assertEqual(bom_prefix(d, "Shuffler trunk cable 2x2"), 128)
        self.assertEqual(bom_prefix(d, "Fiber shuffle cassette"), 0)

    def test_bom_uses_cassettes_not_harnesses(self):
        d, sh = self.spec("vr-nvl144", {"racks": 112}, planes=8, shuffle_form="cassette")
        self.assertEqual(sh["count"], 8 * 4 * 2 * 63)                   # SUs x rails x port groups x ceil(252/4)
        parts = [c["part"] for c in d["bom"]["consolidated"] if "backend" in c["networks"]]
        self.assertTrue(any(p.startswith("Fiber shuffle cassette 4x4") for p in parts))
        self.assertFalse(any("breakout harness" in p for p in parts if "MPO-16" in p))
        self.assertEqual(bom_qty(d, "TRX-CTPRD82D4C-S1-11"), 112 * 18 * 4)   # NIC: dual MPO-12

    def test_shuffle_wiring_verified(self):
        from aifabric.portmap import BackendPortMap
        for be in ({"planes": 8}, {"planes": 8, "leaf": "SSE-T8264C", "spine": "SSE-T8264C"}):
            d = design(cluster={"platform": "vr-nvl144", "racks": 56}, backend=be)
            v = BackendPortMap(d).verify()
            self.assertTrue(v["ok"] and v["shuffle_errors"] == 0, v)


class LayoutLengths(unittest.TestCase):
    def test_rows_and_racks(self):
        d = design(cluster={"platform": "vr-nvl144", "racks": 56}, backend={"planes": 8, "shuffle_form": "cassette"},
                   su={"racks_per_su": 14})
        lo = d["layout"]
        self.assertEqual(len([r for r in lo["rows"] if r["kind"] == "compute"]), 4)   # one 14-rack SU per row
        self.assertEqual(lo["compute_racks"], 56)
        self.assertEqual(lo["patch_racks"], 16)        # 504 4x4 cassettes per SU / 160 per rack -> 4 per SU
        # back-end SU based front-end (default): 32 back-end + 4 front-end leaves per SU / 8 per rack -> 5 per SU
        self.assertEqual(lo["leaf_racks"], 20)
        self.assertEqual(d["summary"]["network_racks"], lo["network_racks"])
        lo = design(cluster={"platform": "vr-nvl144", "racks": 56}, backend={"planes": 8}, su={"racks_per_su": 14},
                    frontend={"leaf_scope": "cluster"})["layout"]
        self.assertEqual(lo["leaf_racks"], 16)         # port optimized: 32 back-end leaves per SU / 8 per rack

    def test_length_histograms_match_bom(self):
        d = design(cluster={"platform": "vr-nvl144", "racks": 56}, backend={"planes": 8, "shuffle_form": "cassette"},
                   su={"racks_per_su": 14})
        cl = d["layout"]["cable_lengths"]
        self.assertEqual(sum(cl["nic"].values()), 1008 * 8)        # one jumper per NIC port
        self.assertEqual(sum(cl["sw"].values()), 2016 * 4)         # one per cassette output
        jumpers = sum(c["qty"] for c in d["bom"]["consolidated"]
                      if c["part"].startswith("MPO-12 APC SMF jumper (Type-B), ") and "backend" in c["networks"])
        links = d["networks"]["backend"]["plane"]["leaves"] * 32 * 8
        self.assertEqual(jumpers, 1008 * 8 + 2016 * 4 + links * 2)  # 1.6T leaf-spine = twin MPO-12
        self.assertTrue(all(c["ok"] for c in d["checks"]), [c for c in d["checks"] if not c["ok"]])

    def test_lengths_are_standard_and_plausible(self):
        from aifabric.layout import DEFAULTS
        d = design(cluster={"platform": "hgx-h100", "gpus": 1024})
        for kind, h in d["layout"]["cable_lengths"].items():
            for b in h:
                self.assertIn(float(b), [float(x) for x in DEFAULTS["bins_m"]])
                self.assertGreaterEqual(float(b), 5)        # 3 m rise/drop + 2 m slack minimum

    def test_layout_options(self):
        a = design(cluster={"platform": "hgx-h100", "gpus": 1024})["layout"]["cable_lengths"]["nic"]
        b = design(cluster={"platform": "hgx-h100", "gpus": 1024},
                   layout={"network_position": "middle"})["layout"]["cable_lengths"]["nic"]
        mean = lambda h: sum(float(k) * v for k, v in h.items()) / sum(h.values())
        self.assertLess(mean(b), mean(a))                   # middle-of-row network racks shorten NIC runs


def bom_prefix(d, prefix):
    return sum(c["qty"] for c in d["bom"]["consolidated"] if c["part"].startswith(prefix))


class HeliosReference(unittest.TestCase):
    """Supermicro Helios reference architecture: 140 racks, 4 planes, SSE-T8264S (Ref-Architecture_8264_140)."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "examples", "helios-140rack-4plane.yaml")) as fh:
            cls.d = run_design(yaml.safe_load(fh))
        # platform defaults alone must give the same design
        cls.d2 = run_design({"cluster": {"platform": "mi450-helios", "racks": 140}, "backend": {"planes": 4},
                             "storage": FIXED8})

    def sw(self, d, net, role):
        return sum(s["qty"] for s in d["networks"][net]["switches"] if s["role"] == role)

    def test_backend_rail_pods(self):
        for d in (self.d, self.d2):
            be = d["networks"]["backend"]
            self.assertTrue(d["ok"])
            self.assertEqual((be["su_racks"], be["plane"]["num_su"]), (7.0, 20))
            self.assertEqual((self.sw(d, "backend", "leaf"), self.sw(d, "backend", "spine")), (320, 256))
            pl = be["plane"]
            self.assertEqual((pl["up_per_leaf"], pl["up_speed"], pl["spines"], pl["links_per_leaf_spine"]),
                             (64, 800, 64, 1))
            self.assertEqual(pl["leaf_down_links"][0], 126)          # 63 x 800G = 126 x 400G per leaf

    def test_cpo_mmc16_shuffler_box(self):
        """Per rail: MMC-16 to 2x MPO-8 Y cable joins one NIC port on 2 trays; a 4x4 MMC-16 box takes 4 Y cables
        (8 trays of one rail) and gives one straight MMC-16 cable per plane output to the 8264C."""
        from aifabric.portmap import BackendPortMap
        for P, boxes, straight in ((4, 256, 1024), (8, 256, 1024)):
            d = design(cluster={"platform": "mi450-helios", "racks": 14},
                       backend={"planes": P, "leaf": "SSE-T8264C", "spine": "SSE-T8264C"})
            sh = [l for l in d["networks"]["backend"]["plane"]["links"] if l["tier"] == "nic-leaf"][0]["shuffle"]
            self.assertEqual((sh["form"], sh["size"], sh["group_nodes"]), ("box", "4x4", 8))
            self.assertEqual((sh["count"], sh["nic_jumpers"], sh["sw_jumpers"]), (boxes, 252 * 4, straight))
            parts = {c["part"]: c for c in d["bom"]["consolidated"]}
            self.assertEqual((sh["boxes"], sh["per_box"]), (16, 16))          # 16 cassettes per 1RU box, per SU
            self.assertEqual(sum(c["qty"] for k, c in parts.items()
                                 if k.startswith("MMC-16 shuffler box, 16 x 4x4 cassettes")), 16)
            self.assertEqual(sum(c["qty"] for k, c in parts.items() if k.startswith("MMC-16 to 2x MPO-8")), 1008)
            self.assertEqual(sum(c["qty"] for k, c in parts.items() if k.startswith("MMC-16 to MMC-16")), straight)
            pm = BackendPortMap(d)
            v = pm.verify()
            self.assertTrue(v["ok"], v)
            self.assertEqual(v["shuffles"], boxes)
            # a box holds one rail of one plane group; each output is one leaf port (one plane, one rail)
            outs, rails = {}, {}
            for r in pm.nic_rows(su=1):
                outs.setdefault((r[18], r[20]), set()).add((r[11], str(r[12]).split("/")[0]))
                rails.setdefault(r[18], set()).add(r[10])
            self.assertTrue(all(len(x) == 1 for x in outs.values()))
            self.assertTrue(all(len(x) == 1 for x in rails.values()))
        # 2 planes: the Y cable's 8 lanes are one plane of one rail -> straight to the leaf, no box
        d = design(cluster={"platform": "mi450-helios", "racks": 14},
                   backend={"planes": 2, "leaf": "SSE-T8264C", "spine": "SSE-T8264C"})
        sh = [l for l in d["networks"]["backend"]["plane"]["links"] if l["tier"] == "nic-leaf"][0]["shuffle"]
        self.assertEqual((sh["form"], sh["count"]), ("ydirect", 1008))
        self.assertFalse(any("shuffler box" in c["part"] for c in d["bom"]["consolidated"]))
        self.assertTrue(BackendPortMap(d).verify()["ok"])
        # a 2x2 box (4 trays) cannot fill a leaf port at 8 planes: falls back with a note
        d = design(cluster={"platform": "mi450-helios", "racks": 14},
                   backend={"planes": 8, "leaf": "SSE-T8264C", "spine": "SSE-T8264C", "shuffle_box": 2})
        pl = d["networks"]["backend"]["plane"]
        self.assertNotEqual([l for l in pl["links"] if l["tier"] == "nic-leaf"][0]["shuffle"]["form"], "box")
        self.assertTrue(any("does not fit" in n for n in pl["notes"]))

    def test_shuffler_boxes_take_1u_each_in_layout(self):
        for lay, patch in (({}, 24), ({"boxes_in_leaf_racks": True}, 0)):
            d = design(cluster={"platform": "mi450-helios", "racks": 336},
                       backend={"leaf": "SSE-T8264C", "spine": "SSE-T8264C"}, layout=lay)
            lo = d["layout"]
            boxes = [x for r in lo["racks"] for x in r["devices"]
                     if x["model"] == "MMC-16 shuffler box (16 x 4x4 cassettes)"]
            self.assertEqual(len(boxes), 384)
            self.assertTrue(all(x["ru"] == 1 for x in boxes))
            self.assertTrue(boxes[0]["name"].startswith("SHB-SU1-01 (SH-SU1-R1-G1-001"))
            # 256 cassettes per SU of 252 trays = 16 x 1RU boxes: one rack per SU (24 SUs), or the leaf racks' free RU
            self.assertEqual(lo["patch_racks"], patch)
            self.assertFalse([r["rack"] for r in lo["racks"] if r["ru_used"] > lo["options"]["usable_ru"]])

    def test_cpo_leaf_spine_shuffler_cable(self):
        """CPO leaf uplinks split 2 x 800G to 64 spines: 2x2 MMC-16 shuffler cables, no harnesses or jumpers."""
        from aifabric.portmap import BackendPortMap
        d = design(cluster={"platform": "mi450-helios", "racks": 336},
                   backend={"leaf": "SSE-T8264C", "spine": "SSE-T8264C"})
        pl = d["networks"]["backend"]["plane"]
        self.assertEqual((d["networks"]["backend"]["planes"], pl["spines"], pl["up_per_leaf"], pl["up_speed"]),
                         (8, 64, 64, 800))
        fs = [l for l in pl["links"] if l["tier"] == "leaf-spine"][0]["fabric_shuffle"]
        self.assertEqual((fs["size"], fs["per_plane"], fs["count"]), ("2x2", 96 // 2 * 32, 12288))
        ls = [c for c in d["bom"]["consolidated"] if "backend" in c["networks"] and c["section"] == "Cables"
              and "leaf-spine" in str(c.get("notes", "")) or c["part"].startswith("MMC-16 shuffler cable")]
        self.assertEqual(sum(c["qty"] for c in ls if c["part"].startswith("MMC-16 shuffler cable 2x2")), 12288)
        self.assertFalse(any("harness" in c["part"] for c in d["bom"]["consolidated"]
                             if c["networks"] == "backend"))
        v = BackendPortMap(d).verify()
        self.assertTrue(v["ok"], v)
        # native 1.6T uplinks (no split) keep plain MMC-16 jumpers
        d = design(cluster={"platform": "mi450-helios", "racks": 14},
                   backend={"planes": 8, "leaf": "SSE-T8264C", "spine": "SSE-T8264C"})
        self.assertIsNone([l for l in d["networks"]["backend"]["plane"]["links"]
                           if l["tier"] == "leaf-spine"][0].get("fabric_shuffle"))

    def test_bom_summary_names_shuffler_box_parts(self):
        d = design(cluster={"platform": "mi450-helios", "racks": 336},
                   backend={"leaf": "SSE-T8264C", "spine": "SSE-T8264C"})
        be = [r for r in d["summary"]["by_role"]["rows"] if r["network"] == "backend"][0]
        roles = {x["role"]: x["qty"] for x in be["cables"]}
        self.assertEqual(roles["NIC \u2013 leaf: MMC-16 shuffler box, 16 x 4x4 cassettes"], 384)
        self.assertEqual(roles["NIC \u2013 leaf: MMC-16 to 2x MPO-8 SMF Y cable"], 336 * 18 * 4)
        self.assertEqual(roles["NIC \u2013 leaf: MMC-16 to MMC-16 SMF straight cable"], 24576)

    def test_trunk_shuffles(self):
        d = self.d
        self.assertEqual(bom_prefix(d, "Shuffler trunk cable 2x2"), 10080)   # 4 per tray
        self.assertEqual(bom_prefix(d, "Fiber shuffle cassette"), 0)
        self.assertEqual(d["layout"]["patch_racks"], 0)
        self.assertEqual(d["layout"]["leaf_racks"], 40)                    # 2 network racks per rail pod

    def test_frontend(self):
        for d in (self.d, self.d2):
            fe = d["networks"]["frontend"]
            self.assertEqual(fe["leaf_model"], "SSE-T8164")
            self.assertEqual(fe["per_su_leaves"], [4] * 20)
            self.assertEqual((fe["leaves"], fe["spines"], fe["up_per_leaf"], fe["up_speed"]), (80, 64, 64, 400))
            for role in ("border-leaf", "storage-leaf", "control-leaf"):
                self.assertEqual(self.sw(d, "frontend", role), 2)

    def test_management(self):
        for d in (self.d, self.d2):
            ib = d["networks"]["inband"]
            self.assertEqual((ib["access"], ib["aggs"], ib["cores"]), (53, 4, 2))
            o = d["networks"]["oob"]
            self.assertEqual(o["scheme"], "tiered")
            self.assertEqual(self.sw(d, "oob", "oob-agg"), 10)            # SSE-C4632SB: 140 racks x 2 x 100G
            self.assertEqual(self.sw(d, "oob", "oob-net-agg"), 6)
            # rack OOB switch dual-homed at 100G to an agg MC-LAG pair; aggs dual-homed to the core pair
            self.assertEqual((o["compute_uplinks"], o["network_uplinks"]), ("2 x 100G", "2 x 100G"))
            tiers = {(l["tier"], l["speed"]): l["links"] for l in o["links"]}
            self.assertEqual(tiers[("access-agg", 100)], 280)
            self.assertEqual(sum(l["links"] for l in o["links"] if l["tier"] == "agg-core"), (10 + 6) * 2)
            self.assertEqual(tiers[("mclag-peer", 100)], (8 + 1) * 2)
            self.assertEqual(sum(len(g["racks"]) for g in o["agg_groups"] if g["kind"] == "compute"), 140)
            self.assertTrue(all(len(g["racks"]) <= 28 for g in o["agg_groups"]))
            svg = all_svgs(d)["oob"]
            self.assertIn("R001", svg)
            self.assertIn("NR01", svg)
            self.assertIn("MC-LAG", svg)
            self.assertEqual(self.sw(d, "oob", "oob-core"), 2)
            self.assertEqual(o["leaves"], d["summary"]["network_racks"])  # one SSE-G3850 per network rack
            self.assertEqual(bom_prefix(d, "Rack-integrated OOB switch"), 140)

    def test_double_wide_layout(self):
        for d in (self.d, self.d2):
            lo = d["layout"]
            self.assertEqual(lo["compute_rack_width_m"], 1.2)
            rows = lo["rows"]
            compute = [r for r in rows if r["kind"] == "compute"]
            core = [r for r in rows if r["kind"] != "compute"]
            self.assertEqual(compute[0]["length_m"], 9.6)            # 7 x 1.2 m + 2 network racks x 0.6 m
            self.assertEqual(lo["core_racks_per_row"], 16)
            self.assertTrue(all(r["length_m"] <= compute[0]["length_m"] for r in core))
            xs = sorted(r["x_m"] for r in lo["compute_rack_positions"] if r["row"] == 1)
            self.assertEqual(round(xs[1] - xs[0], 2), 1.2)

    def test_hall_rows_kept_apart(self):
        # back-end spines, front-end spines and the service pod (its leaf racks, storage and control nodes) each
        # get their own rows; OOB aggregation / core switches get OOB racks, other management switches no racks
        lo = self.d["layout"]
        self.assertEqual(lo["unit"], "Rail pod")
        kinds = [r["kind"] for r in lo["rows"] if r["kind"] != "compute"]
        self.assertEqual(kinds, ["be-spine", "fe-spine", "storage"])
        self.assertFalse([r for r in lo["racks"] if r["kind"] == "mgmt"])
        self.assertEqual(lo["svc_leaf_racks"], 1)
        last = max(r["row"] for r in lo["racks"])
        self.assertEqual([r["kind"] for r in sorted(lo["racks"], key=lambda r: r["slot"]) if r["row"] == last],
                         ["storage", "svc-leaf", "oob", "control"])   # service pod leaf + OOB racks between the nodes
        self.assertEqual(lo["oob_racks"], 1)
        oob = [r for r in lo["racks"] if r["kind"] == "oob"][0]
        self.assertTrue(all(dv["name"].startswith("OOB-") for dv in oob["devices"]))   # OOB aggregation + core only
        self.assertFalse([dv for r in lo["racks"] if r["kind"] != "oob" for dv in r["devices"]
                          if dv["name"].startswith("OOB-")])
        from collections import Counter
        placed = Counter(dv["name"].rsplit("-", 1)[0] for r in lo["racks"] for dv in r["devices"])
        for net in ("inband", "oob"):
            for sw in self.d["networks"][net]["switches"]:
                if sw["role"] not in ("oob-leaf", "oob-access"):
                    self.assertEqual(placed["%s-%s" % (net.upper()[:3], sw["role"])], sw["qty"], sw["role"])
        usable = lo["options"]["usable_ru"]
        self.assertTrue(all(r["ru_used"] <= usable for r in lo["racks"]))
        by_rack = {r["rack"]: r for r in lo["racks"]}
        for rk in lo["racks"]:
            models = {dv["model"] for dv in rk["devices"]}
            names = [dv["name"] for dv in rk["devices"]]
            if rk["kind"] == "be-spine":
                self.assertTrue(all(n.startswith("P") for n in names), names)
            if rk["kind"] == "fe-spine":
                self.assertTrue(all(n.startswith("FRO-spine") for n in names), names)
            if rk["kind"] == "svc-leaf":
                self.assertTrue({"FRO-border-leaf-01", "FRO-control-leaf-01", "FRO-storage-leaf-01"} <= set(names))
            if rk["kind"] == "storage":
                self.assertEqual(models, {"storage node"})
            if rk["kind"] == "control":
                self.assertEqual(models, {"head / login / control node"})
        self.assertEqual(lo["storage_nodes"], 8)
        self.assertEqual(lo["control_nodes"], 4)
        self.assertEqual(sum(len(r["devices"]) for r in lo["racks"] if r["kind"] == "storage"), 8)
        self.assertEqual(sum(len(r["devices"]) for r in lo["racks"] if r["kind"] == "control"), 4)
        self.assertTrue(any(k.startswith("NET-RP1-LF") for k in by_rack))
        fp = all_svgs(self.d)["floorplan"]
        for txt in ("Rail pod 1", "Back-end spines", "Front-end spines", "Service pod", "Service pod leaf rack",
                    "Back-end spine rack", "Front-end spine rack", "Storage node rack", "Control / head node rack"):
            self.assertIn(txt, fp)
        for txt in ("SU 1", "Management"):
            self.assertNotIn(txt, fp)

    def test_checks_pass(self):
        for d in (self.d, self.d2):
            self.assertTrue(d["summary"]["checks_passed"], [c for c in d["checks"] if not c["ok"]])
            self.assertEqual(d["summary"]["switches_by_model"]["SSE-T8264S"], 576)


class TopologyExport(unittest.TestCase):
    def test_pdf_and_pptx(self):
        import io
        import zipfile
        from aifabric.export.deck import diagrams, topology_pdf, topology_pptx
        d = run_design({"cluster": {"platform": "vr-nvl144", "racks": 16}, "oob": {"enabled": True}})
        n = len(diagrams(d))
        pdf = topology_pdf(d)
        import re as _re
        assert pdf.startswith(b"%PDF")
        assert len(_re.findall(rb"/Type\s*/Page[^s]", pdf)) == n + 1
        z = zipfile.ZipFile(io.BytesIO(topology_pptx(d)))
        slides = [f for f in z.namelist() if _re.match(r"ppt/slides/slide\d+\.xml$", f)]
        assert len(slides) == n + 1
        assert len([f for f in z.namelist() if f.endswith(".svg")]) == n
        assert b"svgBlip" in z.read("ppt/slides/slide2.xml")
        only = zipfile.ZipFile(io.BytesIO(topology_pptx(d, ["backend"])))
        assert len([f for f in only.namelist() if _re.match(r"ppt/slides/slide\d+\.xml$", f)]) == 2


class FrontendDesignChoice(unittest.TestCase):
    def test_su_based_is_the_default_and_auto_is_gone(self):
        for fe_cfg in ({}, {"leaf_scope": "auto"}):          # "auto" in an old saved design now means su
            d = design(cluster={"platform": "mi450-helios", "racks": 96}, frontend=fe_cfg)
            fe = d["networks"]["frontend"]
            self.assertEqual(fe["leaf_scope"], "su")
            self.assertEqual([o["scope"] for o in fe["design_choice"]["options"] if o["selected"]], ["su"])
            self.assertFalse(any("Leaf scope (auto)" in x for x in fe["notes"]))
        d = design(cluster={"platform": "gb300-nvl72", "racks": 24})
        self.assertEqual(d["networks"]["frontend"]["leaf_scope"], "su")

    def test_helios_and_vera_rubin_use_2_planes_up_to_96_racks(self):
        for plat in ("mi450-helios", "vr-nvl144"):
            for racks, planes, su in ((8, 2, 3), (96, 2, 3), (97, 4, 7), (240, 8, 14)):
                be = design(cluster={"platform": plat, "racks": racks})["networks"]["backend"]
                self.assertEqual((be["planes"], be["su_racks"], be["plane"]["tiers"]), (planes, su, 2), (plat, racks))
        be = design(cluster={"platform": "mi450-helios", "racks": 96}, backend={"planes": 8})["networks"]["backend"]
        self.assertEqual(be["planes"], 8)                     # an explicit plane count still wins

    def test_offered_for_3_rack_su_up_to_96_racks(self):
        for scope in ("cluster", "su"):
            d = design(cluster={"platform": "gb300-nvl72", "racks": 24}, backend={"planes": 2},
                       frontend={"leaf_scope": scope})
            fe = d["networks"]["frontend"]
            self.assertEqual(d["networks"]["backend"]["su_racks"], 3)
            ch = fe["design_choice"]
            self.assertEqual([o["scope"] for o in ch["options"]], ["su", "cluster"])
            self.assertEqual([o["scope"] for o in ch["options"] if o["selected"]], [scope])
            su, port = ch["options"]
            self.assertGreater(su["compute_leaves"], port["compute_leaves"])    # SU based: leaves per SU
            sel = su if scope == "su" else port
            self.assertEqual(sel["compute_leaves"], fe["leaves"])               # the BOM uses the selected one

    def test_not_offered_above_96_racks_or_on_bigger_sus(self):
        d = design(cluster={"platform": "gb300-nvl72", "racks": 120})
        self.assertNotIn("design_choice", d["networks"]["frontend"])
        d = design(cluster={"platform": "mi450-helios", "racks": 140}, backend={"planes": 4})
        self.assertNotIn("design_choice", d["networks"]["frontend"])


class FrontendPodDiagram(unittest.TestCase):
    def test_su_layer_grouped_by_compute_pod(self):
        # 336 Helios racks: 24 x 14-rack SUs in 6 compute pods of 56 racks; the leaf layer shows pods 1, 2 and 6,
        # each framed with its SU / rack range and its first and last SU
        d = design(cluster={"platform": "mi450-helios", "racks": 336}, storage=FIXED8)
        self.assertEqual(len([p for p in d["networks"]["frontend"]["pod_plan"] if p["kind"] == "compute"]), 6)
        svg = all_svgs(d)["frontend"]
        for txt in (">Compute pod 1<", "SU 1\u20134 \u00b7 R001\u2013R056 \u00b7 56 racks",
                    ">Compute pod 2<", "SU 5\u20138 \u00b7 R057\u2013R112",
                    ">Compute pod 6<", "SU 21\u201324 \u00b7 R281\u2013R336", ">Services pod 7<",
                    # each pod drawn compactly: first and last leaf pair, the pair count, one endpoint box, the
                    # pod's uplinks to its spines
                    "16 leaf pairs (32 leaves), 2 drawn", "LP01 A", "LP16 B", "LP17 A", "LP96 B",
                    "56 racks (R001\u2013R056) \u00b7 1,008 compute trays \u00b7 SU 1\u20134",
                    "pod: 1,024 x 800G to 32 spines", "3 more pods"):
            self.assertIn(txt, svg)
        for txt in ("LP02 A", "SU 4 \u00b7 R043\u2013R056", "more SUs"):      # inner pairs / SUs not drawn
            self.assertNotIn(txt, svg)
        # each pod frame starts above its spines: frame top < spine band top < leaf row
        import re as _re
        frame_y = min(float(v) for v in _re.findall(r'<rect x="[\d.]+" y="([\d.]+)"[^>]*stroke-dasharray="7 4"', svg))
        spine_y = float(_re.search(r'<text x="[\d.]+" y="([\d.]+)"[^>]*>Pod spines', svg).group(1))
        leaf_y = float(_re.search(r'<text x="[\d.]+" y="([\d.]+)"[^>]*>16 leaf pairs', svg).group(1))
        self.assertLess(frame_y, spine_y)
        self.assertLess(spine_y, leaf_y)

    def test_single_pod_has_no_pod_frames(self):
        svg = all_svgs(design(cluster={"platform": "mi450-helios", "racks": 96}))["frontend"]
        self.assertNotIn(">Compute pod 1<", svg)
        self.assertNotIn("Pod spines", svg)


class ExportNames(unittest.TestCase):
    def test_file_stem_uses_project_and_customer(self):
        from aifabric.export import file_stem
        self.assertEqual(file_stem({"project": {"name": "Helios 140 racks", "customer": "Acme Cloud"}}),
                         "AI_Fabric_TG_Helios-140-racks_Acme-Cloud")
        self.assertEqual(file_stem({"project": {"name": "GB300 / Phase 1", "customer": ""}}),
                         "AI_Fabric_TG_GB300-Phase-1")
        self.assertEqual(file_stem({"project": {"name": "Acme GB300", "customer": "acme"}}), "AI_Fabric_TG_Acme-GB300")
        self.assertEqual(file_stem({"project": {"name": "", "customer": "Acme"}}), "AI_Fabric_TG_Acme")
        self.assertEqual(file_stem({"project": {"name": "AI Fabric", "customer": "TG"}}), "AI_Fabric_TG")
        self.assertEqual(file_stem({}), "AI_Fabric_TG")

    def test_bom_summary_xlsx_has_only_that_tab(self):
        import io
        from openpyxl import load_workbook
        from aifabric.export.xlsx import bom_summary_xlsx
        d = design(cluster={"platform": "hgx-h100", "gpus": 256})
        wb = load_workbook(io.BytesIO(bom_summary_xlsx(d)))
        self.assertEqual(wb.sheetnames, ["BOM summary"])
        ws = wb["BOM summary"]
        vals = [[c.value for c in row] for row in ws.iter_rows()]
        br, s = d["summary"]["by_role"], d["summary"]
        self.assertFalse([v for v in vals if v[0] == "All networks" or v[1] == "Block total"])   # no total rows
        sp = [v for v in vals if v[0] == "Spares"][0]
        self.assertEqual(sum(r["optics_total"] for r in br["rows"]) + sp[4], s["optics_total"])
        self.assertEqual(sum(r["cables_total"] for r in br["rows"]) + sp[6], s["cables_total"])
        labels = [ws.cell(row=r, column=1).value for r in range(1, ws.max_row + 1)]
        for r in br["rows"]:
            self.assertIn(r["label"], labels)

    def test_cli_outputs_named_after_project_and_customer(self):
        import tempfile
        from aifabric.cli import write_outputs
        d = design(project={"name": "Lab 4", "customer": "Acme"}, cluster={"platform": "hgx-h100", "gpus": 256})
        with tempfile.TemporaryDirectory() as t:
            files = [os.path.basename(f) for f in write_outputs(d, t)]
        self.assertIn("AI_Fabric_TG_Lab-4_Acme-bom.xlsx", files)
        self.assertIn("AI_Fabric_TG_Lab-4_Acme-bom-summary.xlsx", files)
        self.assertTrue(all(f.startswith("AI_Fabric_TG_Lab-4_Acme-") for f in files))
