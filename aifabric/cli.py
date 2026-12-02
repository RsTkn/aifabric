"""Command line: python -m aifabric design.yaml [-o out/] | serve | catalog"""
from __future__ import annotations

import argparse
import os
import re
import sys

import yaml

from .catalog import Catalog
from .design import run_design


def write_outputs(d, out_dir: str) -> list:
    from .export.report import bom_csv, to_json, to_markdown
    from .export.svg import all_svgs
    from .export.xlsx import to_xlsx
    os.makedirs(out_dir, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", d["config"]["project"]["name"].lower()).strip("-") or "design"
    files = []

    def put(name, data, mode="w"):
        p = os.path.join(out_dir, "%s-%s" % (slug, name))
        with open(p, mode) as fh:
            fh.write(data)
        files.append(p)

    put("bom.xlsx", to_xlsx(d), "wb")
    put("design.md", to_markdown(d))
    put("bom.csv", bom_csv(d))
    put("design.json", to_json(d))
    for net, svg in all_svgs(d).items():
        put("topology-%s.svg" % net, svg)
    if d["networks"]["backend"].get("enabled"):
        from .portmap import BackendPortMap, NIC_COLS, FAB_COLS
        pm = BackendPortMap(d)
        rows_nic, rows_fab, cn, cf = pm.nic_rows(), pm.fabric_rows(), NIC_COLS, FAB_COLS
        if d.get("layout") and "options" in d["layout"]:
            from .layout import Layout, nic_rows_with_lengths, fabric_rows_with_lengths, NIC_LEN_COLS, FAB_LEN_COLS
            lay = Layout(d)
            rows_nic, rows_fab = nic_rows_with_lengths(lay), fabric_rows_with_lengths(lay)
            cn, cf = NIC_COLS + NIC_LEN_COLS, FAB_COLS + FAB_LEN_COLS
        for name, cols, rows in (("portmap-nic-leaf.csv", cn, rows_nic),
                                 ("portmap-fabric.csv", cf, rows_fab)):
            p = os.path.join(out_dir, "%s-%s" % (slug, name))
            with open(p, "w", newline="") as fh:
                import csv
                w = csv.writer(fh)
                w.writerow(cols)
                w.writerows(rows)
            files.append(p)
    return files


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="aifabric", description="AI network fabric design + BOM generator")
    sub = ap.add_subparsers(dest="cmd")
    g = sub.add_parser("design", help="generate a design from a YAML file")
    g.add_argument("input")
    g.add_argument("-o", "--out", default="out")
    g.add_argument("--prices", help="YAML price list (see aifabric/data/prices.yaml)")
    s = sub.add_parser("serve", help="run the web UI")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    sub.add_parser("catalog", help="list platforms and switches")

    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in ("design", "serve", "catalog", "-h", "--help"):
        argv.insert(0, "design")          # `python -m aifabric file.yaml` shorthand
    a = ap.parse_args(argv)

    if a.cmd == "serve":
        from .server import serve
        serve(a.host, a.port)
        return 0
    if a.cmd == "catalog":
        cat = Catalog()
        print("Platforms:")
        for k, p in cat.platforms.items():
            n = p["backend_nic"]
            print("  %-14s %-6s %-45s %dx%dG back-end" % (k, p["vendor"], p["name"], n["count"], n["speed"]))
        print("Switches:")
        for sw in cat.switches.values():
            print("  %-11s %-10s %s" % (sw.model, sw.generation, sw.description))
        return 0
    if a.cmd != "design":
        ap.print_help()
        return 1

    with open(a.input) as fh:
        cfg = yaml.safe_load(fh) or {}
    d = run_design(cfg, Catalog(prices_path=a.prices))
    if not d["ok"]:
        print("Design error: %s" % d["error"], file=sys.stderr)
        return 2
    s = d["summary"]
    print("%s — %d GPUs, %d nodes, %d compute racks" % (s["platform"], s["gpus"], s["nodes"], s["compute_racks"]))
    print("Back-end: %d plane(s), %d-tier, %.1f Tb/s" % (s["backend_planes"], s["backend_tiers"],
                                                         s["backend_bandwidth_tbps"]))
    print("Switches: %d  (%s)" % (s["switch_count"], ", ".join("%s x%d" % kv for kv in s["switches_by_model"].items())))
    print("Optics: %d   Cables: %d   Network racks: %d" % (s["optics_total"], s["cables_total"], s["network_racks"]))
    g = d["growth"]
    print("SU: %d nodes = %g racks = %d GPUs, %d SU(s); phases: %s" % (
        g["su"]["su_nodes"], g["su"]["su_racks"], g["su"]["su_gpus"], g["su"]["num_su"],
        ", ".join("%s +%d SU" % (p["name"], p["sus_added"]) for p in g["phases"])))
    for c in d["checks"]:
        if not c["ok"]:
            print("FAIL: %s — %s" % (c["check"], c["detail"]))
    for f in write_outputs(d, a.out):
        print("  wrote", f)
    return 0 if s["checks_passed"] else 3
