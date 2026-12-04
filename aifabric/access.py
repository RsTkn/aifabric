"""Access requests, set-password links and the admin API (used by server.Handler).

Public (no session):
  POST /api/access/request       {name, email, team, reason}  -> email to the admins
  POST /api/access/forgot        {email}                      -> reset link by email (same answer either way)
  POST /api/access/token         {token}                      -> {ok, user, display} for the set-password page
  POST /api/access/set-password  {token, password}            -> password set, signed in
Admin (session with role admin):
  GET  /api/admin/state                                       -> requests, users, mail status
  POST /api/admin/request        {id, action: approve|reject, note}
  POST /api/admin/user           {name, action: reset|disable|enable|delete|role, role}
"""
from __future__ import annotations

import json
import re
import time

from .auth import MIN_PASSWORD, RESET_TTL, ROLES, WELCOME_TTL, RequestStore, Throttle, UserStore

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
REQUEST_LIMIT = Throttle(5, 3600)          # access requests per client IP per hour
FORGOT_IP_LIMIT = Throttle(10, 3600)       # reset requests per client IP per hour
FORGOT_USER_LIMIT = Throttle(3, 3600)      # reset emails per account per hour


def _field(body, key, limit):
    return " ".join(str(body.get(key) or "").split())[:limit]


def _json(h, code, obj, extra=None):
    """Send a JSON reply; True tells the caller the route was handled."""
    h._send(code, json.dumps(obj), extra=extra)
    return True


