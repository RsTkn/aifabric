"""Command line: python -m aifabric design.yaml [-o out/] | serve | catalog"""
from __future__ import annotations

import argparse
import os
import sys

import yaml

from .catalog import Catalog
from .design import run_design


def write_outputs(d, out_dir: str, topology=()) -> list:
    from .export.report import bom_csv, to_json, to_markdown
    from .export.svg import all_svgs
    from .export.xlsx import bom_summary_xlsx, to_xlsx
    os.makedirs(out_dir, exist_ok=True)
    from .export import file_stem
    slug = file_stem(d["config"])
    files = []

    def put(name, data, mode="w"):
        p = os.path.join(out_dir, "%s-%s" % (slug, name))
        with open(p, mode) as fh:
            fh.write(data)
        files.append(p)

    put("bom.xlsx", to_xlsx(d), "wb")
    put("bom-summary.xlsx", bom_summary_xlsx(d), "wb")
    put("design.md", to_markdown(d))
    put("bom.csv", bom_csv(d))
    put("design.json", to_json(d))
    for net, svg in all_svgs(d).items():
        put("topology-%s.svg" % net, svg)
    if topology:
        from .export.deck import topology_pdf, topology_pptx
        for fmt in dict.fromkeys(topology):          # keep order, drop repeats
            put("topology.%s" % fmt, (topology_pdf if fmt == "pdf" else topology_pptx)(d), "wb")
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


