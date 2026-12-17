"""Tiny stdlib web server: static UI + JSON API over the same design engine.

GET  /                      web UI
GET  /api/catalog           platforms + switches
POST /api/design            body = design config (JSON) -> design JSON + SVGs + markdown
POST /api/export/<fmt>      fmt = xlsx | bom-summary | csv | md | json -> file download
POST /api/export/topology-<pdf|pptx>[?nets=backend,oob]   topology diagrams as a PDF or PowerPoint
GET  /login                 sign-in page (when users exist in the user file)
GET  /api/session           {"auth": bool, "user": name|null, "display": str}
POST /api/login             {"username", "password", "remember"} -> session cookie
POST /api/logout            ends the session
/api/access/*, /api/admin/* access requests, set-password links and the admin page (see access.py)
"""
from __future__ import annotations

import json
import os
import re
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import access
from .auth import COOKIE, Auth, UserStore
from .mail import Mailer, MailConfig
from .catalog import Catalog
from .design import DEFAULTS, run_design
from .export import file_stem
from .export.report import bom_csv, to_json, to_markdown
from .export.svg import all_svgs
from .export.xlsx import bom_summary_xlsx, to_xlsx

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
STATIC = {".html": "text/html; charset=utf-8", ".js": "application/javascript", ".css": "text/css",
          ".svg": "image/svg+xml"}
MAX_BODY = 1 << 20
PUBLIC = {"/login.html", "/login.css", "/login.js", "/style.css", "/request.html", "/forgot.html",
          "/set-password.html", "/access.js", "/fabric-art.js"}   # served without a session
ADMIN_ONLY = {"/admin.html"}


