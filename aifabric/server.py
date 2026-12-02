"""Tiny stdlib web server: static UI + JSON API over the same design engine.

GET  /                      web UI
GET  /api/catalog           platforms + switches
POST /api/design            body = design config (JSON) -> design JSON + SVGs + markdown
POST /api/export/<fmt>      fmt = xlsx | csv | md | json -> file download
"""
from __future__ import annotations

import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .catalog import Catalog
from .design import DEFAULTS, run_design
from .export.report import bom_csv, to_json, to_markdown
from .export.svg import all_svgs
from .export.xlsx import to_xlsx

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
STATIC = {".html": "text/html; charset=utf-8", ".js": "application/javascript", ".css": "text/css",
          ".svg": "image/svg+xml"}
MAX_BODY = 1 << 20


class Handler(BaseHTTPRequestHandler):
    catalog = Catalog()

    def log_message(self, fmt, *args):  # quieter console
        pass

    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/catalog":
            data = self.catalog.summary()
            data["defaults"] = DEFAULTS
            return self._send(200, json.dumps(data))
        if path == "/":
            path = "/index.html"
        name = os.path.basename(path)
        full = os.path.join(WEB_DIR, name)
        ext = os.path.splitext(name)[1]
        if ext in STATIC and os.path.isfile(full):
            with open(full, "rb") as fh:
                return self._send(200, fh.read(), STATIC[ext])
        self._send(404, '{"error":"not found"}')

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            return self._send(413, '{"error":"body too large"}')
        try:
            cfg = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, '{"error":"invalid JSON"}')
        d = run_design(cfg, self.catalog)
        if not d["ok"]:
            return self._send(422, json.dumps({"ok": False, "error": d["error"]}))
        path = self.path.split("?")[0]
        if path == "/api/design":
            d["svgs"] = all_svgs(d)
            d["markdown"] = to_markdown(d)
            if d["networks"]["backend"].get("enabled"):
                from .portmap import preview
                d["portmap"] = preview(d)
            return self._send(200, to_json(d))
        m = re.match(r"^/api/export/(portmap-nic|portmap-fabric)$", path)
        if m and d["networks"]["backend"].get("enabled"):
            from .portmap import BackendPortMap, NIC_COLS, FAB_COLS, to_csv
            pm = BackendPortMap(d)
            slug = re.sub(r"[^a-z0-9]+", "-", d["config"]["project"]["name"].lower()).strip("-") or "design"
            rn, rf, cn, cf = pm.nic_rows(), pm.fabric_rows(), NIC_COLS, FAB_COLS
            if d.get("layout") and "options" in d["layout"]:
                from .layout import (Layout, nic_rows_with_lengths, fabric_rows_with_lengths, NIC_LEN_COLS,
                                     FAB_LEN_COLS)
                lay = Layout(d, self.catalog)
                rn, rf = nic_rows_with_lengths(lay), fabric_rows_with_lengths(lay)
                cn, cf = NIC_COLS + NIC_LEN_COLS, FAB_COLS + FAB_LEN_COLS
            if m.group(1) == "portmap-nic":
                body, fname = to_csv(cn, rn), "%s-portmap-nic-leaf.csv" % slug
            else:
                body, fname = to_csv(cf, rf), "%s-portmap-fabric.csv" % slug
            return self._send(200, body, "text/csv", {"Content-Disposition": 'attachment; filename="%s"' % fname})
        m = re.match(r"^/api/export/(xlsx|csv|md|json)$", path)
        if m:
            fmt = m.group(1)
            slug = re.sub(r"[^a-z0-9]+", "-", d["config"]["project"]["name"].lower()).strip("-") or "design"
            body, ctype, fname = {
                "xlsx": (lambda: to_xlsx(d), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                         "%s-bom.xlsx" % slug),
                "csv": (lambda: bom_csv(d), "text/csv", "%s-bom.csv" % slug),
                "md": (lambda: to_markdown(d), "text/markdown", "%s-design.md" % slug),
                "json": (lambda: to_json(d), "application/json", "%s-design.json" % slug),
            }[fmt]
            return self._send(200, body(), ctype, {"Content-Disposition": 'attachment; filename="%s"' % fname})
        self._send(404, '{"error":"not found"}')


def serve(host="127.0.0.1", port=8080):
    httpd = ThreadingHTTPServer((host, port), Handler)
    print("AI fabric designer UI on http://%s:%d  (Ctrl+C to stop)" % (host, port))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