def user_cmd(a) -> int:
    import getpass
    from .auth import UserStore
    store = UserStore(a.users) if a.users else UserStore()
    users = store.load()
    if a.action == "list":
        for n, u in sorted(users.items()):
            print("  %-30s %-5s %-30s %s%s" % (n, UserStore.role_of(u), u.get("email", ""), u.get("display", ""),
                                             "  (disabled)" if u.get("disabled") else ""))
        print("%d user(s) in %s" % (len(users), store.path))
        return 0
    if not a.name:
        print("user %s needs a name" % a.action, file=sys.stderr)
        return 1
    if a.action == "del":
        if not store.delete(a.name):
            print("no such user: %s" % a.name, file=sys.stderr)
            return 1
        print("deleted %s" % a.name)
        return 0
    if a.action == "add" and a.name in users:
        print("%s already exists (use `user passwd`)" % a.name, file=sys.stderr)
        return 1
    if a.action == "passwd" and a.name not in users:
        print("no such user: %s" % a.name, file=sys.stderr)
        return 1
    pw = os.environ.get("AIFABRIC_PASSWORD")      # for scripted setup
    if pw is None:
        pw = getpass.getpass("Password for %s: " % a.name)
        if pw != getpass.getpass("Repeat password: "):
            print("passwords do not match", file=sys.stderr)
            return 1
    try:
        store.set_password(a.name, pw, a.display,
                           a.role or ("admin" if a.action == "add" else None), a.email.lower() if a.email else None)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    print("%s %s in %s" % ("added" if a.action == "add" else "updated", a.name, store.path))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="aifabric", description="AI network fabric design + BOM generator")
    sub = ap.add_subparsers(dest="cmd")
    g = sub.add_parser("design", help="generate a design from a YAML file")
    g.add_argument("input")
    g.add_argument("-o", "--out", default="out")
    g.add_argument("--prices", help="YAML price list (see aifabric/data/prices.yaml)")
    g.add_argument("--topology", action="append", choices=["pdf", "pptx"], default=[],
                   help="also export every topology diagram as a PDF and/or PowerPoint (repeatable)")
    s = sub.add_parser("serve", help="run the web UI")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--users", help="user file (default users.local.json or $AIFABRIC_USERS)")
    s.add_argument("--no-auth", action="store_true", help="allow serving without a login on a non-local host")
    s.add_argument("--secure-cookie", action="store_true", help="mark the session cookie Secure (behind HTTPS)")
    s.add_argument("--smtp-host", help="SMTP relay for access emails ($AIFABRIC_SMTP_HOST)")
    s.add_argument("--mail-from", help="From address ($AIFABRIC_MAIL_FROM)")
    s.add_argument("--admin-email", help="where access requests are sent ($AIFABRIC_ADMIN_EMAIL)")
    s.add_argument("--public-url", help="base URL for links in emails ($AIFABRIC_PUBLIC_URL)")
    mt = sub.add_parser("mail-test", help="send a test email with the configured relay")
    mt.add_argument("to")
    mt.add_argument("--smtp-host")
    mt.add_argument("--mail-from")
    sub.add_parser("catalog", help="list platforms and switches")
    u = sub.add_parser("user", help="manage web UI sign-in users")
    u.add_argument("action", choices=["add", "passwd", "del", "list"])
    u.add_argument("name", nargs="?")
    u.add_argument("--display", help="display name shown in the UI")
    u.add_argument("--email", help="email address (sign-in name and password-reset address)")
    u.add_argument("--role", choices=["admin", "user"], help="admin can approve access requests (add default: admin)")
    u.add_argument("--users", help="user file (default users.local.json or $AIFABRIC_USERS)")

    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in ("design", "serve", "catalog", "user", "mail-test", "-h", "--help"):
        argv.insert(0, "design")          # `python -m aifabric file.yaml` shorthand
    a = ap.parse_args(argv)

    if a.cmd == "serve":
        from .server import serve
        from .mail import MailConfig
        serve(a.host, a.port, a.users, a.no_auth, a.secure_cookie,
              MailConfig(host=a.smtp_host, sender=a.mail_from, admin=a.admin_email, public_url=a.public_url))
        return 0
    if a.cmd == "mail-test":
        from .mail import MailConfig, Mailer
        m = Mailer(MailConfig(host=a.smtp_host, sender=a.mail_from))
        try:
            m.send_now([a.to], "AI Fabric Designer test email",
                       "This is a test email from AI Fabric Designer on %s.\nIf you can read it, the relay works.\n"
                       % __import__("socket").getfqdn())
        except Exception as e:
            print("mail-test failed via %s:%d: %s" % (m.cfg.host or "(no host)", m.cfg.port, e), file=sys.stderr)
            return 2
        print("sent to %s via %s:%d from %s" % (a.to, m.cfg.host, m.cfg.port, m.cfg.sender))
        return 0
    if a.cmd == "user":
        return user_cmd(a)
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
    if d["networks"]["backend"].get("skipped") == "single_rack":
        print("Back-end: not needed (single rack, all GPUs in one scale-up domain)")
    else:
        print("Back-end: %d plane(s), %d-tier, %.1f Tb/s" % (s["backend_planes"], s["backend_tiers"],
                                                             s["backend_bandwidth_tbps"]))
    print("Switches: %d  (%s)" % (s["switch_count"], ", ".join("%s x%d" % kv for kv in s["switches_by_model"].items())))
    print("Optics: %d   Cables: %d   Network racks: %d" % (s["optics_total"], s["cables_total"], s["network_racks"]))
    g = d["growth"]
    print("SU: %d nodes = %g racks = %d GPUs, %d SU(s); phases: %s" % (
        g["su"]["su_nodes"], g["su"]["su_racks"], g["su"]["su_gpus"], g["su"]["num_su"],
        ", ".join("%s +%d rack(s)/+%d node(s) [%d SU]" % (p["name"], p["racks_added"], p["nodes_added"], p["sus_cum"])
                  for p in g["phases"])))
    for c in d["checks"]:
        if not c["ok"]:
            print("FAIL: %s — %s" % (c["check"], c["detail"]))
    try:
        files = write_outputs(d, a.out, a.topology)
    except RuntimeError as e:               # ExportUnavailable: CairoSVG / python-pptx missing
        print("Export error: %s" % e, file=sys.stderr)
        return 2
    for f in files:
        print("  wrote", f)
    return 0 if s["checks_passed"] else 3
