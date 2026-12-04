import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

from aifabric import auth
from aifabric.access import FORGOT_IP_LIMIT, FORGOT_USER_LIMIT, REQUEST_LIMIT
from aifabric.auth import Auth, RequestStore, UserStore, hash_password, verify_password
from aifabric.mail import Mailer, MailConfig
from aifabric.server import Handler


class FakeMailer(Mailer):
    """Captures messages instead of sending them."""

    def __init__(self, cfg):
        super().__init__(cfg)
        self.outbox = []

    def send(self, to, subject, text):
        to = [t for t in to if t]
        if not self.cfg.enabled or not to:
            return False
        self.outbox.append({"to": to, "subject": subject, "text": text})
        return True


class PasswordTest(unittest.TestCase):
    def test_hash_roundtrip(self):
        h = hash_password("correct horse", iterations=1000)
        self.assertTrue(verify_password("correct horse", h))
        self.assertFalse(verify_password("wrong", h))
        self.assertFalse(verify_password("x", "garbage"))

    def test_short_password_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                UserStore(os.path.join(d, "u.json")).set_password("a", "short")


class ServerAuthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = UserStore(os.path.join(self.tmp.name, "users.json"))
        Handler.auth = Auth(self.store)
        Handler.requests = RequestStore(os.path.join(self.tmp.name, "requests.json"))
        Handler.mailer = FakeMailer(MailConfig(host="relay.test", sender="AIF <owner@example.com>",
                                               admin="owner@example.com", public_url="http://aif.test",
                                               domains="example.com"))
        for t in (REQUEST_LIMIT, FORGOT_IP_LIMIT, FORGOT_USER_LIMIT):
            t.hits.clear()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def req(self, method, path, body=None, cookie=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if body is not None:
            h["Content-Type"] = "application/json"
        if cookie:
            h["Cookie"] = cookie
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def login(self, user="alice", pw="s3cret-pass", **kw):
        r, data = self.req("POST", "/api/login", {"username": user, "password": pw}, **kw)
        ck = (r.getheader("Set-Cookie") or "").split(";")[0]
        return r, json.loads(data), ck

    def test_open_without_users(self):
        r, _ = self.req("GET", "/")
        self.assertEqual(r.status, 200)
        r, data = self.req("GET", "/api/session")
        self.assertFalse(json.loads(data)["auth"])

    def test_login_flow(self):
        self.store.set_password("alice", "s3cret-pass", "Alice A")
        r, _ = self.req("GET", "/")
        self.assertEqual(r.status, 302)
        self.assertTrue(r.getheader("Location").startswith("/login"))
        self.assertEqual(self.req("GET", "/api/catalog")[0].status, 401)
        self.assertEqual(self.req("POST", "/api/design", {})[0].status, 401)
        self.assertEqual(self.req("GET", "/login")[0].status, 200)
        self.assertEqual(self.req("GET", "/login.js")[0].status, 200)

        r, data, _ = self.login(pw="nope-nope")
        self.assertEqual(r.status, 401)
        self.assertIn("Incorrect", data["error"])

        r, data, ck = self.login()
        self.assertEqual(r.status, 200)
        self.assertEqual(data["display"], "Alice A")
        self.assertIn("HttpOnly", r.getheader("Set-Cookie"))
        self.assertIn("SameSite=Strict", r.getheader("Set-Cookie"))
        self.assertEqual(self.req("GET", "/api/catalog", cookie=ck)[0].status, 200)
        self.assertEqual(self.req("GET", "/login", cookie=ck)[0].status, 302)
        r, data = self.req("GET", "/api/session", cookie=ck)
        self.assertEqual(json.loads(data)["user"], "alice")

        self.assertEqual(self.req("POST", "/api/logout", cookie=ck)[0].status, 200)
        self.assertEqual(self.req("GET", "/api/catalog", cookie=ck)[0].status, 401)

    def test_deleted_user_loses_session(self):
        self.store.set_password("alice", "s3cret-pass")
        self.store.set_password("bob", "s3cret-pass")
        _, _, ck = self.login()
        self.store.delete("alice")
        self.assertEqual(self.req("GET", "/api/catalog", cookie=ck)[0].status, 401)

    def test_lockout(self):
        self.store.set_password("alice", "s3cret-pass")
        for _ in range(auth.MAX_FAILS):
            self.login(pw="wrong-wrong")
        r, data, _ = self.login()          # right password, but locked out
        self.assertEqual(r.status, 401)
        self.assertIn("Too many", data["error"])

    def test_lockout_is_per_client_behind_proxy(self):
        self.store.set_password("alice", "s3cret-pass")
        for _ in range(auth.MAX_FAILS):
            self.login(pw="wrong-wrong", headers={"X-Real-IP": "10.9.9.9"})
        r, data, _ = self.login(headers={"X-Real-IP": "10.9.9.9"})
        self.assertIn("Too many", data["error"])
        r, _, _ = self.login(headers={"X-Real-IP": "10.1.1.1"})      # another user of the same account
        self.assertEqual(r.status, 200)

    def test_cross_origin_post_refused(self):
        self.store.set_password("alice", "s3cret-pass")
        r, _, _ = self.login(headers={"Origin": "http://evil.example"})
        self.assertEqual(r.status, 403)


    # ---- access requests, admin approval, set-password links ----------------------------------
    def post(self, path, body, ck=None):
        r, data = self.req("POST", path, body, cookie=ck)
        return r, json.loads(data or b"{}")

    def admin_cookie(self):
        self.store.set_password("boss", "s3cret-pass", "Boss", "admin", "boss@example.com")
        return self.login("boss")[2]

    def link_token(self, text):
        import re
        return re.search(r"set-password\.html#(\S+)", text).group(1)

    def test_request_approve_set_password_flow(self):
        ck = self.admin_cookie()
        out = Handler.mailer.outbox
        r, data = self.post("/api/access/request", {"name": "Dana Lee", "email": "Dana@Example.com",
                                                    "team": "Net eng", "reason": "Helios design"})
        self.assertEqual(r.status, 200)
        self.assertEqual(out[-1]["to"], ["owner@example.com"])
        self.assertIn("dana@example.com", out[-1]["text"])
        self.assertIn("http://aif.test/admin.html#req-", out[-1]["text"])
        n = len(out)
        self.post("/api/access/request", {"name": "Dana Lee", "email": "dana@example.com"})   # duplicate
        self.assertEqual(len(out), n)                                                       # no second email

        r, st = self.req("GET", "/api/admin/state", cookie=ck)
        reqs = json.loads(st)["requests"]
        self.assertEqual([x["status"] for x in reqs], ["pending"])
        r, data = self.post("/api/admin/request", {"id": reqs[0]["id"], "action": "approve"}, ck)
        self.assertEqual(r.status, 200)
        self.assertTrue(data["emailed"])
        self.assertEqual(out[-1]["to"], ["dana@example.com"])
        self.assertNotIn("password:", out[-1]["text"].lower())          # a link, never a password
        token = self.link_token(out[-1]["text"])
        self.assertTrue(data["link"].endswith(token))

        self.assertEqual(self.login("dana@example.com", "whatever-1")[0].status, 401)   # no password yet
        r, data = self.post("/api/access/token", {"token": token})
        self.assertEqual((r.status, data["user"], data["purpose"]), (200, "dana@example.com", "welcome"))
        self.assertEqual(self.post("/api/access/set-password", {"token": token, "password": "short"})[0].status, 400)
        r, _ = self.req("POST", "/api/access/set-password", {"token": token, "password": "dana-pass-1"})
        self.assertEqual(r.status, 200)
        self.assertIn("aifabric_session=", r.getheader("Set-Cookie"))
        self.assertEqual(self.post("/api/access/set-password", {"token": token, "password": "again-pass"})[0].status,
                         410)                                           # single use
        r, data, ck2 = self.login("Dana@example.com", "dana-pass-1")    # email, any case
        self.assertEqual((r.status, data["user"]), (200, "dana@example.com"))
        self.assertEqual(self.req("GET", "/api/admin/state", cookie=ck2)[0].status, 403)  # not an admin
        self.assertEqual(self.req("GET", "/admin.html", cookie=ck2)[0].status, 302)
        self.assertEqual(self.post("/api/admin/user", {"name": "boss", "action": "delete"}, ck2)[0].status, 403)

        self.post("/api/admin/user", {"name": "dana@example.com", "action": "disable"}, ck)
        self.assertEqual(self.req("GET", "/api/catalog", cookie=ck2)[0].status, 401)      # signed out at once
        self.assertEqual(self.login("dana@example.com", "dana-pass-1")[0].status, 401)

    def test_request_rules(self):
        self.admin_cookie()
        r, data = self.post("/api/access/request", {"name": "X", "email": "x@gmail.com"})
        self.assertEqual(r.status, 400)
        self.assertIn("@example.com", data["error"])
        self.assertEqual(self.post("/api/access/request", {"name": "", "email": "y@example.com"})[0].status, 400)
        r, data = self.post("/api/access/request", {"name": "Boss", "email": "boss@example.com"})
        self.assertTrue(data.get("existing"))
        codes = [self.post("/api/access/request", {"name": "N", "email": "n%d@example.com" % i})[0].status
                 for i in range(6)]
        self.assertEqual(codes[-1], 429)                                # per-IP throttle

    def test_reject_sends_note(self):
        ck = self.admin_cookie()
        self.post("/api/access/request", {"name": "Eve", "email": "eve@example.com"})
        rid = json.loads(self.req("GET", "/api/admin/state", cookie=ck)[1])["requests"][0]["id"]
        self.post("/api/admin/request", {"id": rid, "action": "reject", "note": "contractors use the shared login"}, ck)
        self.assertIn("contractors use the shared login", Handler.mailer.outbox[-1]["text"])
        self.assertEqual(self.post("/api/admin/request", {"id": rid, "action": "approve"}, ck)[0].status, 404)

    def test_forgot_password(self):
        self.admin_cookie()
        out = Handler.mailer.outbox
        r, unknown = self.post("/api/access/forgot", {"email": "nobody@example.com"})
        self.assertEqual(len(out), 0)
        r, known = self.post("/api/access/forgot", {"email": "boss@example.com"})
        self.assertEqual(unknown["message"], known["message"])          # no account enumeration
        self.assertEqual(out[-1]["to"], ["boss@example.com"])
        token = self.link_token(out[-1]["text"])
        self.assertEqual(self.post("/api/access/set-password", {"token": token, "password": "brand-new-1"})[0].status,
                         200)
        self.assertEqual(self.login("boss", "s3cret-pass")[0].status, 401)
        self.assertEqual(self.login("boss", "brand-new-1")[0].status, 200)

    def test_admin_guards(self):
        ck = self.admin_cookie()
        r, data = self.post("/api/admin/user", {"name": "boss", "action": "disable"}, ck)
        self.assertEqual(r.status, 400)                                 # not yourself
        self.store.set_password("old", "s3cret-pass")                   # pre-role user = admin
        self.assertEqual(self.post("/api/admin/user", {"name": "old", "action": "role", "role": "user"}, ck)[0].status,
                         200)
        self.assertEqual(self.post("/api/admin/user", {"name": "old", "action": "delete"}, ck)[0].status, 200)
        self.assertNotIn("old", self.store.load())

    def test_mail_off_still_gives_link(self):
        Handler.mailer = FakeMailer(MailConfig(host="", admin=""))
        ck = self.admin_cookie()
        self.post("/api/access/request", {"name": "Fay", "email": "fay@corp.test"})
        rid = json.loads(self.req("GET", "/api/admin/state", cookie=ck)[1])["requests"][0]["id"]
        r, data = self.post("/api/admin/request", {"id": rid, "action": "approve"}, ck)
        self.assertFalse(data["emailed"])
        self.assertTrue(data["link"].startswith("/set-password.html#"))


if __name__ == "__main__":
    unittest.main()