class Handler(BaseHTTPRequestHandler):
    catalog = Catalog()
    auth = Auth(UserStore())
    requests = access.new_request_store(auth.store)
    mailer = Mailer(MailConfig(host=""))         # email off until serve() configures it
    secure_cookie = False

    def log_message(self, fmt, *args):  # quieter console
        pass

    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    # ---- auth helpers -------------------------------------------------------------------------
    def _token(self):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie") or "")
        except Exception:
            return None
        return c[COOKIE].value if COOKIE in c else None

    def _user(self):
        """Signed-in user name, "" when auth is off, None when a sign-in is required."""
        if not self.auth.enabled:
            return ""
        user = self.auth.user_for(self._token())
        u = self.auth.store.load().get(user) if user else None
        if user and (not u or u.get("disabled")):            # deleted or disabled since signing in
            self.auth.drop_user(user)
            return None
        return user

    def _is_admin(self, user):
        if user == "":                                       # auth off (no users): local use, no admin page
            return False
        u = self.auth.store.load().get(user or "")
        return bool(u) and UserStore.role_of(u) == "admin"

    def _cookie(self, value, max_age):
        parts = ["%s=%s" % (COOKIE, value), "Path=/", "HttpOnly", "SameSite=Strict"]
        if max_age is not None:
            parts.append("Max-Age=%d" % max_age)
        if self.secure_cookie or self.headers.get("X-Forwarded-Proto") == "https":
            parts.append("Secure")
        return "; ".join(parts)

    def _same_origin(self):
        """Reject cross-site POSTs (CSRF) on top of the SameSite cookie."""
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or ""
        return origin.split("://", 1)[-1] == host

    def _client_ip(self):
        """Caller's address; behind a local reverse proxy (nginx) use the X-Real-IP it sets."""
        peer = self.client_address[0]
        real = (self.headers.get("X-Real-IP") or "").strip()
        return real if real and peer in ("127.0.0.1", "::1") else peer

    def _redirect(self, where):
        self.send_response(302)
        self.send_header("Location", where)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?")[0]
        user = self._user()
        if path == "/api/session":
            u = self.auth.store.load().get(user or "", {})
            return self._send(200, json.dumps({"auth": self.auth.enabled, "user": user or None,
                                               "display": u.get("display") or user or "",
                                               "role": UserStore.role_of(u) if user else None}))
        if path in ("/login", "/login.html"):
            if user is not None:
                return self._redirect("/")
            path = "/login.html"
        elif path not in PUBLIC and user is None:
            if path.startswith("/api/"):
                return self._send(401, '{"error":"sign-in required"}')
            from urllib.parse import quote
            return self._redirect("/login?next=" + quote(path))
        if (path in ADMIN_ONLY or path.startswith("/api/admin/")) and not self._is_admin(user):
            return self._send(403, '{"error":"admins only"}') if path.startswith("/api/") else self._redirect("/")
        if path == "/api/admin/state":
            return access.admin_state(self)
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

    def _login(self, n):
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            name, pw = str(body.get("username", "")).strip(), str(body.get("password", ""))
        except (ValueError, AttributeError):
            return self._send(400, '{"error":"invalid JSON"}')
        if not self.auth.enabled:
            return self._send(200, '{"ok":true,"user":null}')
        if not name or not pw:
            return self._send(400, json.dumps({"error": "Enter your username and password."}))
        try:
            token, ttl, name, rec = self.auth.login(name, pw, self._client_ip(), bool(body.get("remember")))
        except PermissionError as e:
            return self._send(401, json.dumps({"error": str(e)}))
        return self._send(200, json.dumps({"ok": True, "user": name, "display": rec.get("display") or name}),
                          extra={"Set-Cookie": self._cookie(token, ttl if body.get("remember") else None)})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        path = self.path.split("?")[0]
        if not self._same_origin():
            return self._send(403, '{"error":"cross-origin request refused"}')
        if n > MAX_BODY:
            return self._send(413, '{"error":"body too large"}')
        if path == "/api/login":
            return self._login(n)
        if path == "/api/logout":
            self.auth.logout(self._token())
            return self._send(200, '{"ok":true}', extra={"Set-Cookie": self._cookie("", 0)})
        if path.startswith("/api/access/") or path.startswith("/api/admin/"):
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._send(400, '{"error":"invalid JSON"}')
            if path.startswith("/api/access/"):
                if not self.auth.enabled:
                    return self._send(404, '{"error":"sign-in is not enabled on this server"}')
                return access.public_post(self, path, body) or self._send(404, '{"error":"not found"}')
            me = self._user()
            if me is None:
                return self._send(401, '{"error":"sign-in required"}')
            if not self._is_admin(me):
                return self._send(403, '{"error":"admins only"}')
            return access.admin_post(self, me, path, body) or self._send(404, '{"error":"not found"}')
        if self._user() is None:
            return self._send(401, '{"error":"sign-in required"}')
        try:
            cfg = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, '{"error":"invalid JSON"}')
        d = run_design(cfg, self.catalog)
        if not d["ok"]:
            return self._send(422, json.dumps({"ok": False, "error": d["error"]}))
        if path == "/api/design":
            d["svgs"] = all_svgs(d)
            from .cabling import cabling_plan
            d["cabling"] = cabling_plan(d)
            d["markdown"] = to_markdown(d)
            if d["networks"]["backend"].get("enabled"):
                from .portmap import preview
                d["portmap"] = preview(d)
            return self._send(200, to_json(d))
        m = re.match(r"^/api/export/(portmap-nic|portmap-fabric)$", path)
        if m and d["networks"]["backend"].get("enabled"):
            from .portmap import BackendPortMap, NIC_COLS, FAB_COLS, to_csv
            pm = BackendPortMap(d)
            slug = file_stem(d["config"])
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
        m = re.match(r"^/api/export/topology-(pdf|pptx)$", path)
        if m:
            from .export.deck import ExportUnavailable, topology_pdf, topology_pptx
            from urllib.parse import parse_qs, urlparse
            nets = [x for x in (parse_qs(urlparse(self.path).query).get("nets") or [""])[0].split(",") if x] or None
            slug = file_stem(d["config"])
            try:
                if m.group(1) == "pdf":
                    body, ctype = topology_pdf(d, nets), "application/pdf"
                else:
                    body = topology_pptx(d, nets)
                    ctype = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            except ExportUnavailable as e:
                return self._send(501, json.dumps({"error": str(e)}))
            fname = "%s-topology.%s" % (slug, m.group(1))
            return self._send(200, body, ctype, {"Content-Disposition": 'attachment; filename="%s"' % fname})
        m = re.match(r"^/api/export/(xlsx|bom-summary|csv|md|json)$", path)
        if m:
            fmt = m.group(1)
            slug = file_stem(d["config"])
            body, ctype, fname = {
                "xlsx": (lambda: to_xlsx(d), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                         "%s-bom.xlsx" % slug),
                "bom-summary": (lambda: bom_summary_xlsx(d),
                                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                "%s-bom-summary.xlsx" % slug),
                "csv": (lambda: bom_csv(d), "text/csv", "%s-bom.csv" % slug),
                "md": (lambda: to_markdown(d), "text/markdown", "%s-design.md" % slug),
                "json": (lambda: to_json(d), "application/json", "%s-design.json" % slug),
            }[fmt]
            return self._send(200, body(), ctype, {"Content-Disposition": 'attachment; filename="%s"' % fname})
        self._send(404, '{"error":"not found"}')


LOOPBACK = ("127.0.0.1", "localhost", "::1")


def serve(host="127.0.0.1", port=8080, users_file=None, no_auth=False, secure_cookie=False, mail=None):
    store = UserStore(users_file) if users_file else UserStore()
    Handler.auth = Auth(store)
    Handler.requests = access.new_request_store(store)
    Handler.mailer = Mailer(mail or MailConfig())
    Handler.secure_cookie = secure_cookie
    cfg = Handler.mailer.cfg
    print("Email: %s" % ("via %s:%d from %s, requests to %s, links %s" % (
        cfg.host, cfg.port, cfg.sender, ", ".join(cfg.admins) or "(no admin email)", cfg.public_url or "(relative)")
        if cfg.enabled else "off (set AIFABRIC_SMTP_HOST / AIFABRIC_MAIL_FROM); set-password links show on /admin.html"))
    if Handler.auth.enabled:
        print("Sign-in required: %d user(s) in %s" % (len(store.load()), store.path))
    elif host not in LOOPBACK and not no_auth:
        raise SystemExit("Refusing to serve on %s without a login. Add a user first:\n"
                         "  python3 -m aifabric user add <name>\n"
                         "or pass --no-auth to serve it open (trusted networks only)." % host)
    else:
        print("No users in %s: the UI is open (add one with `python3 -m aifabric user add <name>`)" % store.path)
    httpd = ThreadingHTTPServer((host, port), Handler)
    print("AI fabric designer UI on http://%s:%d  (Ctrl+C to stop)" % (host, port))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