# ------------------------------------------------------------------------------------ public
def public_post(h, path, body):
    store: UserStore = h.auth.store
    if path == "/api/access/request":
        name, email = _field(body, "name", 100), _field(body, "email", 200).lower()
        team, reason = _field(body, "team", 100), _field(body, "reason", 1000)
        if not name or not EMAIL_RE.match(email):
            return _json(h, 400, {"error": "Enter your name and a valid work email."})
        if not h.mailer.cfg.domain_ok(email):
            return _json(h, 400, {"error": "Use your work email (%s)." % ", ".join(
                "@" + d for d in h.mailer.cfg.domains)})
        if not REQUEST_LIMIT.allow(h._client_ip()):
            return _json(h, 429, {"error": "Too many requests from this computer. Try again later."})
        existing = store.resolve(email)
        if existing and not store.load()[existing].get("disabled"):
            return _json(h, 200, {"ok": True, "existing": True,
                                  "message": "You already have an account. Sign in, or use \"Forgot password\"."})
        rid, new = h.requests.add(name, email, team, reason, h._client_ip())
        if new:
            h.mailer.request_received(h.requests.load()[rid], rid)
        return _json(h, 200, {"ok": True, "message": "Request sent. You will get an email when it is approved."})

    if path == "/api/access/forgot":
        email = _field(body, "email", 200).lower()
        ok_msg = {"ok": True, "message": "If an account uses that email, a reset link is on its way."}
        if not EMAIL_RE.match(email):
            return _json(h, 400, {"error": "Enter the email address of your account."})
        if not FORGOT_IP_LIMIT.allow(h._client_ip()):
            return _json(h, 429, {"error": "Too many requests from this computer. Try again later."})
        n = store.resolve(email)
        u = store.load().get(n) if n else None
        if u and u.get("email") and not u.get("disabled") and FORGOT_USER_LIMIT.allow(n):
            token = store.issue_token(n, RESET_TTL, "reset")
            h.mailer.reset(u.get("display") or n, u["email"], n, token, RESET_TTL // 3600)
        return _json(h, 200, ok_msg)                  # same answer whether or not the account exists

    if path == "/api/access/token":
        hit = store.token_user(str(body.get("token") or ""))
        if not hit:
            return _json(h, 410, {"error": "This link has expired or was already used. Ask for a new one."})
        n, u = hit
        return _json(h, 200, {"ok": True, "user": n, "display": u.get("display") or n,
                              "purpose": (u.get("token") or {}).get("purpose", "reset"), "min": MIN_PASSWORD})

    if path == "/api/access/set-password":
        try:
            n = store.consume_token(str(body.get("token") or ""), str(body.get("password") or ""))
        except ValueError as e:
            return _json(h, 400, {"error": str(e)})
        if not n:
            return _json(h, 410, {"error": "This link has expired or was already used. Ask for a new one."})
        h.auth.drop_user(n)                           # old sessions end with the old password
        token, ttl = h.auth.start_session(n)
        return _json(h, 200, {"ok": True, "user": n}, extra={"Set-Cookie": h._cookie(token, None)})
    return None


# ------------------------------------------------------------------------------------ admin
def _user_row(n, u):
    t = u.get("token") or {}
    return {"name": n, "display": u.get("display") or "", "email": u.get("email") or "",
            "role": UserStore.role_of(u), "disabled": bool(u.get("disabled")), "created": u.get("created"),
            "has_password": bool(u.get("hash")),
            "link_expires": t.get("expires") if t.get("expires", 0) > time.time() else None}


def admin_state(h):  # GET
    reqs = h.requests.load()
    rows = sorted(({"id": k, **v} for k, v in reqs.items()),
                  key=lambda r: (r["status"] != "pending", -(r.get("created") or 0)))
    users = h.auth.store.load()
    cfg = h.mailer.cfg
    return _json(h, 200, {
        "requests": rows[:200],
        "users": sorted((_user_row(n, u) for n, u in users.items()), key=lambda r: r["name"].lower()),
        "mail": {"enabled": cfg.enabled, "host": cfg.host, "sender": cfg.sender, "admins": cfg.admins,
                 "public_url": cfg.public_url, "domains": cfg.domains,
                 "errors": [{"to": e[0], "subject": e[1], "error": e[2]} for e in h.mailer.errors[-5:]]}})


def _link_reply(h, n, u, token, ttl, sent):
    link = h.mailer.link("/set-password.html#" + token)
    if not h.mailer.cfg.public_url:                       # relative link: the admin page makes it absolute
        link = "/set-password.html#" + token
    return {"ok": True, "user": n, "email": u.get("email"), "link": link, "emailed": sent, "hours": ttl // 3600}


def admin_post(h, me, path, body):
    store: UserStore = h.auth.store
    if path == "/api/admin/request":
        rid, action = str(body.get("id") or ""), body.get("action")
        req = h.requests.load().get(rid)
        if not req or req["status"] != "pending":
            return _json(h, 404, {"error": "No pending request with that id."})
        if action == "reject":
            h.requests.decide(rid, "rejected", me)
            sent = h.mailer.rejected(req["name"], req["email"], _field(body, "note", 500))
            return _json(h, 200, {"ok": True, "emailed": sent})
        if action != "approve":
            return _json(h, 400, {"error": "action must be approve or reject"})
        n = store.resolve(req["email"]) or req["email"]
        store.create(n, req["name"], req["email"], "user")
        token = store.issue_token(n, WELCOME_TTL, "welcome")
        h.requests.decide(rid, "approved", me)
        sent = h.mailer.welcome(req["name"], req["email"], n, token, WELCOME_TTL // 3600)
        return _json(h, 200, _link_reply(h, n, store.load()[n], token, WELCOME_TTL, sent))

    if path == "/api/admin/user":
        n, action = str(body.get("name") or ""), body.get("action")
        users = store.load()
        u = users.get(n)
        if not u:
            return _json(h, 404, {"error": "No such user."})
        admins = [k for k, v in users.items() if UserStore.role_of(v) == "admin" and not v.get("disabled")]
        if n == me and action in ("disable", "delete", "role"):
            return _json(h, 400, {"error": "You cannot disable, delete or change the role of your own account."})
        if action == "reset":
            if not u.get("email"):
                return _json(h, 400, {"error": "This user has no email address; use the CLI: user passwd."})
            ttl = WELCOME_TTL if not u.get("hash") else RESET_TTL * 12
            token = store.issue_token(n, ttl, "welcome" if not u.get("hash") else "reset")
            sent = (h.mailer.welcome if not u.get("hash") else h.mailer.reset)(
                u.get("display") or n, u["email"], n, token, ttl // 3600)
            return _json(h, 200, _link_reply(h, n, u, token, ttl, sent))
        if action in ("disable", "enable"):
            store.patch(n, disabled=True if action == "disable" else None)
            if action == "disable":
                h.auth.drop_user(n)
            return _json(h, 200, {"ok": True})
        if action == "delete":
            store.delete(n)
            h.auth.drop_user(n)
            return _json(h, 200, {"ok": True})
        if action == "role":
            role = body.get("role")
            if role not in ROLES:
                return _json(h, 400, {"error": "role must be admin or user"})
            if role == "user" and n in admins and len(admins) <= 1:
                return _json(h, 400, {"error": "Keep at least one admin."})
            store.patch(n, role=role)
            return _json(h, 200, {"ok": True})
        return _json(h, 400, {"error": "Unknown action."})
    return None


def new_request_store(users: UserStore) -> RequestStore:
    import os
    return RequestStore(os.path.join(os.path.dirname(os.path.abspath(users.path)), "requests.local.json"))
